"""The starters are copied into real projects, so what they do wrong is copied too."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Barrier

import pytest

from causeway.adapters.session import load_session
from causeway.templates import write_template
from causeway.templates.financial.facts import Bank
from causeway.templates.general.facts import Shop


@pytest.mark.parametrize(("made", "item", "paid"), [(Shop, "ORD-1001", 40), (Bank, "FEE-1001", 35)])
def test_refunds_at_the_same_moment_share_one_balance(
    made: Callable[[], Shop | Bank], item: str, paid: int
) -> None:
    before = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        for _ in range(20):
            system, ready = made(), Barrier(8)

            def pay(key: int, system: Shop | Bank = system, ready: Barrier = ready) -> bool:
                ready.wait()
                return system.refund(str(key), item, Decimal(paid) / 5)

            with ThreadPoolExecutor(8) as pool:
                assert sum(pool.map(pay, range(8))) == 5
            assert sum(r.amount for r in system.refunds.values()) == paid
    finally:
        sys.setswitchinterval(before)


def test_the_same_request_again_is_not_a_second_refund() -> None:
    shop = Shop()
    assert shop.refund("k", "ORD-1001", Decimal(25))
    assert shop.refund("k", "ORD-1001", Decimal(25))
    assert not shop.refund("k", "ORD-1001", Decimal(10))
    assert not shop.refund("other", "ORD-1001", Decimal(-5))
    assert [r.amount for r in shop.refunds.values()] == [Decimal(25)]


def test_the_invented_approval_of_the_government_starter_ends_soon(tmp_path: Path) -> None:
    """It once said yes for ever, and nothing told the person who copied it."""
    write_template("government", "my_app", tmp_path)
    text = (tmp_path / "my_app" / "facts.py").read_text()
    (found,) = re.findall(r"approved_until=date\((\d+), (\d+), (\d+)\)", text)
    left = date(*map(int, found)) - datetime.now(UTC).date()
    assert timedelta(days=88) < left <= timedelta(days=90)
    assert "Replace `ai_uses` first" in (tmp_path / "my_app" / "README.md").read_text()


@pytest.mark.skipif(os.name != "posix", reason="these are permissions of a POSIX system")
def test_a_new_app_can_be_served_where_new_files_belong_to_the_group(tmp_path: Path) -> None:
    before = os.umask(0o002)
    try:
        write_template("general", "my_app", tmp_path)
    finally:
        os.umask(before)
    load_session(tmp_path / "my_app" / "session.json")


@pytest.mark.parametrize("profile", ["financial", "general", "government", "healthcare"])
def test_starter_scope_and_effects(profile: str, tmp_path: Path) -> None:
    from importlib import import_module

    from causeway.contracts.limits import LimitScope
    from causeway.contracts.risk import Touches

    write_template(profile, "my_app", tmp_path)
    session = load_session(tmp_path / "my_app" / "session.json")
    spec = import_module(f"causeway.templates.{profile}.app").build()
    read, effect = spec.capabilities
    (statement,) = spec.statements
    assert session.capabilities == {read.id, effect.id, f"say.{statement.id}"}
    assert session.subject
    people = {session.subject, "CUS-1002"} if profile == "general" else {session.subject}
    for cap in (read, effect):
        assert {s.subject for s in spec.samples if s.capability == cap.id} == people
    assert spec.tenants == {session.principal.tenant}
    assert read.touches == {Touches.NOTHING}
    assert all(o.said for cap in spec.capabilities for o in cap.outputs)
    if profile in ("financial", "general"):
        assert effect.touches == {Touches.MONEY}
        assert any(
            limit.scope == LimitScope.RESOURCE and limit.window == timedelta(days=365)
            and limit.max_amount == Decimal(100) for limit in effect.limits
        )
    else:
        assert effect.touches == {Touches.MESSAGE}


def test_production_needs_site_services(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from importlib import import_module
    from inspect import isabstract, signature

    write_template("general", "care_desk", tmp_path)
    monkeypatch.syspath_prepend(tmp_path)
    live = import_module("care_desk.production")
    assert isabstract(live.Broker) and live.Broker.sandbox is False
    parameters = signature(live.production).parameters
    for name in ("credentials", "sign_in", "release"):
        assert parameters[name].default is parameters[name].empty


def test_starters_register_only_their_own_answers() -> None:
    from causeway.templates.financial.facts import BankFacts
    from causeway.templates.government.facts import AgencyFacts
    from causeway.templates.healthcare.facts import ClinicFacts

    assert BankFacts.names == {"fee.within_refund_policy"}
    assert AgencyFacts.names == {"ai_use_authorized", "case.assigned", "claimant.accepts_channel"}
    assert ClinicFacts.names == {"relationship.treating", "patient.accepts_channel"}


@pytest.mark.parametrize("profile", ["financial", "general", "government", "healthcare"])
def test_starter_session_matches_readme(profile: str, tmp_path: Path) -> None:
    write_template(profile, "my_app", tmp_path)
    folder = tmp_path / "my_app"
    readme = (folder / "README.md").read_text()
    session = load_session(folder / "session.json")
    assert 'If you add `"attested": true`' in " ".join(readme.split())
    assert session.workload.attested is False
    assert session.principal.authenticated_at is None

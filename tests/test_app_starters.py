"""The last check belongs to the system that writes the record."""

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from importlib import import_module
from pathlib import Path
from threading import Barrier, Lock
from typing import Any

import pytest

from causeway.adapters.tools import dispatch, resume
from causeway.contracts.facts import FactRequest
from causeway.errors import ConfigurationError, NotExecuted
from causeway.templates import write_template
from causeway.templates.financial.facts import Bank
from causeway.templates.general.facts import Shop, ShopFacts
from causeway.templates.government.facts import Agency
from causeway.templates.healthcare.facts import Clinic

SYSTEMS = {
    "general": (Shop, "orders", "ORD-1001", "refund_issue", "order_id"),
    "financial": (Bank, "fees", "FEE-1001", "fee_refund", "fee_id"),
    "healthcare": (Clinic, "patients", "PT-1001", "patient_send_message", "patient_id"),
    "government": (Agency, "claimants", "CL-1001", "claimant_send_letter", "claimant_id"),
}


@contextmanager
def after_edit(edit: Callable[[], None]) -> Iterator[None]:
    """A competing writer gets the lock first. Finish its edit before entering."""
    lock = Lock()
    ready = Barrier(2, timeout=5)

    def writer() -> None:
        with lock:
            ready.wait()
            edit()

    with ThreadPoolExecutor(1) as pool:
        changed = pool.submit(writer)
        ready.wait()
        with lock:
            changed.result(timeout=5)
            yield


def prepare(profile: str) -> tuple[Any, Any, str]:
    module = import_module(f"causeway.templates.{profile}.test_app")
    make, _, item, tool, field = SYSTEMS[profile]
    records = make()
    run = module.start(records)
    args = {"channel": "portal", "body": "שלום\n明日"}
    if profile in ("general", "financial"):
        args = {"customer_id": "CUS-1001", "amount": "25"}
    waiting = dispatch(run, tool, args | {field: item}, "one")
    assert waiting["status"] == "needs_approval"
    module.approve(run)
    return records, run, waiting["action_id"]


@pytest.mark.parametrize(("profile", "change"), [
    (profile, change) for profile in ("general", "financial")
    for change in ("window", "owner", "removed")
])
def test_refund_lock(profile: str, change: str) -> None:
    system, run, action = prepare(profile)
    _, table, item, _, _ = SYSTEMS[profile]
    rows = getattr(system, table)

    def change_order() -> None:
        if change == "removed":
            del rows[item]
        elif change == "owner":
            rows[item].customer = "CUS-1002"
        elif profile == "general":
            rows[item].returnable = False
        else:
            rows[item].refundable = False

    system._one_at_a_time = after_edit(change_order)
    answer = resume(run, action)
    assert not system.refunds and answer["status"] == "refused"


@pytest.mark.parametrize("profile", ["general", "financial"])
def test_paid_key(profile: str) -> None:
    system, run, action = prepare(profile)
    assert resume(run, action)["status"] == "done"
    key, = system.refunds
    _, table, item, _, _ = SYSTEMS[profile]
    getattr(system, table).clear()
    assert system.refund(key, item, Decimal(25), "CUS-1001")
    assert not system.refund(key, item, Decimal(25), "CUS-1002")
    assert not system.refund(key, item, Decimal(20), "CUS-1001")
    assert list(system.refunds) == [key]


@pytest.mark.parametrize(("profile", "change"), [
    (profile, change)
    for profile in ("healthcare", "government")
    for change in ("staff", "channel", "wrong", "removed")
] + [("government", "midnight"), ("government", "withdrawn")])
def test_send_lock(profile: str, change: str) -> None:
    system, run, action = prepare(profile)
    _, table, item, _, _ = SYSTEMS[profile]
    rows = getattr(system, table)

    def edit() -> None:
        if change == "removed":
            del rows[item]
        elif change == "wrong":
            rows[item].id = "another"
        elif change == "channel":
            rows[item].accepts = frozenset()
        elif change == "withdrawn":
            system.ai_uses.clear()
        elif change == "midnight":
            system.today = lambda: system.ai_uses["AI-001"].approved_until + timedelta(days=1)
        else:
            setattr(rows[item], "care_team" if profile == "healthcare" else "assigned", frozenset())

    system._one_at_a_time = after_edit(edit)
    answer = resume(run, action)
    assert not system.sent and answer["status"] == "refused"


@pytest.mark.parametrize("profile", ["healthcare", "government"])
def test_sent_key(profile: str) -> None:
    system, run, action = prepare(profile)
    if profile == "government":
        system.today = lambda: system.ai_uses["AI-001"].approved_until
    assert resume(run, action)["status"] == "done"
    intent = run.platform.store.action(action).intent
    key = intent.idempotency_key
    text = "שלום\n明日"
    assert system.sent[key].text == text
    getattr(system, SYSTEMS[profile][1]).clear()
    assert system.send(intent, text) == key
    for other in (replace(intent, subject="another"), replace(intent, destination="paper"),
                  replace(intent, principal_id="another")):
        with pytest.raises(NotExecuted):
            system.send(other, text)
    with pytest.raises(NotExecuted):
        system.send(intent, "changed")
    assert len(system.sent) == 1 and system.sent[key].text == text


def test_reminder() -> None:
    from causeway.templates.healthcare.test_app import start

    system: Any = Clinic()
    run = start(system)
    person = system.patients["PT-1001"]
    system._one_at_a_time = after_edit(lambda: setattr(person, "care_team", frozenset()))
    with pytest.raises(NotExecuted):
        run.say("reminder", channel="portal")
    assert not system.sent


@pytest.mark.parametrize("profile", SYSTEMS)
def test_empty_records(profile: str) -> None:
    app = import_module(f"causeway.templates.{profile}.app")
    make, table, *_ = SYSTEMS[profile]

    class Empty(make):
        def __len__(self) -> int:
            return len(getattr(self, table))

    supplied = Empty(**{table: {}})
    assert not supplied
    provider, = app.build(supplied).fact_providers
    assert getattr(provider, "_" + make.__name__.lower()) is supplied


@pytest.mark.parametrize("profile", SYSTEMS)
def test_normal_records(profile: str) -> None:
    app = import_module(f"causeway.templates.{profile}.app")
    make, table, item, *_ = SYSTEMS[profile]
    provider, = app.build().fact_providers
    system = getattr(provider, "_" + make.__name__.lower())
    assert item in getattr(system, table)
    if profile == "general":
        assert provider.fetch(question("order.in_return_window")).holds


def question(name: str) -> FactRequest:
    return FactRequest(name, "example-shop", "agent-1", "refund.issue", "customer_service",
                       datetime.now(UTC), subject="CUS-1001", resource="ORD-1001")


def test_foreign_question() -> None:
    assert ShopFacts(Shop()).fetch(question("foreign.question")) is None


def test_interrupted_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write = Path.write_text

    def full(path: Path, *args: Any, **kwargs: Any) -> int:
        if path.name == "facts.py":
            raise OSError("full")
        return write(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_text", full)
        with pytest.raises(OSError, match="full"):
            write_template("general", "shop", tmp_path)
    assert not (tmp_path / "shop").exists()
    assert all(p.is_file() for p in write_template("general", "shop", tmp_path))


def test_copy(tmp_path: Path) -> None:
    files = write_template("government", "desk", tmp_path)
    assert files and all(p.parent == tmp_path / "desk" and p.is_file() for p in files)
    with pytest.raises(ConfigurationError, match="already exists"):
        write_template("general", "desk", tmp_path)
    assert "claimant" in (tmp_path / "desk" / "app.py").read_text()


def test_competing_copy(tmp_path: Path) -> None:
    together = Barrier(2)

    def copy(profile: str) -> str | None:
        together.wait(timeout=5)
        try:
            write_template(profile, "desk", tmp_path)
        except ConfigurationError:
            return None
        return profile

    with ThreadPoolExecutor(2) as pool:
        winner, = filter(None, pool.map(copy, ["general", "government"]))
    assert winner in (tmp_path / "desk" / "app.py").read_text()


@pytest.mark.parametrize("profile", SYSTEMS)
def test_conflicting_post(profile: str) -> None:
    system, run, action = prepare(profile)
    assert resume(run, action)["status"] == "done"
    intent = run.platform.store.action(action).intent
    check = run.platform.registry.get(intent.capability).reconciler
    key = intent.idempotency_key
    if profile in ("general", "financial"):
        system.refunds[key] = replace(system.refunds[key], amount=Decimal(24))
    else:
        system.sent[key] = replace(system.sent[key], recipient="elsewhere")
    assert check(intent, key) is None


@pytest.mark.parametrize("profile", SYSTEMS)
def test_recover(profile: str) -> None:
    system, run, action = prepare(profile)
    assert resume(run, action)["status"] == "done"
    intent = run.platform.store.action(action).intent
    capability = run.platform.registry.get(intent.capability)
    key = intent.idempotency_key
    result = capability.reconciler(intent, key)
    assert capability.verifier(intent, result)
    (system.refunds if profile in ("general", "financial") else system.sent).clear()
    assert capability.reconciler(intent, key) is False


@pytest.mark.parametrize("profile", ["general", "financial"])
def test_original_payer(profile: str) -> None:
    make, table, item, _, _ = SYSTEMS[profile]
    system = make()
    assert system.refund("original", item, Decimal(5))
    assert system.refund("named", item, Decimal(5), "CUS-1001")
    getattr(system, table).clear()
    assert system.refund("original", item, Decimal(5))
    assert not system.refund("named", item, Decimal(5))
    assert not system.refund("original", item, Decimal(5), "CUS-1001")


@pytest.mark.parametrize("profile", ["general", "financial"])
def test_no_refund_key(profile: str) -> None:
    make, _, item, _, _ = SYSTEMS[profile]
    system = make()
    assert not system.refund("", item, Decimal(5), "CUS-1001")
    assert not system.refunds

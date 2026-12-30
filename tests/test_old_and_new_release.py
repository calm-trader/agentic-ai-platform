"""Two releases on one store, and whose address was changed."""

from __future__ import annotations

import warnings
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

import guard_kit
from causeway.authority.signer import HmacSigner
from causeway.contracts.limits import LimitScope
from causeway.contracts.risk import RiskTier
from causeway.errors import ConfigurationError, ContractViolation, OutcomeUnknown
from causeway.registry import (
    RETURN_OF,
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
)
from causeway.sdk import NOBODY, Platform
from causeway.stores import SqliteStore
from causeway.stores._sql import SqlStore
from guard_kit import LEAD, LEND, NOW, OTHER_CLERK, READ, REFUND, SECOND_LEAD, SELL, Desk
from test_guard_stuck import in_doubt

Rename = Callable[..., Desk]


@pytest.fixture
def release(monkeypatch: pytest.MonkeyPatch) -> Rename:
    """A desk where capabilities have other ids, on a store that other desks use too."""
    rules, pack, spec = guard_kit.RULES, guard_kit.PolicyPack, guard_kit.AppSpec

    def build(
        store: Any, lent: tuple[str, ...] = (), sold: tuple[str, ...] = (),
        overlap: int = 0, most: int = 3, retired: tuple[str, ...] = (), app: str = "1.0.0",
        loan_version: str = "1", days: int | None = None, **renamed: str
    ) -> Desk:
        version = "-".join(("1", *renamed))
        monkeypatch.setattr(guard_kit, "PolicyPack", lambda name, _, *a, **k: pack(
            name, version, *a, **k))

        def application(**values: Any) -> Any:
            if days is not None:
                profile = values["profile"]
                values["profile"] = replace(profile, retention=tuple(
                    replace(rule, days=days) for rule in profile.retention
                ))
            values["version"] = app
            return spec(**values, overlap=timedelta(minutes=overlap), retired=retired)

        monkeypatch.setattr(guard_kit, "AppSpec", application)
        monkeypatch.setattr(guard_kit, "RULES", tuple(
            replace(rule, capabilities=frozenset(renamed.get(c, c) for c in rule.capabilities))
            for rule in rules
        ))

        def change(cap: Capability) -> Capability:
            undo = cap.compensation_capability
            if cap.id == "lend_tool":
                limit, = cap.limits
                cap = replace(cap, limits=(replace(limit, max_count=most),), version=loan_version)
            return replace(
                cap, id=renamed.get(cap.id, cap.id),
                formerly={"lend_tool": lent, "sell_tool": sold}.get(cap.id, ()),
                compensation_capability=renamed.get(undo, undo) if undo else None,
            )

        return Desk(store, change=change)

    return build


def lend(desk: Desk, name: str, key: str) -> None:
    ids = frozenset({name})
    desk.run(capabilities=ids).act(name, dict(LEND, tool_id=f"T-0{key}"), key=key)


@pytest.mark.parametrize("used", [False, True])
def test_recover_after_rename(
    tmp_path: Path, release: Rename, open_store: Callable[[Path], SqliteStore], used: bool,
) -> None:
    path = tmp_path / "store.db"
    old = release(SqliteStore(path), most=4)
    action = in_doubt(old)
    old.platform.close()
    with pytest.raises(ConfigurationError, match="remove overlap"):
        release(open_store(path), ("lend_tool",), lend_tool="lend.out",
                loan_version="2", overlap=30, most=3)
    with pytest.warns(RuntimeWarning, match="open action"):
        new = release(open_store(path), ("lend_tool",), lend_tool="lend.out",
                      loan_version="2", most=3)
    if used:
        lend(new, "lend.out", "43")
    with pytest.raises(OutcomeUnknown):
        new.guard.reconcile(action)
    starts = new.store.events(run_id="platform")
    for _ in range(2):
        with warnings.catch_warnings(record=True) as notices:
            warnings.simplefilter("always", RuntimeWarning)
            receipt = Platform.recover(
                old.platform.spec, action, store=open_store(path), signer=old.platform.signer,
                judge=old.judge, credentials=old.broker, clock=lambda: old.now,
            )
        assert not notices
        assert receipt.verified
    assert old.library.did("lend_tool") == 1
    assert new.store.events(run_id="platform") == starts
    if not used:
        lend(new, "lend.out", "43")
    lend(new, "lend.out", "44")
    assert new.refused(lambda: lend(new, "lend.out", "45")) == "limit_reached"


def test_only_the_original_build_recovers(store: Any) -> None:
    old = Desk(store)
    action = in_doubt(old)
    with pytest.raises(ConfigurationError, match="recovery: wrong build or store"):
        Platform.recover(
            replace(old.platform.spec, version="2.0.0"), action, store=store,
            signer=old.platform.signer, judge=old.judge, credentials=old.broker, clock=lambda: NOW,
        )


def test_recovery_checks_the_tag_key(store: Any) -> None:
    old = Desk(store)
    action = in_doubt(old)
    before = store.head()
    with pytest.raises(ConfigurationError, match="recovery: wrong build or store"):
        Platform.recover(
            old.platform.spec, action, store=store,
            signer=HmacSigner({"k": bytes(range(32, 64))}, "k"),
            judge=old.judge, credentials=old.broker, clock=lambda: NOW,
        )
    assert store.head() == before


def test_an_old_worker_stops_once_its_capability_has_a_new_name(
    tmp_path: Path, release: Rename, open_store: Callable[[Path], SqliteStore]
) -> None:
    path = tmp_path / "store.db"
    old = release(open_store(path))
    reader = old.run(capabilities=frozenset({"read_member"}))
    lend(old, "lend_tool", "41")
    new = release(open_store(path), ("lend_tool",), lend_tool="lend.out")
    lend(new, "lend.out", "42")
    lend(new, "lend.out", "43")

    # Three a day are allowed, and the old worker would count one.
    assert old.refused(lambda: lend(old, "lend_tool", "44")) == "stale_code"
    assert old.refused(lambda: lend(old, "lend_tool", "45")) == "stale_code"
    assert old.refused(lambda: reader.act("read_member", READ)) == "stale_code"
    new.run(capabilities=frozenset({"read_member"})).act("read_member", READ)

    back = release(open_store(path), ("lend.out",), app="1.0.1")
    assert back.refused(lambda: lend(back, "lend_tool", "46")) == "limit_reached"
    back.wait(days=2)
    lend(back, "lend_tool", "47")
    assert new.refused(lambda: lend(new, "lend.out", "48")) == "stale_code"


def test_an_old_name_cannot_go_to_another_capability(
    tmp_path: Path, release: Rename, open_store: Callable[[Path], SqliteStore]
) -> None:
    path = tmp_path / "store.db"
    release(open_store(path))
    release(open_store(path), ("lend_tool",), lend_tool="lend.out")
    with pytest.raises(ConfigurationError, match="were one capability: keep formerly="):
        release(open_store(path), sold=("sell_tool",), lend_tool="lend.out",
                sell_tool="lend_tool")
    release(open_store(path), ("lend.out",))
    release(open_store(path), ("lend_tool",), lend_tool="lend.out", app="1.0.1")


def test_a_worker_with_the_old_rules_stops(tmp_path: Path, release: Rename,
                                           open_store: Callable[[Path], SqliteStore]) -> None:
    """Nothing was renamed here. Only the limit is lower."""
    path = tmp_path / "store.db"
    old = release(open_store(path))
    twin = release(open_store(path))  # a second worker of the same release
    lend(old, "lend_tool", "41")
    lend(twin, "lend_tool", "42")
    new = release(open_store(path), most=2)
    assert old.refused(lambda: lend(old, "lend_tool", "43")) == "stale_code"
    assert new.refused(lambda: lend(new, "lend_tool", "44")) == "limit_reached"
    assert old.refused(lambda: old.run().act("read_member", READ)) == "stale_code"
    # A crash or a nightly job starts the old one again. It does not take over.
    with pytest.warns(RuntimeWarning, match="a newer release replaced version"):
        again = release(open_store(path))
    assert again.refused(lambda: lend(again, "lend_tool", "43")) == "stale_code"
    new.run().act("read_member", READ)
    assert new.refused(lambda: lend(new, "lend_tool", "44")) == "limit_reached"
    back = release(open_store(path), app="1.0.1")
    lend(back, "lend_tool", "45")
    lend_again = new.refused(lambda: lend(new, "lend_tool", "46"))
    assert lend_again == "stale_code"


def test_a_switch_stops_existing_runs(
    tmp_path: Path, release: Rename, open_store: Callable[[Path], SqliteStore],
) -> None:
    path = tmp_path / "store.db"
    old = release(open_store(path), most=9)
    pending, late = old.run(), old.run()
    head = old.store.head()
    with pytest.raises(ConfigurationError, match="remove overlap"):
        release(open_store(path), most=8, overlap=30)
    assert old.store.head() == head
    lend(old, "lend_tool", "49")
    new = release(open_store(path), most=8)
    assert old.refused(lambda: pending.act("lend_tool", LEND, key="50")) == "stale_code"
    lend(new, "lend_tool", "51")
    with pytest.warns(RuntimeWarning, match="newer release"):
        again = release(open_store(path), most=9)
    assert again.refused(lambda: again.run(run_id=pending.run_id)) == "stale_code"
    assert old.refused(lambda: old.run()) == "stale_code"
    assert old.refused(lambda: late.act("lend_tool", LEND, key="53")) == "stale_code"
    assert again.refused(lambda: lend(again, "lend_tool", "62")) == "stale_code"
    lend(new, "lend_tool", "63")


def test_an_old_worker_cannot_read_after_rename(
    tmp_path: Path, release: Rename, open_store: Callable[[Path], SqliteStore]
) -> None:
    path = tmp_path / "store.db"
    pending = release(open_store(path)).run()
    with pytest.raises(ConfigurationError, match="remove overlap"):
        release(open_store(path), ("lend_tool",), lend_tool="lend.out", overlap=30)
    new = release(open_store(path), ("lend_tool",), lend_tool="lend.out")
    with pytest.warns(RuntimeWarning, match="newer release"):
        old = release(open_store(path))
    assert old.refused(lambda: lend(old, "lend_tool", "41")) == "stale_code"
    lend(new, "lend.out", "42")
    assert old.refused(lambda: pending.act("read_member", READ)) == "stale_code"
    new.run(capabilities=frozenset({"read_member"})).act("read_member", READ)


def test_a_release_can_go_back(tmp_path: Path, release: Rename,
                               open_store: Callable[[Path], SqliteStore]) -> None:
    path = tmp_path / "store.db"
    lend(release(open_store(path)), "lend_tool", "41")
    new = release(open_store(path), ("lend_tool",), lend_tool="lend.out")
    back = release(open_store(path), app="1.0.1")  # nothing was done under the new name
    lend(back, "lend_tool", "42")
    assert new.refused(lambda: lend(new, "lend.out", "44")) == "stale_code"
    new = release(open_store(path), ("lend_tool",), lend_tool="lend.out", app="1.0.2")
    lend(new, "lend.out", "43")
    with pytest.raises(ConfigurationError, match=r"missing capabilities \['lend.out'\]"):
        release(open_store(path), app="1.0.3")
    with pytest.raises(ConfigurationError, match="successor that is still here"):
        release(open_store(path), retired=("lend_tool",), lend_tool="lend.out")


def supplier(cap: Capability) -> Capability:
    """The change binds the member. The payment names it in an argument."""
    if cap.id == "change_address":
        iban = ArgumentSpec("address", ArgumentType.STRING, "Bank account",
                            pattern=r"[A-Z]{2}[0-9]{8,20}", holds_address=True)
        member = replace(cap.arguments[0], pattern=r"[Mm]-[0-9]{4}")
        return replace(cap, arguments=(member, iban), destinations=None, writes_facts=frozenset(),
                       bindings=ArgumentBindings(subject="member_id", resource="member_id"))
    if cap.id == "refund_deposit":
        limit, = (x for x in cap.limits if x.scope is LimitScope.RESOURCE)
        bill = ArgumentSpec("bill_id", ArgumentType.STRING, "Bill", pattern=r"B-[0-9]{3}")
        return replace(
            cap, arguments=(*cap.arguments, bill), limits=(limit,), conflicts_with=frozenset(),
            bindings=ArgumentBindings(resource="bill_id", amount="amount", fixed_currency="EUR"),
        )
    return cap


@pytest.mark.parametrize("member", ["M-1001", "m-1001"])
def test_the_address_rule_follows_a_supplier(store: Any, member: str) -> None:
    desk = Desk(store, change=supplier)
    move = {"member_id": member, "address": "DE0012345678"}
    other = desk.run(OTHER_CLERK, subject=member)
    _, pause = desk.approved("change_address", move, run=other, key="move")
    desk.resume(pause)
    desk.wait(hours=1)

    def ask(key: str, member: str = "M-1001") -> Any:
        bill = dict(REFUND, member_id=member, bill_id="B-001")
        return desk.waiting("refund_deposit", bill, run=desk.run(subject=NOBODY), key=key)[1]

    pause = ask("pay")
    item = store.approval(pause.approval_id)[0]
    assert item.packet.facts[0] == (
        f"The address on file was changed 60 minutes ago by {OTHER_CLERK.id}"
    )
    # One asked for the change and the other approved it.
    for person in OTHER_CLERK, LEAD:
        with pytest.raises(ContractViolation, match="conflicting step"):
            desk.vote(pause.approval_id, person, signed_in=desk.now)
    desk.vote(pause.approval_id, SECOND_LEAD, signed_in=desk.now)
    assert not store.approval(ask("another", "M-1002").approval_id)[0].address_changes
    desk.wait(hours=72)
    assert not store.approval(ask("later").approval_id)[0].address_changes


@pytest.mark.parametrize("hours", [1, 73])
@pytest.mark.parametrize("history", [False, True])
def test_putting_an_undone_address_back_counts_as_a_change(
    store: Any, hours: int, history: bool,
) -> None:
    """The undo of the undo writes the address again, without an address in its arguments."""
    def redo(cap: Capability) -> Capability:
        if cap.id == "lend_tool":
            from test_guard_last_moment import address_book

            return address_book(cap)
        if cap.id == "take_back":
            return replace(cap, compensation_capability="sell_tool")
        if cap.id == "sell_tool":
            return replace(
                cap, irreversible=False, compensation_capability="take_back",
                risk_tier=RiskTier.R2_REVERSIBLE_WRITE, verifier=lambda intent, result: True,
                handler=lambda intent, grant: CapabilityResult(
                    {}, subject=intent.subject, tenant=intent.tenant),
            )
        return cap

    desk = Desk(store, change=redo)
    if history:
        desk.run().act("lend_tool", dict(LEND, remark="4 Mill Lane"), key="move")
        desk.run().act("take_back", SELL, key="undo")
    sold = desk.run(OTHER_CLERK, capabilities=frozenset({"sell_tool"}))
    sold.act("sell_tool", SELL, key="again")
    desk.wait(hours=hours)
    _, pause = desk.waiting()
    changes = store.approval(pause.approval_id)[0].address_changes
    assert len(changes) == (1 + 2 * history if hours == 1 else 0)


def test_an_address_changed_under_another_spelling_still_counts(store: Any) -> None:
    def spelt(cap: Capability) -> Capability:
        cap = replace(cap, arguments=tuple(
            replace(arg, pattern=r"[Mm]-[0-9]{4}") if arg.name == "member_id" else arg
            for arg in cap.arguments
        ))
        if cap.id == "lend_tool":
            from test_guard_last_moment import address_book

            return address_book(cap)
        return cap

    desk = Desk(store, change=spelt)
    desk.run(OTHER_CLERK, subject="m-1001").act(
        "lend_tool", dict(LEND, member_id="m-1001", remark="4 Mill Lane"), key="move"
    )
    _, pause = desk.waiting()
    assert len(store.approval(pause.approval_id)[0].address_changes) == 1


def test_a_return_of_units_reads_nobody_else(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A return without a limit of its own is held to what is out for its own subject."""
    def units(cap: Capability) -> Capability:
        days = ArgumentSpec("days", ArgumentType.INTEGER, "Days", minimum=1, maximum=365)
        if cap.id == "lend_tool":
            limit, = cap.limits
            return replace(cap, limits=(replace(limit, max_count=None, max_total=40, of="days"),))
        if cap.id == "take_back":
            return replace(cap, arguments=(*cap.arguments, days, RETURN_OF))
        return cap

    desk = Desk(store, change=units)
    checks: list[Any] = []
    spent = SqlStore._spent

    def noting(self: Any, db: Any, check: Any, *more: Any) -> Any:
        checks.append(check)
        return spent(self, db, check, *more)

    first = desk.run().act("lend_tool", LEND, key="out")
    monkeypatch.setattr(SqlStore, "_spent", noting)
    desk.run().act("take_back", dict(SELL, days=7, return_of=first.action_id), key="in")
    assert {(c.limit.scope, c.key) for c in checks if c.limit.of} == {
        (LimitScope.SUBJECT, "M-1001")
    }
    args = dict(SELL, days=1, return_of=first.action_id)
    assert desk.refused(lambda: desk.run().act("take_back", args, key="again")) == "limit_reached"


def test_read_checks_the_installed_release(
    tmp_path: Path, release: Rename, open_store: Callable[[Path], SqliteStore],
) -> None:
    path = tmp_path / "reader.db"
    old = release(open_store(path))
    run = old.run()
    begin = old.store.begin_action

    def change(*args: Any, **kwargs: Any) -> Any:
        release(open_store(path), most=2)
        return begin(*args, **kwargs)

    old.store.begin_action = change
    assert old.refused(lambda: run.act("read_member", READ)) == "stale_code"
    assert not old.events("tool.action_started")

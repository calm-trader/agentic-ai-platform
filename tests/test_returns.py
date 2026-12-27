"""Check delivered address changes and uncertain returns when reviewing a payment."""
from dataclasses import replace
from datetime import timedelta

import pytest

from causeway.contracts.risk import RiskTier
from causeway.contracts.store import ActionStatus as S
from causeway.errors import ConfigurationError, ContractViolation, OutcomeUnknown
from causeway.registry.capability import ArgumentBindings, CapabilityResult
from causeway.sdk import Platform
from causeway.stores import MemoryStore, SqliteStore
from guard_kit import CLERK, LEAD, LEND, NOW, OTHER_CLERK, READ, SELL, WORKLOAD, Desk, raising
from store_helpers import begin, move, proposed, receipt_for, record, started
from test_guard_items import ASK, Loans
from test_guard_last_moment import address_book


def voter(d, who):
    return replace(who, authenticated_at=d.now)


def test_waiting():
    def change(cap):
        if cap.id == "take_back":
            return replace(cap, risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
                           irreversible=True, compensation_capability=None)
        return address_book(cap)

    with MemoryStore() as store:
        d = Desk(store, change=change)
        run, pause = d.waiting("take_back", SELL, key="back")
        other = d.run(OTHER_CLERK)
        other.act("lend_tool", LEND, key="ordinary")
        other.act("lend_tool", dict(LEND, remark="4 Mill Lane"), key="update")
        d.vote(pause.approval_id)
        for _ in range(2):
            receipt = run.act("take_back", SELL, key="back")
            assert receipt.action_id == pause.action_id
        assert d.library.did("take_back") == 1
        assert [line.undo for line in other.report().lines] == ["all", "all"]
        store.verify()


def reversible_return(cap):
    if cap.id == "take_back":
        return replace(cap, compensation_capability="sell_tool")
    if cap.id == "sell_tool":
        return replace(cap, irreversible=False, compensation_capability="take_back",
                       risk_tier=RiskTier.R2_REVERSIBLE_WRITE, verifier=lambda i, r: True,
                       handler=lambda i, g: CapabilityResult(subject=i.subject))
    return address_book(cap)


def payment(d, key="pay"):
    _, pause = d.waiting(key=key, run=d.run(voter(d, CLERK)))
    return d.store.approval(pause.approval_id)[0]


@pytest.mark.parametrize("address", [False, True])
def test_redo(store, address):
    d = Desk(store, change=reversible_return)
    first = d.run().act("lend_tool", dict(LEND, remark="4 Mill Lane") if address else LEND,
                        key="initial")
    back = d.run().act("take_back", SELL, key="back")
    last = d.run(OTHER_CLERK).act("sell_tool", SELL, key="again")
    item = payment(d)
    assert store.action(first.action_id).writes_address == address
    assert not store.action(back.action_id).writes_address
    redo = store.action(last.action_id)
    assert not redo.writes_address and redo.can_restore_address
    assert item.address_changes == (last.action_id, back.action_id) + (
        (first.action_id,) if address else ()
    )
    assert "may have changed" in item.packet.facts[0]


@pytest.mark.parametrize("returned", [False, True])
def test_missing_original(store, returned):
    d = Desk(store, change=reversible_return)
    if returned:
        d.run().act("take_back", SELL, key="back")
        d.wait(hours=72)
    last = d.run(voter(d, OTHER_CLERK)).act("sell_tool", SELL, key="again")
    item = payment(d)
    assert item.address_changes == (last.action_id,)
    assert "in doubt" in item.packet.facts[0]
    with pytest.raises(ContractViolation, match="conflicting step"):
        d.vote(item.approval_id, voter(d, OTHER_CLERK))
    # The next release no longer declares this return.
    later = Desk(store, change=lambda cap: replace(cap, version="2"))
    later.now = d.now
    later.wait(hours=71)
    assert payment(later, "still").address_changes == (last.action_id,)
    later.wait(hours=1)
    assert not payment(later, "later").address_changes


def test_renamed_redo(store):
    from test_repeats import rename

    d = Desk(store, change=reversible_return)
    d.run().act("lend_tool", LEND, key="initial")
    back = d.run().act("take_back", SELL, key="back")
    run = rename(d, sell_tool="reinstate")
    plain = run.act("reinstate", SELL, key="plain")
    last = run.act("reinstate", dict(SELL, tool_id="T-043"), key="unknown")
    _, pause = d.waiting(run=run)
    assert store.approval(pause.approval_id)[0].address_changes == (
        last.action_id, plain.action_id, back.action_id,
    )


def test_overlap(tmp_path):
    with pytest.warns(RuntimeWarning, match="open action"):
        path = tmp_path / "live.db"
        with (SqliteStore(path, clock=lambda: NOW) as old,
              SqliteStore(path, clock=lambda: NOW) as new):
            d = Desk(old, change=address_book)
            spec = d.platform.spec
            options = dict(signer=d.platform.signer, judge=d.judge, credentials=d.broker,
                           clock=lambda: NOW)
            d.library.after = raising(TimeoutError())
            run = d.run()
            args = dict(LEND, remark="4 Mill Lane")
            try:
                run.act("lend_tool", args, key="one")
            except OutcomeUnknown as exc:
                action = exc.action_id
            d.library.after = lambda: None
            name = "give_back"
            pack, = spec.domain_packs
            rules = tuple(replace(r, capabilities=frozenset(
                name if c == "take_back" else c for c in r.capabilities)) for r in pack.rules)
            caps = tuple(replace(cap, id=name, formerly=("take_back",)) if cap.id == "take_back"
                         else replace(cap, version="2", compensation_capability=name)
                         if cap.id == "lend_tool" else cap for cap in spec.capabilities)
            updated = replace(spec, version="2.0.0", capabilities=caps,
                              overlap=timedelta(minutes=30),
                              domain_packs=(replace(pack, version="2", rules=rules),))
            worker = Platform.build(updated, store=new, **options)
            now = worker.begin(principal=OTHER_CLERK, workload=WORKLOAD, purpose="lending",
                               subject="M-1001", capabilities=frozenset({name}))
            now.act(name, SELL, key="two")
            starts = new.events(run_id="platform")
            with SqliteStore(path, clock=lambda: NOW) as opened:
                assert Platform.recover(spec, action, store=opened, **options).verified
            assert new.events(run_id="platform") == starts
            assert run.act("lend_tool", args, key="one").action_id == action and run.pending is None
            assert d.library.did("lend_tool") == d.library.did(name) == 1
            assert run.report().lines[0].undo == "all"
            new.verify()


@pytest.mark.parametrize("writes", [True, False])
def test_return_reads(monkeypatch, writes):
    from causeway.stores import _sql

    def unexpected(*args, **kwargs):
        pytest.fail("return read the family under the start lock")

    with MemoryStore() as store:
        for n in range(3):
            original = replace(record(str(n)), compensation="refund",
                               writes_address=n == 0 and writes,
                               created_tags=frozenset({f"payment-{n}"}),
                               undo_tags=("acct-9",), resource_argument="to")
            store.create_action(original, proposed(original))
            begin(store, original)
            move(store, original, S.SUCCEEDED, was=S.STARTED, receipt=receipt_for(original))
        undo = replace(record("return", capability="refund", resource="payment-0"),
                       undoes=frozenset({"pay"}),
                       undo_tags=("payment-0",), resource_argument="to", output_names=frozenset())
        drafts = [replace(e, payload={"capability": "refund"}) for e in proposed(undo)]
        store.create_action(undo, drafts)
        event = replace(started(undo), payload={"capability": "refund", "decision_id": "d1"})
        monkeypatch.setattr(_sql, "_history", unexpected)
        assert begin(store, undo, event=event).status is S.STARTED


def test_mixed_roles(store):
    from test_old_and_new_release import supplier

    def change(cap):
        if cap.id == "refund_deposit":
            return replace(cap, conflicts_with=frozenset())
        return supplier(cap) if cap.id == "change_address" else address_book(cap)

    d = Desk(store, change=change)
    move = dict(READ, address="DE0012345678")
    _, pause = d.approved("change_address", move, key="move")
    d.resume(pause)
    d.wait(hours=1)
    d.run(voter(d, CLERK)).act("lend_tool", dict(LEND, remark="4 Mill Lane"), key="loan")
    d.wait(hours=80)
    clerk = voter(d, OTHER_CLERK)
    back = d.run(clerk).act("take_back", SELL, key="return")
    item = payment(d)
    assert item.address_changes == (back.action_id,)
    with pytest.raises(ContractViolation, match="conflicting step"):
        d.vote(item.approval_id, clerk)
    d.vote(item.approval_id, voter(d, LEAD))
    d.wait(hours=72)
    assert not payment(d, "expired").address_changes


def lost_booking(store, early=False, address=True):
    def change(cap):
        cap = reversible_return(cap)
        if cap.id == "lend_tool":
            return replace(cap, reconciler=lambda i, k: CapabilityResult(external_ref="T-042"))
        if cap.id in {"take_back", "sell_tool"}:
            booking = replace(cap.arguments[1], name="booking_id")
            return replace(cap, arguments=(cap.arguments[0], booking),
                           bindings=ArgumentBindings(subject="member_id", resource="booking_id"))
        return cap

    d = Desk(store, change=change)
    d.library.after = raising(TimeoutError())
    run = d.run()
    args = dict(LEND, tool_id="T-043")
    if address:
        args["remark"] = "4 Mill Lane"
    with pytest.raises(OutcomeUnknown) as lost:
        run.act("lend_tool", args, key="initial")
    d.library.after = lambda: None
    if early:
        d.guard.reconcile(lost.value.action_id)
    booking = dict(READ, booking_id="T-042")
    back = d.run(OTHER_CLERK).act("take_back", booking, key="back")
    assert run.report().lines[0].undo == ("all" if early else "unclear")
    return d, lost.value.action_id, booking, back


def test_unclear_notice(store):
    d, action, _, back = lost_booking(store)
    item = payment(d)
    assert "may have changed" in item.packet.facts[0] and "in doubt" in item.packet.facts[0]
    assert item.address_changes == (back.action_id, action)
    with pytest.raises(ContractViolation, match="conflicting step"):
        d.vote(item.approval_id, OTHER_CLERK)


@pytest.mark.parametrize("early", [False, True])
@pytest.mark.parametrize("address", [False, True])
def test_reinstatement(store, early, address):
    d, action, booking, _ = lost_booking(store, early, address)
    d.run().act("lend_tool", dict(LEND, tool_id="T-044", remark="5 Mill Lane"), key="second")
    d.wait(hours=1)
    run = d.run(voter(d, CLERK))
    run.act("sell_tool", booking, key="again")
    d.wait(hours=80)
    clerk = voter(d, OTHER_CLERK)
    back = d.run(clerk).act("take_back", booking, key="last")
    if not early:
        assert run.report().lines[0].undo == "all"
    for key in ("before", "after"):
        item = payment(d, key)
        assert item.address_changes == (back.action_id,)
        with pytest.raises(ContractViolation, match="conflicting step"):
            d.vote(item.approval_id, clerk)
        if not early and key == "before":
            d.guard.reconcile(action)


@pytest.mark.parametrize("happened", [False, True])
def test_settled_address(store, happened):
    d = Desk(store, change=address_book)
    d.library.after = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown) as lost:
        d.run(OTHER_CLERK).act("lend_tool", dict(LEND, remark="4 Mill Lane"), key="loan")
    action = lost.value.action_id
    item = payment(d)
    assert item.address_changes == (action,)
    assert "may have changed" in item.packet.facts[0]
    d.wait(hours=71)
    d.platform.approvals.settle(action_id=action, person=voter(d, LEAD), happened=happened,
                                reason="I checked the loan register", now=d.now)
    assert payment(d, "again").address_changes == ((action,) if happened else ())
    d.wait(hours=1)
    assert not payment(d, "expired").address_changes


def test_other_tenant(store):
    d = Desk(store, change=address_book)
    d.run(replace(CLERK, tenant="other-town")).act(
        "lend_tool", dict(LEND, remark="4 Mill Lane"), key="loan")
    assert not payment(d).address_changes


def test_last_item_start(store):
    loans = Loans()

    def change(cap):
        return loans.batch(cap) if cap.id == "take_back" else address_book(cap)

    d = Desk(store, loans, change=change)

    def pause():
        if len(loans.calls) == 1:
            d.wait(hours=80)
        else:
            raise TimeoutError

    loans.after = pause
    with pytest.raises(OutcomeUnknown) as lost:
        d.run(OTHER_CLERK).act("take_back", ASK, key="return")
    assert len(loans.calls) == 2
    d.wait(hours=71, minutes=59)
    assert payment(d).address_changes == (lost.value.action_id,)
    d.wait(minutes=1)
    assert not payment(d, "expired").address_changes


def test_undo_party(store):
    def change(cap):
        if cap.id == "take_back":
            return replace(cap, bindings=ArgumentBindings(resource="tool_id"))
        return address_book(cap)

    with pytest.raises(ConfigurationError, match="take_back: address undo: add subject='party_id'"):
        Desk(store, change=change)


def test_new_address_rule(tmp_path):
    path = tmp_path / "previous.db"
    with SqliteStore(path) as store:
        d = Desk(store)
        back = d.run(OTHER_CLERK).act("take_back", SELL, key="back")
    with SqliteStore(path) as store:
        d = Desk(store, change=address_book)
        assert payment(d).address_changes == (back.action_id,)


def test_reciprocal(store):
    d = Desk(store, change=address_book)
    d.run().act("lend_tool", dict(LEND, remark="4 Mill Lane"), key="loan")
    d.run().act("take_back", SELL, key="return")
    d.wait(hours=80)
    again = d.run(voter(d, OTHER_CLERK)).act("lend_tool", LEND, key="again")
    assert payment(d).address_changes == (again.action_id,)


def test_optional_address(store):
    d = Desk(store, change=reversible_return)
    d.run().act("lend_tool", LEND, key="loan")
    assert not payment(d).address_changes


def test_item_age(store):
    loans = Loans()

    def change(cap):
        if cap.id == "lend_tool":
            batch = loans.batch(cap)
            return replace(batch, arguments=(*batch.arguments, address_book(cap).arguments[-1]))
        return cap

    d = Desk(store, loans, change=change)
    loans.after = lambda: d.wait(hours=80) if len(loans.calls) == 1 else None
    d.run(OTHER_CLERK).act("lend_tool", dict(ASK, remark="4 Mill Lane"), key="loan")
    d.wait(minutes=2)
    assert "changed 2 minutes ago" in payment(d).packet.facts[0]


def test_recover_first(tmp_path):
    def change(cap):
        if cap.id == "lend_tool":
            return replace(address_book(cap), reconciler=lambda i, k:
                           CapabilityResult(external_ref="T-043"))
        return cap

    path = tmp_path / "before.db"
    with SqliteStore(path) as store:
        d = Desk(store, change=change)
        d.library.after = raising(TimeoutError())
        with pytest.raises(OutcomeUnknown) as lost:
            d.run().act("lend_tool", dict(LEND, remark="4 Mill Lane"), key="loan")
    with SqliteStore(path) as store:
        assert Platform.recover(d.platform.spec, lost.value.action_id, store=store,
                                signer=d.platform.signer, credentials=d.broker,
                                judge=d.judge, clock=lambda: d.now).verified
        assert store.action(lost.value.action_id).given_ref == "T-043"

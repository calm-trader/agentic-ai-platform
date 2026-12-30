"""Lose one store write after a real reply, then retry verification."""
import json
from dataclasses import replace
from decimal import Decimal

import pytest

from causeway.adapters.mcp import CALL_KEY, McpServer
from causeway.adapters.session import Session
from causeway.adapters.tools import dispatch
from causeway.contracts.store import ActionStatus as S
from causeway.errors import ConfigurationError, ContractViolation, OutcomeUnknown, StoreUnavailable
from causeway.evidence.replay import forensic_package
from causeway.registry.capability import (
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    CapabilityResult,
)
from causeway.sdk import Platform
from causeway.stores import MemoryStore, SqliteStore
from guard_kit import AUDITOR, CLERK, LEND, READ, WORKLOAD, Desk, ToolLibrary, fields_only
from store_helpers import begin, move, proposed, record
from test_receipt_progress import pending, settle


class Interrupted(SqliteStore):
    fail = None

    def move_action(self, action_id, **kwargs):
        if self.fail == "final" and kwargs["events"][0].event_type == "tool.action_unverified":
            self.fail = None
            raise StoreUnavailable("final write interrupted")
        return super().move_action(action_id, **kwargs)


def test_interrupted(tmp_path):
    seen = []
    loans = ToolLibrary()

    def verify(intent, result):
        seen.append(result.external_ref)
        if len(seen) == 1:
            raise TimeoutError
        return result.external_ref == 42

    def change(cap):
        return replace(cap, verifier=verify,
                       handler=lambda i, g: replace(loans.write(i, g), external_ref=42),
                       reconciler=lambda i, k: True)

    path = tmp_path / "fault.db"
    with Interrupted(path) as store:
        d = Desk(store, loans, change=fields_only("lend_tool", change))
        store.fail = "final"
        with pytest.raises(OutcomeUnknown) as lost:
            d.run().act("lend_tool", LEND, key="loan")
        action = lost.value.action_id
        assert store.fail is None
        assert store.action(action).given_ref == 42
        store.verify()
    with SqliteStore(path) as reopened:
        receipt = Platform.recover(d.platform.spec, action, store=reopened, judge=d.judge,
                                   credentials=d.broker, clock=lambda: d.now,
                                   signer=d.platform.signer)
        assert receipt.verified and seen == [42, 42] and loans.did("lend_tool") == 1
        reopened.verify()


@pytest.mark.parametrize(("given", "new"), [(0, "0"), ("0007", 7), (4, False), ("19", 19),
                                           (0, None), (0, 0), (-41, None), (10**100, None)])
def test_lookup(tmp_path, given, new):
    seen, asks = [], []
    loans = ToolLibrary()
    expected = given if type(given) in (str, int) else None

    def handle(intent, grant):
        loans.write(intent, grant)
        return CapabilityResult(external_ref=given)

    def verify(intent, result):
        seen.append(result.external_ref)
        if len(seen) == 1:
            raise TimeoutError
        return type(seen[-1]) is type(expected) and seen[-1] == expected

    def reconcile(intent, key):
        asks.append(intent.resource)
        return CapabilityResult(external_ref=new)

    def change(cap):
        return replace(cap, handler=handle, verifier=verify,
                       reconciler=reconcile)

    path = tmp_path / "loan.db"
    with SqliteStore(path) as store:
        d = Desk(store, loans, change=fields_only("lend_tool", change))
        with pytest.raises(OutcomeUnknown) as lost:
            d.run().act("lend_tool", LEND, key="one")
    with SqliteStore(path) as store:
        def recover():
            return Platform.recover(d.platform.spec, lost.value.action_id, store=store,
                                    signer=d.platform.signer, credentials=d.broker,
                                    judge=d.judge, clock=lambda: d.now)

        if type(new) in (int, str) and new != given:
            with pytest.raises(OutcomeUnknown, match="conflicting"):
                recover()
            assert store.action(lost.value.action_id).given_ref == given
            settle(Desk(store, loans, change=d.change), lost.value.action_id)
        for _ in range(2):
            receipt = recover()
            assert seen == [given, given] and len(asks) == 1
            assert store.action(receipt.action_id).given_ref == given
        store.verify()


@pytest.mark.parametrize("given", [True, False, 1.25, [], {}, b"ref"])
def test_missing_id(given):
    seen = []

    def change(cap):
        return replace(cap, handler=lambda i, g: CapabilityResult(external_ref=given),
                       verifier=lambda i, r: seen.append(r.external_ref) or (True if len(seen) > 1
                                                                            else None),
                       reconciler=lambda i, k: CapabilityResult(external_ref=42))

    with MemoryStore() as store:
        d = Desk(store, change=fields_only("lend_tool", change))
        with pytest.raises(OutcomeUnknown) as lost:
            d.run().act("lend_tool", LEND, key="one")
        assert d.guard.reconcile(lost.value.action_id).verified
        assert seen == [None, 42]


@pytest.mark.parametrize("text", [True, False])
def test_long_id(text):
    loans = ToolLibrary()
    value = "a" * 4301 if text else 10**4300
    seen = []

    def change(cap):
        return replace(cap,
                       handler=lambda i, g: replace(loans.write(i, g), external_ref=value),
                       verifier=lambda i, r: seen.append(r.external_ref) or True)

    with MemoryStore() as store:
        d = Desk(store, loans, change=fields_only("lend_tool", change))
        run = d.run()
        for _ in range(2):
            receipt = run.act("lend_tool", LEND, key="one")
            assert receipt.verified and receipt.external_ref is None
        assert seen == [None] * 1
        assert loans.did("lend_tool") == len(seen)
        store.verify()


@pytest.mark.parametrize("first", [None, False, True, CapabilityResult()])
@pytest.mark.parametrize("given", [Decimal(42), "a" * 4301], ids=["decimal", "long"])
def test_late_id(tmp_path, given, first):
    path = tmp_path / "late.db"
    answers = iter([first, True, CapabilityResult(external_ref=0)])
    with SqliteStore(path) as store:
        d, action = pending(store, lambda r: r.external_ref == 0,
                            lambda i, k: next(answers), ref=given)
        with pytest.raises(OutcomeUnknown):
            d.guard.reconcile(action)
        assert store.action(action).verification_pending
    with SqliteStore(path) as store:
        again = Desk(store, d.library, change=d.change)
        if first is False:
            with pytest.raises(OutcomeUnknown, match="conflicting replies"):
                again.guard.reconcile(action)
            assert store.action(action).reason_code == "conflicting_reply"
        else:
            with pytest.raises(OutcomeUnknown):
                again.guard.reconcile(action)
            assert store.action(action).verification_pending
            assert again.guard.reconcile(action).verified
            row = store.action(action)
            assert row.given_ref == 0 and not row.pending_fields
        assert d.library.did("lend_tool") == 1
        store.verify()


def test_bad_lookup_id(store):
    replies = iter([Decimal(42), 10**4300, "42"])
    d, action = pending(store, lambda r: r.external_ref == "42",
                        lambda i, k: CapabilityResult(external_ref=next(replies)), ref=b"42")
    for reason in ("wrong type Decimal: use str() or int()",
                   "id too long: supply a shorter text or integer id"):
        with pytest.raises(OutcomeUnknown) as lost:
            d.guard.reconcile(action)
        assert str(lost.value) == f"external_ref: {reason}"
        assert store.action(action).verification_pending
    assert d.guard.reconcile(action).verified
    assert d.library.did("lend_tool") == 1
    store.verify()


@pytest.mark.parametrize("first", [True, False])
def test_interrupted_id(tmp_path, first):
    with Interrupted(tmp_path / "lost.db") as store:
        store.fail = "final"
        replies = iter([first, CapabilityResult(external_ref="42")])
        d, action = pending(store,
                            lambda r: r.external_ref == "42",
                            lambda i, k: next(replies), ref=Decimal(42))
        status = S.UNVERIFIED
        assert store.fail is None and store.action(action).status == status
        with pytest.raises(OutcomeUnknown):
            d.guard.reconcile(action)
        if first:
            assert d.guard.reconcile(action).verified
        else:
            with pytest.raises(OutcomeUnknown, match="conflicting replies"):
                d.guard.reconcile(action)
            assert store.action(action).reason_code == "conflicting_reply"
        assert d.library.did("lend_tool") == 1
        store.verify()


def test_recovered_no(store):
    seen = []
    boundary = "a" * 4300
    replies = iter([True, CapabilityResult(external_ref=boundary)])
    d, action = pending(store, lambda r: seen.append(r.external_ref) or False,
                        lambda i, k: next(replies), ref=Decimal(42))
    for _ in range(3):
        with pytest.raises(OutcomeUnknown):
            d.guard.reconcile(action)
    row = store.action(action)
    assert seen == [None, None, boundary]
    assert row.receipt.verified is False and not row.verification_pending
    assert not row.pending_fields and d.library.did("lend_tool") == 1
    store.verify()


def test_overlap(store):
    seen = []
    answers = iter(["slow", "fast", "last"])

    def lookup(intent, key):
        match next(answers):
            case "slow":
                # Let a second lookup finish while the first is still out.
                try:
                    d.guard.reconcile(action)
                except OutcomeUnknown:
                    return CapabilityResult(tenant=intent.tenant)
            case "fast":
                return CapabilityResult(subject=intent.subject)
        return True

    def verify(reply):
        seen.append((reply.subject, reply.tenant))
        return None if len(seen) < 4 else seen[-1] == ("M-1001", CLERK.tenant)

    d, action = pending(store, verify, lookup)
    with pytest.raises(OutcomeUnknown):
        d.guard.reconcile(action)
    with pytest.raises(OutcomeUnknown, match="not checked"):
        d.guard.reconcile(action)
    with pytest.raises(OutcomeUnknown, match="landed but unverified"):
        d.guard.reconcile(action)
    assert seen == [(None, None)] * 4
    assert d.library.did("lend_tool") == 1
    store.verify()


def test_finished_during_lookup(store):
    answers = iter([None, True, False])
    calls = []

    def lookup(intent, key):
        calls.append(key)
        if len(calls) == 1:
            with pytest.raises(OutcomeUnknown, match="lookup in progress"):
                d.guard.reconcile(action)
        return True

    d, action = pending(store, lambda r: next(answers), lookup)
    assert d.guard.reconcile(action).verified
    assert len(calls) == 1
    assert store.action(action).receipt.verified and d.library.did("lend_tool") == 1
    assert next(answers) is False


@pytest.mark.parametrize("new", [None, "0", 1, False])
def test_fixed_reference(new):
    with MemoryStore() as store:
        item = record()
        store.create_action(item, proposed(item))
        begin(store, item)
        move(store, item, "tool.action_unknown", given_ref=0)
        with pytest.raises(ContractViolation, match=r"reference: .*original"):
            move(store, item, "tool.action_reconciled",
                 payload={"landed": True, "verified": False}, given_ref=new)


@pytest.mark.parametrize(("ref", "name"), [(0, "0"), (-17, "-17"), ("007", "7"), (7, 7)])
def test_booking(ref, name):
    def change(cap):
        if cap.id == "lend_tool":
            return replace(cap, handler=lambda i, g: CapabilityResult(external_ref=ref))
        if cap.id == "take_back":
            arg = (ArgumentSpec("booking", ArgumentType.STRING, "Booking", pattern=r"-?[0-9]{1,6}")
                   if isinstance(name, str) else
                   ArgumentSpec("booking", ArgumentType.INTEGER, "Booking", minimum=-9, maximum=9))
            return replace(cap, arguments=(cap.arguments[0], arg),
                           bindings=ArgumentBindings(subject="member_id", resource="booking"))
        return cap

    with MemoryStore() as store:
        if isinstance(name, int):
            with pytest.raises(
                ConfigurationError, match="booking: invalid key: bind a typed identifier",
            ):
                Desk(store, change=change)
            return
        run = Desk(store, change=change).run()
        run.act("lend_tool", LEND, key="one")
        run.act("take_back", dict(READ, booking=name), key="two")
        assert run.report().lines[0].undo == "all"


def test_display():
    number = 4111111111111111

    def change(cap):
        return replace(cap, handler=lambda i, g: replace(cap.handler(i, g), external_ref=number))

    with MemoryStore() as store:
        d = Desk(store, change=fields_only("lend_tool", change))
        run = d.run()
        made = run.act("lend_tool", LEND, key="original")
        repeat = run.act("lend_tool", LEND, key="original")
        again = Platform.recover(d.platform.spec, made.action_id, store=store,
                                 signer=d.platform.signer, judge=d.judge,
                                 credentials=d.broker, clock=lambda: d.now)
        for view in (made, repeat, again, d.guard.reconcile(made.action_id),
                     store.action(made.action_id).receipt):
            assert view.external_ref and "4111" not in view.external_ref
        package = forensic_package(store, run.run_id, reader=AUDITOR, reason="check the receipt")
        tool = dispatch(run, "lend_tool", dict(LEND, tool_id="T-043"), "second")
        session = Session(principal=CLERK, workload=WORKLOAD, purpose="lending",
                          subject="M-1001", capabilities=frozenset({"lend_tool"}), id="desk")
        server = McpServer(d.platform, session)
        meta = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                "io.modelcontextprotocol/clientCapabilities": {}, CALL_KEY: "third"}
        line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "lend_tool", "arguments": dict(LEND, tool_id="T-044"), "_meta": meta}})
        out = server.answer(line.encode())
        assert tool["status"] == out["result"]["structuredContent"]["status"] == "done"
        assert d.library.did("lend_tool") == 3
        for view in (tool, out, run.report().text(), package, [e.payload for e in store.events()]):
            assert str(number) not in str(view)
        store.verify()


@pytest.mark.parametrize("later", [True, 42, "42", "other", False])
def test_settled_lookup(store, later):
    from guard_kit import LEAD

    loans = ToolLibrary()
    seen = []
    replies = iter([CapabilityResult(external_ref=42), True if later is True else
                    CapabilityResult(external_ref=later)])

    def handle(intent, grant):
        loans.write(intent, grant)
        raise TimeoutError

    def verify(intent, result):
        seen.append(result.external_ref)
        if len(seen) == 1:
            raise TimeoutError
        return later is not False and result.external_ref == 42

    def change(cap):
        return replace(cap, handler=handle, verifier=verify,
                       reconciler=lambda i, k: next(replies))

    d = Desk(store, loans, change=fields_only("lend_tool", change))
    with pytest.raises(OutcomeUnknown) as lost:
        d.run().act("lend_tool", LEND, key="loan")
    action = lost.value.action_id
    d.platform.approvals.settle(action_id=action, person=LEAD, happened=True,
                                reason="The loan is on file", now=d.now)
    before = store.action(action)
    with pytest.raises(OutcomeUnknown, match="not checked yet"):
        d.guard.reconcile(action)
    pending = store.action(action)
    assert pending.receipt == before.receipt and pending.status == before.status
    assert pending.verification_pending and pending.settled_by_person
    assert pending.given_ref == 42
    if isinstance(later, str):
        with pytest.raises(OutcomeUnknown, match="conflicting"):
            d.guard.reconcile(action)
        assert store.action(action).given_ref == 42
        settle(d, action)
    for _ in range(2):
        if later is False:
            with pytest.raises(OutcomeUnknown, match="landed but unverified"):
                d.guard.reconcile(action)
        else:
            receipt = d.guard.reconcile(action)
            assert receipt.verified is (later is not False)
        assert seen == [42, 42] and store.action(action).given_ref == 42
    assert loans.did("lend_tool") == 1
    store.verify()

"""OUTCOME. A later answer is evidence of its own."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from decimal import Decimal
from threading import Event

import pytest

from causeway.contracts.action import ResultClass
from causeway.contracts.store import ActionStatus as S
from causeway.errors import ContractViolation, OutcomeUnknown, StoreUnavailable
from causeway.evidence import events, reconstruct
from causeway.registry import CapabilityResult
from causeway.stores import SqliteStore
from guard_kit import AUDITOR, CLERK, LEAD, LEND, READ, Desk, fields_only, raising
from test_core2_history import demand, disclosed
from test_guard_stuck import in_doubt
from test_receipt_progress import pending, settle


def evidence(desk):
    return [desk.store.protected(e.protected_ref, reader=AUDITOR, reason="check the reply")
            for e in desk.store.events() if e.event_type == "tool.reply_observed"]


def interrupt(store):
    original = store.move_action

    def fail(action, **how):
        if how.get("receipt") and how["receipt"].verified is True:
            store.move_action = original
            raise StoreUnavailable("lost close")
        return original(action, **how)

    store.move_action = fail


@pytest.mark.parametrize("lookup", [False, True, CapabilityResult(disclosed=("email",))])
def test_close(store, lookup):
    votes = []

    def change(cap):
        return replace(cap, handler=lambda i, g: replace(cap.handler(i, g), disclosed=("name",)),
                       verifier=lambda i, r: votes.append(True) or True,
                       reconciler=lambda i, k: lookup)

    d = Desk(store, change=fields_only("refund_deposit", change), rules=(demand("refund_deposit"),))
    _, p = d.approved()
    interrupt(store)
    with pytest.raises(OutcomeUnknown):
        d.resume(p)
    assert d.guard.reconcile(p.action_id).verified and votes == [True]
    assert disclosed(d)[-1] == (True, ["name"])
    assert d.library.did("refund_deposit") == 1
    store.verify()


def test_before_check(store):
    seen = []

    def verify(intent, result):
        seen.append(store.action(intent.action_id).given_ref)
        return True

    d = Desk(store, change=fields_only("lend_tool", lambda c: replace(c, verifier=verify)))
    assert d.run().act("lend_tool", LEND, key="loan").verified
    assert seen == ["REF-1"]


def test_wrong(store):
    def change(cap):
        return replace(cap, handler=lambda i, g: replace(
            cap.handler(i, g), subject="M-2002", disclosed=("loan",)))

    d = Desk(store, change=fields_only("lend_tool", change), rules=(demand("lend_tool"),))
    with pytest.raises(OutcomeUnknown) as lost:
        d.run().act("lend_tool", LEND, key="one")
    assert store.action(lost.value.action_id).released is None
    assert disclosed(d) == [(False, ["reference"])]
    assert any(e["disclosed"] == ["loan"] and e["wrong_record"] for e in evidence(d))


@pytest.mark.parametrize("value", [date(2027, 1, 1), b"x", Decimal("NaN"), "half \ud83d",
                                   "étagère", Decimal("5.00")])
def test_paid(store, value):
    values = iter([value])

    def change(cap):
        return replace(cap, handler=lambda i, g: replace(
            cap.handler(i, g), output={"reference": next(values)}))

    d = Desk(store, change=fields_only("refund_deposit", change))
    _, p = d.approved()
    receipt = d.resume(p)
    assert receipt.verified and d.library.did("refund_deposit") == 1
    valid = value in ("étagère", Decimal("5.00"))
    assert receipt.output == ({"reference": value} if valid else {})
    if not valid:
        assert any(e.get("invalid_output") for e in evidence(d))
    store.verify()


@pytest.mark.parametrize("reply", [False, CapabilityResult(external_ref=99)])
def test_decide_again(store, reply):
    answers = iter([None, True, True])
    d, action = pending(store, lambda r: next(answers), lambda i, k: reply)
    settle(d, action)
    head = store.head()
    with pytest.raises(OutcomeUnknown, match="conflicting"):
        d.guard.reconcile(action)
    assert store.head() != head
    row = store.action(action)
    assert row.reason_code == "conflicting_reply" and row.status is S.UNVERIFIED
    assert action in reconstruct(store, row.intent.run_id).to_reconcile
    with pytest.raises(OutcomeUnknown, match="conflicting"):
        d.guard.reconcile(action)
    settle(d, action)
    assert len(d.events(events.SETTLEMENT)) == 2
    assert d.guard.reconcile(action).verified
    store.verify()


def test_claim(tmp_path):
    with SqliteStore(tmp_path / "loans") as s, SqliteStore(tmp_path / "loans") as peer:
        d = Desk(s)
        operator = Desk(peer, d.library)
        action = in_doubt(d)
        entered, release = Event(), Event()
        d.library.remembers = lambda there: entered.set() or (release.wait(5) and there)
        with ThreadPoolExecutor(1) as pool:
            checking = pool.submit(d.guard.reconcile, action)
            try:
                assert entered.wait(5)
                with pytest.raises(ContractViolation, match="lookup in progress"):
                    operator.platform.approvals.settle(
                        action_id=action, person=LEAD, happened=False, now=d.now,
                        reason="No loan on the shelf")
                with pytest.raises(OutcomeUnknown):
                    operator.run().act("lend_tool", LEND, key="k")
            finally:
                release.set()
            assert checking.result().verified
        assert d.library.did("lend_tool") == 1
        s.verify()


@pytest.mark.parametrize("person", [True, False])
def test_original(store, person):
    def change(cap):
        return replace(cap, handler=lambda i, g: replace(cap.handler(i, g), disclosed=("loan",)),
                       reconciler=lambda i, k: True)

    d = Desk(store, rules=(demand("lend_tool"),), change=fields_only("lend_tool", change))
    d.library.confirms = None
    with pytest.raises(OutcomeUnknown) as lost:
        d.run().act("lend_tool", LEND, key="loan")
    if person:
        settle(d, lost.value.action_id)
    d.library.confirms = True
    for _ in range(2):
        assert d.guard.reconcile(lost.value.action_id).verified
    assert disclosed(d) == [(False, ["loan"]), (True, ["loan"])]


@pytest.mark.parametrize("report", [
    ("email",), (), ["email"], {"email"}, frozenset({"email"}), "email", b"email", {"email": 1},
    {"email", 1}, None,
])
def test_report(store, report):
    def change(cap):
        return replace(cap, handler=lambda i, g: replace(cap.handler(i, g), disclosed=report))

    d = Desk(store, change=fields_only("lend_tool", change), rules=(demand("lend_tool"),))
    d.run().act("lend_tool", LEND, key="loan")
    if isinstance(report, (tuple, list, set, frozenset)) and 1 not in report:
        assert disclosed(d) == [(True, list(report))]
    else:
        assert disclosed(d) == [(False, ["reference"])]


def test_read(store):
    def change(cap):
        return replace(cap, handler=lambda i, g: raising(TimeoutError())(), reconciler=lambda i, k:
                       CapabilityResult({"tools_out": 2}, tenant=CLERK.tenant, subject=i.subject))

    d = Desk(store, change=fields_only("read_member", change))
    with pytest.raises(OutcomeUnknown) as lost:
        d.run().act("read_member", READ)
    receipt = d.guard.reconcile(lost.value.action_id)
    assert receipt.output == {"tools_out": 2} and receipt.verified is None
    assert reconstruct(store, receipt.run_id).actions[receipt.action_id]["status"] == "succeeded"
    store.verify()


def test_removed(store):
    d, action = pending(store, lambda r: None, lambda i, k: True)
    with pytest.warns(RuntimeWarning, match="open action"):
        other = Desk(store, d.library, change=fields_only(
            "lend_tool", lambda c: replace(c, reconciler=None)))
    assert [row.action_id for row in other.guard.beyond_reconciling()] == [action]


@pytest.mark.parametrize("ref", [42, 99])
def test_separate(store, ref):
    seen = []
    late = CapabilityResult({"reference": "other"}, external_ref=ref, disclosed=("loan",))
    d, action = pending(store, lambda r: seen.append(r), lambda i, k: late)
    with pytest.raises(OutcomeUnknown, match="conflicting" if ref == 99 else "not checked"):
        d.guard.reconcile(action)
    assert all(r.output == {} and r.disclosed is None and r.external_ref == 42 for r in seen)
    assert not store.action(action).receipt.output
    assert any(e.get("disclosed") == ["loan"] and e["reference"] == ref for e in evidence(d))


def test_failed_detail(store):
    other = CapabilityResult(external_ref=43)
    d, action = pending(store, lambda _: False, lambda i, k: other)
    with pytest.raises(OutcomeUnknown, match="conflicting"):
        d.guard.reconcile(action)
    assert store.action(action).receipt.verified is False
    assert store.action(action).reason_code == "conflicting_reply"
    assert evidence(d)[-1]["reference"] == 43
    store.verify()


def test_direct(store):
    desk = Desk(store)
    key = in_doubt(desk)
    row = store.action(key)
    held = store.observe(row, checking=desk.now)
    no = desk.guard._event(row.intent, events.ACTION_RECONCILED, {"landed": False})
    with pytest.raises(ContractViolation, match="lookup in progress"):
        store.move_action(key, revision=held.revision,
                          events=[no])
    assert store.action(key) == held
    desk.guard.recover()
    assert not store.action(key).checking
    with pytest.warns(UserWarning, match="lookup never answered"):
        settle(desk, key)
    assert desk.guard.reconcile(key).verified


def test_lookup_close(store):
    answers = iter([None, True, False])
    d, action = pending(store, lambda _: next(answers), lambda i, k: True)
    interrupt(store)
    with pytest.raises(StoreUnavailable):
        d.guard.reconcile(action)
    assert d.guard.reconcile(action).verified
    assert next(answers) is False
    assert len(d.events(events.ACTION_RECONCILED)) == 1


def test_stale_close(store):
    d, key = pending(store, lambda _: None, lambda i, k: True)
    row = store.action(key)
    yes = d.guard._event(row.intent, events.ACTION_RECONCILED, {"landed": True})
    with pytest.raises(ContractViolation, match="stale revision"):
        store.move_action(key, revision=row.revision - 1,
                          events=[yes])
    assert store.action(key) == row


def test_cannot_reverse_no(store):
    d, key = pending(store, lambda _: False, lambda i, k: True)
    row = store.action(key)
    yes = d.guard._event(row.intent, events.ACTION_RECONCILED, {"landed": True})
    with pytest.raises(ContractViolation, match="verification failed"):
        store.move_action(key, revision=row.revision,
                          receipt=row.make_receipt(ResultClass.SUCCESS, True),
                          events=[yes])
    assert store.action(key) == row


@pytest.mark.parametrize("method", ["observe", "swap_run"])
def test_first_write(store, method):
    change = fields_only("refund_deposit", lambda c: replace(c, reconciler=lambda i, k: False))
    d = Desk(store, change=change)
    _, p = d.approved()
    write = getattr(store, method)

    def once(*args, **kwargs):
        if d.library.did("refund_deposit"):
            setattr(store, method, write)
            raise StoreUnavailable("first write")
        return write(*args, **kwargs)

    setattr(store, method, once)
    with pytest.raises(OutcomeUnknown) as lost:
        d.resume(p)
    with pytest.raises(OutcomeUnknown, match="conflicting"):
        d.guard.reconcile(lost.value.action_id)
    assert store.action(lost.value.action_id).given_ref
    assert d.library.did("refund_deposit") == 1
    store.verify()


@pytest.mark.parametrize("reply", [True, CapabilityResult(external_ref=42)])
def test_interrupted_yes(store, reply):
    replies = iter([reply, False])
    answers = iter([lambda: raising(SystemExit())(), lambda: None])

    def change(cap):
        return replace(cap, handler=lambda i, g: raising(TimeoutError())(),
                       reconciler=lambda i, k: next(replies),
                       verifier=lambda i, r: next(answers)())

    d = Desk(store, change=fields_only("lend_tool", change))
    with pytest.raises(OutcomeUnknown) as lost:
        d.run().act("lend_tool", LEND, key="one")
    with pytest.raises(SystemExit):
        d.guard.reconcile(lost.value.action_id)
    with pytest.raises(OutcomeUnknown, match="conflicting"):
        d.guard.reconcile(lost.value.action_id)
    assert store.action(lost.value.action_id).reason_code == "conflicting_reply"


def test_no_read_after_send(store):
    d = Desk(store)
    action = store.action

    def read(key):
        row = action(key)
        if row.status == S.STARTED and d.library.did("lend_tool"):
            raise StoreUnavailable("read after send")
        return row

    store.action = read
    assert d.run().act("lend_tool", LEND, key="loan").verified
    assert d.library.did("lend_tool") == 1

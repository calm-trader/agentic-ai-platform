"""Two workers can check one delivery. A retry can reach a store that already committed."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event

import pytest

from causeway.contracts.store import ActionStatus as S
from causeway.errors import OutcomeUnknown
from causeway.evidence import events
from causeway.registry import CapabilityResult
from guard_kit import LEAD, LEND, Desk, ToolLibrary, fields_only


def pending(store, verify, lookup, ref=42, *, lost=False):
    loans = ToolLibrary()

    def send(intent, grant):
        loans.write(intent, grant)
        if lost:
            raise TimeoutError
        return CapabilityResult(external_ref=ref)

    def change(cap):
        return replace(cap, handler=send,
                       verifier=lambda i, r: verify(r),
                       reconciler=lookup)

    desk = Desk(store, loans, change=fields_only("lend_tool", change))
    with pytest.raises(OutcomeUnknown) as stopped:
        desk.run().act("lend_tool", LEND, key="loan")
    return desk, stopped.value.action_id


@pytest.mark.parametrize("late", [True, None])
def test_late_answer(store, late):
    checking, release = Event(), Event()
    answers = iter([None, "wait", False])
    lookups = iter([True if late is None else None, None])

    def verify(result):
        answer = next(answers)
        if answer == "wait":
            checking.set()
            assert release.wait(10)
            return late
        return answer

    desk, action = pending(store, verify, lambda i, k: next(lookups))
    with ThreadPoolExecutor(1) as pool:
        slow = pool.submit(desk.guard.reconcile, action)
        try:
            assert checking.wait(10)
            with pytest.raises(OutcomeUnknown, match="lookup in progress"):
                desk.guard.reconcile(action)
            assert store.action(action).receipt.verified is None
        finally:
            release.set()
        if late:
            assert slow.result().verified
        else:
            with pytest.raises(OutcomeUnknown, match="not checked"):
                slow.result()
            with pytest.raises(OutcomeUnknown, match="landed"):
                desk.guard.reconcile(action)
            saved = store.action(action)
            assert saved.receipt.verified is False
            with pytest.raises(OutcomeUnknown):
                desk.guard.reconcile(action)
            assert store.action(action) == saved
    store.verify()

def test_pending_yes(store):
    answers = iter([None, True])
    desk, action = pending(store, lambda result: next(answers), lambda i, k: None)
    receipt = desk.guard.reconcile(action)
    assert receipt.verified
    assert store.action(action).status is S.SUCCEEDED


def test_saved_no_with_old_reason(store):
    answers = iter([None, True])
    desk, action = pending(store, lambda result: next(answers), lambda i, k: None)
    row = store.action(action)
    event = desk.guard._event(row.intent, events.ACTION_RECONCILED,
                              {"landed": None, "verified": False})
    saved = store.move_action(action, events=[event],
                              revision=row.revision, receipt=replace(row.receipt, verified=False))
    assert not saved.verification_pending
    with pytest.raises(OutcomeUnknown):
        desk.guard.reconcile(action)
    assert store.action(action) == replace(saved, revision=saved.revision + 2)


def settle(desk, action):
    desk.platform.approvals.settle(action_id=action, person=LEAD, happened=True,
                                   reason="The loan is on file", now=desk.now)


def test_missing_id_after_settlement(store):
    seen, asked = [], []

    def lookup(intent, key):
        asked.append(key)
        return CapabilityResult(external_ref=42)

    def verify(result):
        ref = result.external_ref
        seen.append(ref)
        return None if len(seen) == 1 else ref == 42

    desk, action = pending(store, verify, lookup, ref=None)
    settle(desk, action)
    with pytest.raises(OutcomeUnknown, match="landed but unverified"):
        desk.guard.reconcile(action)
    assert asked == [store.action(action).intent.idempotency_key]
    assert seen == [None, None] and store.action(action).given_ref is None


@pytest.mark.parametrize("answer", [None, False])
def test_known_id(store, answer):
    seen, asked = [], []

    def verify(result):
        ref = result.external_ref
        seen.append(ref)
        return answer if len(seen) == 1 else ref == 0

    desk, action = pending(store, verify, lambda i, k: asked.append(k), ref=0)
    settle(desk, action)
    if answer is False:
        with pytest.raises(OutcomeUnknown, match="landed but unverified"):
            desk.guard.reconcile(action)
    else:
        assert desk.guard.reconcile(action).verified is (answer is None)
    assert len(asked) == int(answer is None)
    assert seen == ([0] if answer is False else [0, 0])


def test_lost_record_after_timeout(store):
    seen = []

    def verify(result):
        seen.append((result.external_ref, result.subject))
        return None if len(seen) == 1 else seen[-1] == (42, "M-1001")

    def lookup(intent, key):
        return CapabilityResult(external_ref=42, subject=intent.subject)

    desk, action = pending(store, verify, lookup, lost=True)
    settle(desk, action)
    with pytest.raises(OutcomeUnknown, match="not checked yet"):
        desk.guard.reconcile(action)
    assert store.action(action).given_ref == 42
    assert desk.guard.reconcile(action).verified
    assert seen == [(42, "M-1001")] * 2


@pytest.mark.parametrize("wrong", [False, True])
def test_id_only_lookup(store, wrong):
    seen = []

    def verify(intent, result):
        seen.append((result.external_ref, result.output))
        return None if len(seen) == 1 else seen[-1] == (42, {"reference": "REF-1"})

    def change(cap):
        return replace(cap, handler=lambda i, g: replace(cap.handler(i, g), external_ref=None),
                       verifier=verify, reconciler=lambda i, k: CapabilityResult(
                           external_ref=42, subject="M-2002" if wrong else i.subject,
                       ))

    desk = Desk(store, change=fields_only("lend_tool", change))
    with pytest.raises(OutcomeUnknown) as stopped:
        desk.run().act("lend_tool", LEND, key="loan")
    action = stopped.value.action_id
    settle(desk, action)
    with pytest.raises(OutcomeUnknown, match="conflicting" if wrong else "landed but unverified"):
        desk.guard.reconcile(action)
    row = store.action(action)
    assert row.given_ref is None and row.receipt.output == {"reference": "REF-1"}
    if wrong:
        assert len(seen) == 1 and row.reason_code == "conflicting_reply"
    else:
        assert seen[-1] == (None, {"reference": "REF-1"})

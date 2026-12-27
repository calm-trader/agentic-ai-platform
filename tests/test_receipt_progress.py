"""Two workers can check one delivery. A retry can reach a store that already committed."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event

import pytest

from causeway.contracts.store import ActionStatus as S
from causeway.errors import ContractViolation, OutcomeUnknown
from causeway.evidence import events, reconstruct
from causeway.registry import CapabilityResult
from causeway.stores import SqliteStore
from guard_kit import LEAD, LEND, Desk, fields_only
from test_guard_items import ASK, IDS, Loans

CONFLICT = r"^progress: item already recorded: repeat the original event$"


def pending(store, index, verify, lookup, ref=42, *, lost=False):
    loans = Loans()

    def send(intent, grant):
        loans.lend(intent, grant)
        if intent.item_index != index:
            return CapabilityResult(external_ref=7)
        if lost:
            raise TimeoutError
        return CapabilityResult(external_ref=ref)

    def change(cap):
        return replace(loans.batch(cap) if index is not None else cap, handler=send,
                       verifier=lambda i, r: i.item_index != index or verify(r),
                       reconciler=lookup)

    desk = Desk(store, loans, change=fields_only("lend_tool", change))
    with pytest.raises(OutcomeUnknown) as stopped:
        desk.run().act("lend_tool", LEND if index is None else ASK, key="loan")
    return desk, stopped.value.action_id


@pytest.mark.parametrize("index", [None, 1, 2])
@pytest.mark.parametrize("late", [True, None])
def test_late_answer(store, index, late):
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

    desk, action = pending(store, index, verify, lambda i, k: next(lookups))
    with ThreadPoolExecutor(1) as pool:
        slow = pool.submit(desk.guard.reconcile, action)
        try:
            assert checking.wait(10)
            with pytest.raises(OutcomeUnknown, match="verification failed"):
                desk.guard.reconcile(action)
            saved = store.action(action)
            assert saved.receipt.verified is False and saved.receipt.items_done == index
            head = store.head()
        finally:
            release.set()
        message = r"^action: verification failed: check the record$"
        with pytest.raises(ContractViolation, match=message):
            slow.result()
    assert store.action(action) == saved and store.head() == head
    store.verify()


@pytest.mark.parametrize("index", [None, 1, 2])
def test_pending_yes(store, index):
    answers = iter([None, True])
    desk, action = pending(store, index, lambda result: next(answers), lambda i, k: None)
    receipt = desk.guard.reconcile(action)
    assert receipt.verified and receipt.items_done == (None if index is None else index + 1)
    assert store.action(action).status is (S.PART_DONE if index == 1 else S.SUCCEEDED)


@pytest.mark.parametrize("index", [None, 1, 2])
def test_saved_no_with_old_reason(store, index):
    answers = iter([None, True])
    desk, action = pending(store, index, lambda result: next(answers), lambda i, k: None)
    row = store.action(action)
    event = desk.guard._event(row.intent, events.ACTION_RECONCILED,
                              {"landed": None, "verified": False})
    saved = store.move_action(action, expected=S.UNVERIFIED, to=S.UNVERIFIED, events=[event],
                              receipt=replace(row.receipt, verified=False))
    assert not saved.verification_pending
    with pytest.raises(OutcomeUnknown):
        desk.guard.reconcile(action)
    assert store.action(action) == saved


def settle(desk, action):
    desk.platform.approvals.settle(action_id=action, person=LEAD, happened=True,
                                   reason="The loan is on file", now=desk.now)


@pytest.mark.parametrize("index", [None, 1, 2])
def test_missing_id_after_settlement(store, index):
    seen, asked = [], []

    def lookup(intent, key):
        asked.append((intent.item_index, key))
        return CapabilityResult(external_ref=42)

    def verify(result):
        ref = result.external_ref
        seen.append(ref)
        return None if len(seen) == 1 else ref == 42

    desk, action = pending(store, index, verify, lookup, ref=None)
    settle(desk, action)
    assert desk.guard.reconcile(action).verified
    assert asked == [(index, desk.library.calls[-1].idempotency_key)]
    assert seen == [None, 42] and store.action(action).given_ref == 42


@pytest.mark.parametrize("index", [None, 1])
@pytest.mark.parametrize("answer", [None, False])
def test_known_id(store, index, answer):
    seen, asked = [], []

    def verify(result):
        ref = result.external_ref
        seen.append(ref)
        return answer if len(seen) == 1 else ref == 0

    desk, action = pending(store, index, verify, lambda i, k: asked.append(k), ref=0)
    settle(desk, action)
    if answer is False and index is None:
        with pytest.raises(OutcomeUnknown, match="landed but unverified"):
            desk.guard.reconcile(action)
    else:
        assert desk.guard.reconcile(action).verified is (answer is None)
    assert len(asked) == int(answer is None)
    assert seen == ([0] if answer is False else [0, 0])


@pytest.mark.parametrize("index", [None, 1])
def test_lost_record_after_timeout(store, index):
    seen = []

    def verify(result):
        seen.append((result.external_ref, result.subject))
        return None if len(seen) == 1 else seen[-1] == (42, "M-1001")

    def lookup(intent, key):
        return CapabilityResult(external_ref=42, subject=intent.subject)

    desk, action = pending(store, index, verify, lookup, lost=True)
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
    if wrong:
        with pytest.raises(OutcomeUnknown, match="landed but unverified"):
            desk.guard.reconcile(action)
        assert len(seen) == 1 and store.action(action).reason_code == "wrong_record"
    else:
        assert desk.guard.reconcile(action).output == {"reference": "REF-1"}
        assert store.action(action).given_ref == 42


def dispatch(store, *, retry=False, lose_last=False):
    loans = Loans()
    written = []
    append = store.append

    def send(intent, grant):
        loans.lend(intent, grant)
        if lose_last and intent.item_index == 2:
            raise TimeoutError
        return CapabilityResult(external_ref=intent.item_index + 7)

    def save(event, **reply):
        link = append(event, **reply)
        if event.event_type == events.ITEM_DONE:
            written.append((event, reply, link))
            if retry and event.payload["index"] == 0:
                written.append((event, reply, append(event, **reply)))
        return link

    store.append = save
    desk = Desk(store, loans, change=fields_only(
        "lend_tool", lambda cap: replace(loans.batch(cap), handler=send),
    ))
    run = desk.run()
    if lose_last:
        with pytest.raises(OutcomeUnknown) as stopped:
            run.act("lend_tool", ASK, key="loan")
        receipt = desk.guard.reconcile(stopped.value.action_id)
    else:
        receipt = run.act("lend_tool", ASK, key="loan")
    return desk, written, receipt


def test_repeat_progress(store):
    desk, written, receipt = dispatch(store, retry=True, lose_last=True)
    assert [intent.item for intent, _ in desk.library.asked] == [IDS[2]]
    assert receipt.items_done == 3 and receipt.verified
    assert written[0] == written[1] and len(desk.events(events.ITEM_DONE)) == 2
    assert reconstruct(store, receipt.run_id).actions[receipt.action_id]["items_done"] == 3
    store.verify()


def test_each_item(store):
    desk, written, receipt = dispatch(store)
    assert receipt.items_done == 3
    assert [draft.payload["index"] for draft, _, _ in written] == [0, 1, 2]
    assert desk.events(events.ITEM_DONE) == [link for _, _, link in written]
    store.verify()


def test_retry_after_restart(tmp_path):
    path = tmp_path / "loans.db"
    with SqliteStore(path) as store:
        _, written, receipt = dispatch(store)
        head, saved = store.head(), store.action(receipt.action_id)
    with SqliteStore(path) as reopened:
        for draft, reply, link in written:
            assert reopened.append(draft, **reply) == link
        assert reopened.head() == head and reopened.action(receipt.action_id) == saved
        reopened.verify()


def first_progress(store, outcome):
    from store_helpers import begin, draft, proposed, record

    item = replace(record(items_argument="tags"), item_tags=("one", "two"))
    store.create_action(item, proposed(item))
    begin(store, item)
    return draft(events.ITEM_DONE, action_id=item.intent.action_id,
                 payload={"index": 0, "outcome": outcome})


def test_retry_after_default_change(store):
    event = first_progress(store, "done")
    store.use_default_retention("first")
    first = store.append(event, given_item=0, given_ref=42)
    store.use_default_retention("second")
    head = store.head()
    assert store.append(event, given_item=0, given_ref=42) == first
    assert store.head() == head and first.retention_class == "first"


def test_no_reply_progress(store):
    event = first_progress(store, "not_done")
    first = store.append(event)
    head = store.head()
    assert store.append(event) == first
    with pytest.raises(ContractViolation, match=CONFLICT):
        store.append(replace(event, payload={"index": 0, "outcome": "done"}))
    assert store.head() == head


@pytest.mark.parametrize("change", ["outcome", "detail", "actor", "reference", "extra"])
def test_conflicting_progress(store, change):
    _, written, receipt = dispatch(store)
    draft, reply, _ = written[0]
    if change == "outcome":
        draft = replace(draft, payload={**draft.payload, "outcome": "not_checked"})
        reply = {}  # Progress can also arrive without a reply.
    elif change == "detail":
        draft = replace(draft, protected={"item": "工具\n2"})
    elif change == "extra":
        draft = replace(draft, protected={**draft.protected, "reply_digest": "changed"})
    elif change == "actor":
        draft = replace(draft, actor="other")
    else:
        reply = {**reply, "given_ref": "7"}
    head, saved = store.head(), store.action(receipt.action_id)
    with pytest.raises(ContractViolation, match=CONFLICT):
        store.append(draft, **reply)
    assert store.head() == head and store.action(receipt.action_id) == saved
    store.verify()


def waiting(store):
    desk, action = pending(store, 1, lambda result: True, lambda i, k: None, lost=True)
    settle(desk, action)
    row = store.action(action)
    assert row.receipt.items_done == 1 and row.given_item == 0
    return row, desk.guard._event(row.intent, events.ACTION_RECONCILED, {})


@pytest.mark.parametrize("verified", [True, False, None])
@pytest.mark.parametrize("reply", [{"given_item": 0, "given_ref": 7}, {"given_ref": 7},
                                   {"given_item": True, "given_ref": 42}])
def test_wrong_reply(store, verified, reply):
    row, event = waiting(store)
    head = store.head()
    message = r"^reference: wrong delivery: use the pending receipt index$"
    with pytest.raises(ContractViolation, match=message):
        store.verify_settled(row, verified, event, **reply)
    assert store.head() == head and store.action(row.intent.action_id) == row


def test_pending_reply(store):
    row, event = waiting(store)
    store.verify_settled(row, True, event, given_item=1, given_ref=42)
    saved = store.action(row.intent.action_id)
    assert saved.receipt.items_done == 2 and saved.receipt.verified
    assert (saved.given_item, saved.given_ref) == (1, 42)
    store.verify()

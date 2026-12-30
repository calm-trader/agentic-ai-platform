"""Use the first observation, across releases, interrupted closes and competing writes."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event

import pytest

from causeway.contracts.policy import Obligation
from causeway.contracts.risk import RiskTier
from causeway.contracts.store import ActionStatus as S
from causeway.errors import ContractViolation, OutcomeUnknown, StoreUnavailable
from causeway.evidence import events
from causeway.registry import CapabilityResult
from guard_kit import AUDITOR, LEND, NOTICE, Desk, fields_only
from store_helpers import begin, move, proposed, receipt_for, record, told
from test_guard_last_moment import releases_fields, rule
from test_guard_stuck import in_doubt
from test_receipt_progress import pending, settle
from test_speech import PAID, REFUND_AND_SAY, office


def test_original_words(store):
    sent = []

    def send(intent, grant, text):
        sent.append(text)
        return CapabilityResult(external_ref="sent")

    words = replace(PAID, deliver=send)
    desk = office(words, store=store)
    run, pause = desk.approved(run=desk.run(capabilities=REFUND_AND_SAY))
    desk.resume(pause)
    original = run.say("paid", action=pause.action_id)
    changed = replace(words, version="2", text="New wording: {amount} {currency}.")
    again = office(changed, store=store).run(capabilities=REFUND_AND_SAY)
    assert again.say("paid", action=pause.action_id) == original
    assert sent == [original.text]


@pytest.mark.parametrize("manual", [True, False])
def test_start(store, manual):
    desk = Desk(store)
    store._clock = lambda: desk.now.replace(second=42)
    first = desk.now
    action = in_doubt(desk)
    desk.wait(minutes=2)
    if manual:
        settle(desk, action)
    else:
        def successor(cap):
            return replace(cap, version="2", reconciles_versions=frozenset({"1"}),
                           risk_tier=RiskTier.R3_CUSTOMER_IMPACT)
        other = Desk(store, desk.library, change=fields_only("lend_tool", successor))
        desk.library.confirms = None
        with pytest.raises(OutcomeUnknown):
            other.guard.reconcile(action)
        desk.wait(hours=1)
        desk.library.confirms = True
        assert other.guard.reconcile(action).verified
    receipt = store.action(action).receipt
    assert (receipt.executed_at, receipt.risk_tier) == (first, RiskTier.R2_REVERSIBLE_WRITE)
    assert desk.library.did("lend_tool") == 1


def test_late_output(store):
    def change(cap):
        found = CapabilityResult({"reference": "ABC-77"}, external_ref=77)
        return replace(cap, handler=lambda i, g: CapabilityResult(external_ref=77),
                       verifier=lambda i, r: True if r.output else None,
                       reconciler=lambda i, k: found)

    d = Desk(store, change=fields_only("lend_tool", change))
    with pytest.raises(OutcomeUnknown) as lost:
        d.run().act("lend_tool", LEND, key="one")
    with pytest.raises(OutcomeUnknown, match="not checked"):
        d.guard.reconcile(lost.value.action_id)
    assert not store.action(lost.value.action_id).receipt.output


def demand(name):
    return rule("tell", name, obligations=frozenset({Obligation.RECORD_DISCLOSURE}))


def disclosed(desk):
    return [
        (event.payload["certain"],
         desk.store.protected(event.protected_ref, reader=AUDITOR, reason="fields")["what"])
        for event in desk.events(events.DISCLOSURE_RECORDED)
    ]


@pytest.mark.parametrize("reported", [("name",), (), None])
def test_close_interrupted(store, reported):
    starts = []

    def change(cap):
        def send(intent, grant):
            starts.append(store.action(intent.action_id))
            return replace(cap.handler(intent, grant), disclosed=reported)
        return replace(releases_fields(cap), handler=send)

    d = Desk(store, rules=(demand("send_notice"),), change=fields_only("send_notice", change))
    _, pause = d.approved("send_notice", {**NOTICE, "fields": ["name", "email"]})
    original = store.move_action

    def interrupt(action, **kwargs):
        if kwargs["events"][0].event_type == events.ACTION_SUCCEEDED:
            store.move_action = original
            raise StoreUnavailable("lost close")
        return original(action, **kwargs)

    store.move_action = interrupt
    with pytest.raises(OutcomeUnknown):
        d.resume(pause)
    assert d.guard.reconcile(pause.action_id).verified
    assert d.library.did("send_notice") == 1
    assert starts[0].released is None and starts[0].permitted == {"name", "email"}
    if reported is None:
        assert disclosed(d) == [(False, ["email", "name"])]
    else:
        assert disclosed(d) == [(True, list(reported))]


@pytest.mark.parametrize("slow_report", [True, False])
def test_concurrent_reports(store, slow_report):
    waiting, finish = Event(), Event()
    one = CapabilityResult(disclosed=("loan",))
    answers = iter((one, True) if slow_report else (True, one))
    checks = iter(("initial", "slow", "fast"))

    def verify(result):
        if next(checks) == "slow":
            waiting.set()
            assert finish.wait(10)
        return None

    desk, action = pending(store, verify, lambda i, k: next(answers))
    with ThreadPoolExecutor(1) as pool:
        slower = pool.submit(desk.guard.reconcile, action)
        try:
            assert waiting.wait(10)
            with pytest.raises(OutcomeUnknown):
                desk.guard.reconcile(action)
        finally:
            finish.set()
        with pytest.raises((OutcomeUnknown, ContractViolation)):
            slower.result()
    with pytest.raises(OutcomeUnknown, match="not checked"):
        desk.guard.reconcile(action)
    assert store.action(action).released is None
    assert store.action(action).verification_pending
    observed = desk.events(events.REPLY_OBSERVED)
    assert len(observed) == 2
    reports = [store.protected(event.protected_ref, reader=AUDITOR,
                               reason="check late report") for event in observed]
    assert reports[0 if slow_report else 1]["disclosed"] == ["loan"]
    assert reports[1 if slow_report else 0]["landed"] is True
    assert desk.library.did("lend_tool") == 1


def test_removed_lookup(store):
    desk = Desk(store)
    action = in_doubt(desk)
    with pytest.warns(RuntimeWarning, match="open action"):
        other = Desk(store, desk.library, change=fields_only(
            "lend_tool", lambda cap: replace(cap, reconciler=None)))
    assert [item.action_id for item in other.guard.beyond_reconciling()] == [action]
    with pytest.raises(OutcomeUnknown, match="lend_tool@1"):
        other.guard.reconcile(action)


def test_batch(store):
    item = record()
    store.create_action(item, iter(proposed(item)))
    begin(store, item)
    store.move_action(item.intent.action_id, revision=store.action(item.intent.action_id).revision,
                      events=iter([told(item, events.ACTION_SUCCEEDED)]))
    assert [e.event_type for e in store.events()] == [
        events.ACTION_PROPOSED, events.ACTION_STARTED, events.ACTION_SUCCEEDED,
    ]


def test_other_receipt(store):
    item = record()
    store.create_action(item, proposed(item))
    begin(store, item)
    with pytest.raises(ContractViolation, match="receipt"):
        move(store, item, "tool.action_succeeded", receipt=receipt_for(record()))
    move(store, item, "tool.action_succeeded", receipt=receipt_for(item))


def test_contradiction(store):
    item = record()
    store.create_action(item, proposed(item))
    begin(store, item)
    move(store, item, "tool.action_unknown")
    with pytest.raises(ContractViolation, match=r"receipt|does not say"):
        move(store, item, "tool.action_reconciled", payload={"landed": True, "verified": True},
             receipt=replace(receipt_for(item), verified=False))
    assert store.action(item.intent.action_id).status is S.UNKNOWN


@pytest.mark.parametrize("wrong", ["action_digest", "policy_version", "decision_id",
                                    "run_id", "build", "idempotency_key", "capability"])
def test_misbound(store, wrong):
    item = record()
    store.create_action(item, proposed(item))
    begin(store, item)
    with pytest.raises(ContractViolation, match="receipt"):
        move(store, item, "tool.action_succeeded",
             receipt=replace(receipt_for(item), **{wrong: "other"}))


def test_wrong_verification(store):
    item = record()
    store.create_action(item, proposed(item))
    begin(store, item)
    with pytest.raises(ContractViolation, match="verification"):
        store.move_action(
            item.intent.action_id, revision=store.action(item.intent.action_id).revision,
            events=[told(item, events.ACTION_SUCCEEDED, payload={"verified": False})],
        )


@pytest.mark.parametrize("reported", [True, False])
def test_late_conflicting_lookup(store, reported):
    earlier = CapabilityResult({"reference": "early"}, external_ref=42,
                               disclosed=("first",) if reported else None)
    later = CapabilityResult({"reference": "late"}, external_ref=42,
                             disclosed=("second",) if reported else None)

    def lookup(intent, key):
        if not called:
            called.append(key)
            with pytest.raises(OutcomeUnknown):
                d.guard.reconcile(action)
            return earlier
        return later

    called = []
    d, action = pending(store, lambda _: None, lookup, lost=True)
    with pytest.raises(OutcomeUnknown, match="not checked"):
        d.guard.reconcile(action)
    with pytest.raises(OutcomeUnknown, match="conflicting"):
        d.guard.reconcile(action)
    row = store.action(action)
    assert row.receipt.output == {"reference": "early"}
    assert row.released == ({"first"} if reported else None)
    assert row.status == S.UNVERIFIED
    assert row.reason_code == "conflicting_reply"
    assert d.library.did("lend_tool") == 1


def test_ack_is_not_a_field_report(store):
    desk = Desk(store, rules=(demand("lend_tool"),))
    loan = desk.run().act("lend_tool", LEND, key="loan")
    assert loan.output == {"reference": "REF-1"}
    assert store.action(loan.action_id).released is None
    assert disclosed(desk) == [(False, ["reference"])]


def test_conflicting_delivery(store):
    answers = iter([None, True])
    desk, action = pending(store, lambda _: next(answers), lambda i, k: False)
    with pytest.raises(OutcomeUnknown, match="conflicting"):
        desk.guard.reconcile(action)
    row = store.action(action)
    assert row.status == S.UNVERIFIED and row.reason_code == "conflicting_reply"
    assert row.receipt.verified is None
    assert desk.library.did("lend_tool") == 1


def test_serial_output(store):
    first = CapabilityResult({"reference": "early"}, external_ref=42)
    later = replace(first, output={"reference": "late"})
    answers = iter([first, later])
    d, action = pending(store, lambda _: None, lambda i, k: next(answers), lost=True)
    with pytest.raises(OutcomeUnknown, match="not checked"):
        d.guard.reconcile(action)
    with pytest.raises(OutcomeUnknown, match="conflicting"):
        d.guard.reconcile(action)
    assert store.action(action).receipt.output == first.output


@pytest.mark.parametrize("withdrawn", [False, True])
def test_recovered_quote(store, withdrawn, monkeypatch):
    from causeway.contracts.identity import DataClass
    from causeway.knowledge import Chunk
    from causeway.sdk import NOBODY
    from guard_kit import CLERK, LEAD, NOW

    desk = office(quote=True, store=store)
    run = desk.run(capabilities=frozenset({"say.quote"}), subject=NOBODY)
    pages = desk.platform.retrieval
    page = Chunk("returns", "Return within 90 days.", "guide", "1", "desk", DataClass.PUBLIC,
                 NOW, tenant=CLERK.tenant, reviewed_until=NOW.date())
    pages.ingest(page)
    with monkeypatch.context() as m:
        m.setattr(desk.guard, "_verify_effect", lambda a: setattr(a, "unchecked", True))
        with pytest.raises(OutcomeUnknown) as lost:
            run.quote(page.citation())
    if withdrawn:
        editor = replace(LEAD, roles=frozenset({"platform-approver"}))
        pages.withdraw(page.citation(), person=editor, reason="The return period changed")
    checked = desk.guard.reconcile(lost.value.action_id)
    assert checked.verified
    assert checked.output == ({} if withdrawn else {"text": page.text})

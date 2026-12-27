"""Run each path with the subject on the record and two near neighbours."""

from dataclasses import replace

import pytest
from tests.protect_support import envelope

from causeway.conformance.adapters import check_adapters
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.policy import Effect
from causeway.errors import (
    ApprovalRequired,
    AttenuationViolation,
    ContractViolation,
    NotExecuted,
    OutcomeUnknown,
    ReplayDetected,
)
from causeway.registry import CapabilityResult
from causeway.runtime.workflow import RunStatus, WorkflowRunner
from causeway.stores import MemoryStore
from causeway.templates.general.app import build
from guard_kit import AUTHORITY, CLERK, LEAD, LEND, READ, Desk
from policy_kit import Case, engine
from test_guard_results import returning
from test_guard_run import _refund, workflow
from test_memory_plane import NOTES, PREFERENCE, approved, notes_desk, plane, read, write
from test_party_delivery import delivery, names
from test_repeats import READS_WAIT
from test_retrieval_gateway import chart, found, gateway
from test_speech import FIXED, PAID, office

SUBJECT = "M-1001"
OTHERS = ("M-01001", "m-1001")


def delegation(store, subject):
    d = Desk(store)
    parent = d.run().delegation

    def child():
        return d.platform.issuer.attenuate(parent, subject=subject, now=d.now)

    if subject == SUBJECT:
        assert child().body.subject == SUBJECT
    else:
        with pytest.raises(AttenuationViolation, match="different subject"):
            child()


def guard(store, subject):
    d = Desk(store, change=names)
    run = d.run()

    def lend():
        return run.act("lend_tool", dict(LEND, member_id=subject), key="loan")

    if subject == SUBJECT:
        assert lend().verified
    else:
        assert d.refused(lend) == "subject_mismatch"


def policy(store, subject):
    answer = Case(run_subject=SUBJECT, intent={"subject": subject}).decide(engine())
    if subject == SUBJECT:
        assert answer.effect is Effect.ALLOW
    else:
        assert (answer.effect, answer.reason_code) == (Effect.DENY, "subject_out_of_scope")


def retrieval(store, subject):
    documents = gateway(chart(subject=subject))
    assert found(documents, envelope(subject=SUBJECT), "phi") == (
        ["chart"] if subject == SUBJECT else []
    )


def memory_read(store, subject):
    memory, _ = plane()
    write(memory, envelope(subject=subject), PREFERENCE, labels=frozenset({"phi"}))
    assert (read(memory, envelope(subject=SUBJECT), PREFERENCE) is not None) == (subject == SUBJECT)


def memory_retry(store, subject):
    d = notes_desk(store)
    first = d.run(subject=subject, capabilities=NOTES)
    note = approved(d, lambda: first.remember("time", "morning", scope=PREFERENCE))
    run = d.run(capabilities=NOTES)
    if subject == SUBJECT:
        assert run.remember("time", "morning", scope=PREFERENCE).action_id == note.action_id
    else:
        with pytest.raises(ApprovalRequired):
            run.remember("time", "morning", scope=PREFERENCE)


def memory_pending(store, subject):
    d = notes_desk(store)
    run = d.run(capabilities=NOTES)
    with pytest.raises(ApprovalRequired) as wait:
        run.remember("time", "morning", scope=PREFERENCE)
    record = store.action(wait.value.action_id)
    body = replace(run.delegation.body, subject=subject)
    memory = d.platform.memory
    owner = memory._owner(body, PREFERENCE, None, writing=True)
    key = memory._keep_key(body, owner, record.written, now=d.now)
    assert (key == record.delegation.body.idempotency_key) == (subject == SUBJECT)


def result(store, subject):
    reply = CapabilityResult({"tools_out": 3}, subject=subject, tenant=CLERK.tenant)
    run = returning(store, "read_member", reply).run()
    if subject == SUBJECT:
        assert run.act("read_member", READ).output == reply.output
    else:
        with pytest.raises(NotExecuted):
            run.act("read_member", READ)
        assert store.actions()[0].reason_code == "wrong_record"


def lookup(store, subject):
    reply = CapabilityResult(subject=subject, external_ref=42)
    d, action = delivery(store, iter([reply]), lambda seen: True)
    if subject == SUBJECT:
        assert d.guard.reconcile(action).verified
    else:
        with pytest.raises(OutcomeUnknown):
            d.guard.reconcile(action)
        assert store.action(action).reason_code == "wrong_record"


def citation(store, subject):
    d = office(PAID, store=store, change=names)
    paid = d.resume(d.approved()[1])
    run = d.run(subject=subject, capabilities=frozenset({"say.paid"}))
    if subject == SUBJECT:
        assert run.say("paid", action=paid.action_id).text
    else:
        assert d.refused(lambda: run.say("paid", action=paid.action_id)) == "action_of_another"


def words(store, subject):
    d = office(FIXED, store=store)
    run = d.run(capabilities=frozenset({"say.hours"}))
    record = store.action(run.say("hours").action_id)
    record = replace(record, intent=replace(record.intent, subject=subject))
    assert d.guard._delivered_words(record) == ({"text": FIXED.text} if subject == SUBJECT else {})


def repeat(store, subject):
    d = office(FIXED, store=store)
    caps = frozenset({"say.hours"})
    first = d.run(subject=subject, capabilities=caps).say("hours", key="hours")
    run = d.run(capabilities=caps)

    def again():
        return run.act("say.hours", {"channel": "reply"}, key="hours")

    if subject == SUBJECT:
        assert again().action_id == first.action_id
    else:
        assert d.refused(again) == "idempotency_key_conflict"


def waiting(store, subject):
    d = Desk(store, rules=(READS_WAIT,), change=lambda c: replace(c, approval=AUTHORITY))
    run = d.run()
    _, wait = d.waiting("read_member", READ, run=run)
    record = store.action(wait.action_id)
    attempt = d.guard._again(record)
    attempt.capability = d.platform.registry.get("read_member")
    attempt.delegation = replace(run.delegation, body=replace(run.delegation.body, subject=subject))
    assert (d.guard._same_read_waiting(attempt) is not None) == (subject == SUBJECT)


def keyed_run(store, subject):
    platform = Desk(store).platform
    held = platform.run_id_for("same", principal=CLERK, subject=SUBJECT)
    assert (platform.run_id_for("same", principal=CLERK, subject=subject) == held) == (
        subject == SUBJECT
    )


def owner(store, subject):
    d = Desk(store)
    run = d.run()
    if subject == SUBJECT:
        assert d.run(subject=subject, run_id=run.run_id).run_id == run.run_id
    else:
        with pytest.raises(ContractViolation, match="another person or subject"):
            d.run(subject=subject, run_id=run.run_id)


def resume(store, subject):
    d = Desk(store)
    run = d.run()
    runner = WorkflowRunner(workflow(_refund, "refund_deposit"))
    state = runner.start(run)
    d.vote(state.pending_approval_id)
    saved = store.load_run(run.run_id)
    saved["owner"]["subject"] = subject
    store.save_run(run.run_id, saved)
    if subject == SUBJECT:
        assert runner.resume(run).status is RunStatus.COMPLETED
    else:
        with pytest.raises(ContractViolation, match="same person, purpose and subject"):
            runner.resume(run)


def adapters(store, subject):
    spec = build()
    read_cap, pay = spec.capabilities
    sample, refund = spec.samples

    def change(cap):
        args = tuple(replace(a, pattern=r"[Mm]-[0-9]{4,5}") if a.name == "customer_id" else a
                     for a in cap.arguments)
        return replace(cap, arguments=args)

    seen = set()

    def handler(intent, grant):
        seen.add((intent.subject, intent.resource))
        return CapabilityResult({"paid": 40}, subject=intent.subject)

    first = replace(sample, subject=SUBJECT, arguments=dict(sample.arguments, customer_id=SUBJECT))
    other = replace(sample, subject=subject, arguments={"customer_id": subject,
                                                        "order_id": "ORD-1002"})
    spec = replace(spec, samples=(first, other, refund),
                   capabilities=(replace(change(read_cap), handler=handler), pay))
    checks = check_adapters(spec)
    if subject == SUBJECT:
        assert (subject, "ORD-1001") in seen
        assert all(r.status == "pass" for r in checks if r.check_id == "CW-ADP-01")
    else:
        assert (subject, "ORD-1001") in seen and (SUBJECT, "ORD-1002") in seen


def packet(store, subject):
    d = Desk(store)
    _, wait = d.waiting()
    approvals = d.platform.approvals
    reader = replace(LEAD, id="lead-" + subject)
    item = approvals.look(wait.approval_id, reader=reader, reason="review")

    def vote():
        approver = replace(LEAD, id="lead-" + SUBJECT)
        return approvals.vote(approval_id=wait.approval_id, approver=approver,
                              outcome=DecisionOutcome.APPROVED, now=d.now,
                              packet_digest=item.packet_digest)

    if subject == SUBJECT:
        assert vote().approver_id == "lead-" + SUBJECT
    else:
        with pytest.raises(ContractViolation, match="has not opened"):
            vote()


def previous_votes(store, subject):
    from causeway.stores._rules import check_vote_again

    d = Desk(store)
    _, wait = d.waiting()
    d.vote(wait.approval_id, who=replace(LEAD, id="lead-" + subject))
    item, votes, _ = store.approval(wait.approval_id)
    vote = replace(votes[0], outcome=DecisionOutcome.DENIED, approver_id="lead-" + SUBJECT)
    if subject == SUBJECT:
        check_vote_again(item, votes, vote, cast_before=1)
    else:
        with pytest.raises(ReplayDetected, match="in the meantime"):
            check_vote_again(item, votes, vote, cast_before=1)
        check_vote_again(item, votes, vote, cast_before=0)


def beyond(store, subject):
    d = Desk(store)
    run = d.run()
    earlier = store.action(run.act("lend_tool", LEND, key="first").action_id)
    attempt = d.guard._again(earlier)
    attempt.capability = d.platform.registry.get("lend_tool")
    attempt.delegation = replace(run.delegation, body=replace(run.delegation.body, subject=subject))
    assert (d.guard._beyond(attempt, earlier) is None) == (subject == SUBJECT)


def speech_key(store, subject):
    d = office(FIXED, store=store)
    run = d.run(capabilities=frozenset({"say.hours"}))
    earlier = store.action(run.say("hours").action_id)
    attempt = d.guard._again(earlier)
    attempt.capability = d.platform.registry.get("say.hours")
    attempt.idempotency_key = None
    attempt.delegation = replace(run.delegation, body=replace(run.delegation.body, subject=subject))
    assert (d.guard._scoped_key(attempt) == earlier.intent.idempotency_key) == (subject == SUBJECT)


PATHS = (delegation, guard, policy, retrieval, memory_read, memory_retry, memory_pending,
         result, lookup, citation, words, repeat, waiting, keyed_run, owner, resume, adapters,
         previous_votes, beyond, speech_key)


@pytest.mark.parametrize("path", [*PATHS, packet])
def test_exact_subject(path):
    with MemoryStore() as store:
        path(store, SUBJECT)


@pytest.mark.parametrize("subject", OTHERS)
@pytest.mark.parametrize("path", [*PATHS, packet])
def test_other_subject(path, subject):
    with MemoryStore() as store:
        path(store, subject)

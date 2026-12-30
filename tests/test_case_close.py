"""Check E, D1 to D7. Keep the case through an open action and a new review."""

from dataclasses import replace
from datetime import timedelta

import pytest

from causeway.authority import HmacSigner
from causeway.errors import (
    BudgetExhausted,
    ConfigurationError,
    ContractViolation,
    OutcomeUnknown,
    PolicyDenied,
)
from causeway.runtime import Case, RunBudget, Step, StepOutcome, Workflow, WorkflowRunner
from causeway.sdk import Platform
from guard_kit import KEY, LEAD, LEND, NOTICE, READ, REFUND, DecisionOutcome, raising
from test_repeats import Client
from test_true_numbers import seconds as seconds
from test_workflow_place import CASE, COLLEAGUE, JOURNEY, workflow

NESTED = "run: inside a step: use spawn for a helper, or call the named part"
FIXED = replace(JOURNEY, case=Case("order", "case", "D-####"))
SHORT = replace(JOURNEY, id="phone", case=Case("order", "case", "D-#+"))
FORM = "workflow.case.form: expected D-####: use a new kind for a new form"


@pytest.mark.parametrize("mcp", [False, True])
def test_nested_begin(desk, mcp):
    def serve(run, data):
        with pytest.raises(ContractViolation) as refusal:
            if mcp:
                Client(desk).call("lend_tool", LEND, "second")
            else:
                desk.run().act("lend_tool", LEND, key="second")
        return StepOutcome.finish(reason=str(refusal.value))

    runner = WorkflowRunner(workflow(serve, "lend_tool"))
    assert runner.start(desk.run(), initial=CASE).data["reason"] == NESTED
    assert not desk.library.landed


def test_nested_workflow(desk):
    ready = desk.run()

    def serve(run, data):
        with pytest.raises(ContractViolation) as refusal:
            WorkflowRunner(JOURNEY).start(ready, initial=CASE)
        return StepOutcome.finish(reason=str(refusal.value))

    assert WorkflowRunner(workflow(serve)).start(desk.run()).data["reason"] == NESTED
    assert desk.store.load_run(ready.run_id) is None
    assert WorkflowRunner(JOURNEY).start(ready, initial=CASE).status == "completed"


def test_app_form(desk):
    def build(second):
        Platform.build(replace(desk.platform.spec, workflows=(FIXED, second)), store=desk.store,
                       signer=HmacSigner({"k1": KEY}, "k1"), judge=desk.judge,
                       credentials=desk.broker, clock=lambda: desk.now)

    build(replace(SHORT, case=FIXED.case))
    with pytest.raises(ConfigurationError) as refusal:
        build(SHORT)
    assert FORM in str(refusal.value)


def test_saved_form(desk):
    assert WorkflowRunner(FIXED).start(desk.run(), initial={"case": "D-0017"}).status == "completed"
    run = desk.run()
    with pytest.raises(ConfigurationError) as refusal:
        WorkflowRunner(SHORT).start(run, initial={"case": "D-17"})
    assert str(refusal.value) == FORM
    assert desk.store.load_run(run.run_id) is None and desk.library.did("lend_tool") == 1


def question(run, data):
    if "amount" in data:
        run.act("refund_deposit", dict(REFUND, amount=data["amount"]), part="task")
    else:
        run.act("send_notice", NOTICE, part="task")
    return StepOutcome.finish()


REVIEW = WorkflowRunner(workflow(question, "refund_deposit", "send_notice"))


def denied(desk, **data):
    run = desk.run()
    vote = REVIEW.start(run, initial=dict(CASE, **data))
    desk.vote(vote.pending_approval_id, outcome=DecisionOutcome.DENIED)
    assert REVIEW.resume(run).status == "failed"


def test_letter(desk):
    denied(desk)
    assert REVIEW.start(desk.run(COLLEAGUE), initial=CASE).status == "failed"
    text = "Corrected letter\nYour ladder is due on Monday. Merci, à bientôt."
    desk.library.letters["L-1"] = text
    run = desk.run(COLLEAGUE)
    state = REVIEW.start(run, initial=CASE)
    assert state.status == "waiting"
    packet = desk.store.approval(state.pending_approval_id)[0].packet
    assert packet.preview == {"letter": text} and "earlier no" in str(packet.facts)
    desk.vote(state.pending_approval_id)
    assert REVIEW.resume(run).status == "completed"
    assert desk.library.did("send_notice") == 1


def test_private_no(desk, monkeypatch):
    denied(desk, amount="40.00")
    monkeypatch.setattr(desk.platform.approvals, "_can_read", lambda *args: False)

    def guess(run, data):
        with pytest.raises(PolicyDenied) as refusal:
            question(run, data)
        return StepOutcome.finish(answer=str(refusal.value))

    runner = WorkflowRunner(workflow(guess, "refund_deposit", "send_notice"))
    for amount in ("39.00", "40.00", "41.00"):
        state = runner.start(desk.run(COLLEAGUE), initial=dict(CASE, amount=amount))
        assert state.status == "completed"
        assert state.data["answer"] == "this part of the case is taken, ask the case owner"
        assert not state.earlier and not state.pending
    assert not desk.queue() and not desk.library.landed


def test_age(desk):
    denied(desk, amount="40.00")
    desk.wait(days=31)
    run = desk.run(replace(COLLEAGUE, authenticated_at=desk.now))
    state = REVIEW.start(run, initial=dict(CASE, amount="41.00"))
    item = desk.platform.approvals.look(state.pending_approval_id,
                                       reader=replace(LEAD, authenticated_at=desk.now),
                                       reason="to decide")
    facts = str(item.packet.facts)
    assert "31 days ago" in facts and "last 30 days" not in facts


def after_unknown(desk, follow, *names):
    def pay(run, data):
        try:
            run.act("lend_tool", LEND, part="loan")
        except OutcomeUnknown as exc:
            return StepOutcome.go("follow", check=exc.action_id)
        pytest.fail("expected an unknown result")

    desk.library.after = raising(TimeoutError())
    return WorkflowRunner(Workflow("desk", "1", "pay", (
        Step("pay", pay, edges={"follow"}, capabilities={"lend_tool"}),
        Step("follow", follow, terminal=True, capabilities=set(names)),
    ), case=JOURNEY.case))


def test_tell(desk):
    told = []

    def tell(run, data):
        desk.library.after = lambda: None
        assert run.act("read_member", READ).output
        told.append(data["check"])
        return StepOutcome.finish()

    runner = after_unknown(desk, tell, "read_member")
    run = desk.run()
    state = runner.start(run, initial=CASE)
    assert state.current_step == "follow" and "check" in state.data
    assert told == [state.data["check"]]
    assert state.status == "blocked" and state.error == "work_open"
    assert runner.resume(run).status == "blocked"
    desk.guard.reconcile(told[0])
    assert runner.resume(run).status == "completed"
    assert desk.library.did("lend_tool") == 1


def test_ask(desk):
    def ask(run, data):
        run.act("send_notice", NOTICE, part="tell")
        return StepOutcome.finish()

    state = after_unknown(desk, ask, "send_notice").start(desk.run(), initial=CASE)
    assert state.status == "waiting" and state.pending_approval_id
    assert len(desk.queue()) == 1


def test_conflict(desk):
    def again(run, data):
        desk.library.after = lambda: None
        run.act("lend_tool", LEND, part="second")
        return StepOutcome.finish()

    runner = after_unknown(desk, again, "lend_tool")
    run = desk.run()
    state = runner.start(run, initial=CASE)
    assert state.current_step == "follow" and state.status == "blocked"
    assert desk.library.did("lend_tool") == 1
    desk.guard.reconcile(state.data["check"])
    assert runner.resume(run).status == "completed"
    assert desk.library.did("lend_tool") == 2


def test_earlier(desk):
    desk.library.after = raising(TimeoutError())
    runner = WorkflowRunner(JOURNEY)
    first = runner.start(desk.run(), initial=CASE)
    second = runner.start(desk.run(), initial=CASE)
    assert second.earlier == [first.pending_action_id]
    assert second.status == "blocked" and desk.library.did("lend_tool") == 1


def write(desk, run):
    return desk.platform.memory.write(delegation=run.delegation, vault=desk.guard.vault(run.run_id),
                                      key="k", value="note", provenance="app", now=desk.now)


def test_note(desk):
    assert write(desk, desk.run()).value == "note"


@pytest.mark.parametrize("helper", [False, True])
def test_note_time(desk, seconds, helper):
    run = desk.run(budget=RunBudget(max_active_time=timedelta(seconds=1)))
    caller = run.spawn(capabilities=frozenset({"read_member"})) if helper else run
    with run.budget._working():
        seconds[0] += 2
    with pytest.raises(BudgetExhausted):
        write(desk, caller)


def test_note_step(desk, seconds):
    def serve(run, data):
        seconds[0] += 2
        with pytest.raises(BudgetExhausted):
            write(desk, run)
        return StepOutcome.finish()

    run = desk.run(budget=RunBudget(max_active_time=timedelta(seconds=1)))
    state = WorkflowRunner(workflow(serve)).start(run)
    assert state.error == BudgetExhausted.reason_code

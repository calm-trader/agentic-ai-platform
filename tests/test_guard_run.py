"""``AgentRun`` and the workflow runner on top of the guard: pausing, resuming, rejoining."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest

from causeway.contracts.action import ResultClass
from causeway.contracts.delegation import BreakGlass, Constraints
from causeway.contracts.judgment import Noul, Question, SystemOne
from causeway.contracts.risk import RiskTier
from causeway.contracts.store import ActionStatus
from causeway.errors import (
    ApprovalRequired,
    AttenuationViolation,
    BudgetExhausted,
    ContractViolation,
    NotExecuted,
    OutcomeUnknown,
    PolicyDenied,
    StoreUnavailable,
)
from causeway.evidence import events
from causeway.evidence.replay import forensic_package
from causeway.registry.capability import OutputSpec
from causeway.runtime.budgets import RunBudget
from causeway.runtime.workflow import (
    ENDED,
    RESUMABLE,
    RunState,
    RunStatus,
    Step,
    StepOutcome,
    Workflow,
    WorkflowRunner,
)
from causeway.sdk import AgentRun
from causeway.verify.falsify import FalsificationSuite, Falsifier
from causeway.verify.supervisors import Position, ReviewCase, SupervisorVerdict
from guard_kit import (
    CLERK,
    LEND,
    OTHER_CLERK,
    READ,
    REFUND,
    SECOND_LEAD,
    SELL,
    WORKLOAD,
    Desk,
    assert_says_little,
    fields_only,
    nothing_ran,
    raising,
)


def workflow(step: Any, *capabilities: str) -> Workflow:
    return Workflow(
        id="desk",
        version="1",
        start="serve",
        steps=(Step("serve", step, capabilities=frozenset(capabilities), terminal=True),),
    )


def _lend(run: Any, state: Mapping[str, Any]) -> StepOutcome:
    receipt = run.act("lend_tool", LEND, key="lend-1")
    return StepOutcome.finish(lent=receipt.action_id)


LENDING = workflow(_lend, "lend_tool")


def rejoined(desk: Desk, run: Any, who: Any = CLERK) -> Any:
    return desk.platform.rejoin(run.run_id, principal=who, workload=WORKLOAD)


def test_a_run_waits_hours_and_then_finishes(desk: Desk) -> None:
    """The envelope is long dead by then, so the person signs in again."""

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        run.act("refund_deposit", REFUND, key="refund-1")
        return StepOutcome.finish()

    runner = WorkflowRunner(workflow(serve, "refund_deposit"))
    run = desk.run()
    state = runner.start(run)
    assert state.status is RunStatus.WAITING and state.pending_approval_id
    desk.wait(hours=2)
    desk.vote(state.pending_approval_id)
    assert runner.resume(rejoined(desk, run)).status is RunStatus.COMPLETED
    assert desk.library.did("refund_deposit") == 1


def test_a_step_may_do_something_before_the_thing_it_waits_for(desk: Desk) -> None:
    """The step starts from the top when it continues. Its first action has the same key,
    so asking for it again is a repeat and not a change of plan."""

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        run.act("read_member", READ)
        run.act("lend_tool", LEND, key="lend-1")
        run.act("refund_deposit", REFUND, key="refund-1")
        return StepOutcome.finish()

    runner = WorkflowRunner(workflow(serve, "read_member", "lend_tool", "refund_deposit"))
    run = desk.run()
    state = runner.start(run)
    assert state.status is RunStatus.WAITING and state.pending_approval_id
    desk.vote(state.pending_approval_id)
    state = runner.resume(rejoined(desk, run))
    assert (state.status, state.error) == (RunStatus.COMPLETED, None)
    assert (desk.library.did("lend_tool"), desk.library.did("refund_deposit")) == (1, 1)


def test_a_step_that_changes_its_mind_is_stopped(desk: Desk) -> None:
    amounts = iter(["40.00", "41.00"])

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        run.act("refund_deposit", {**REFUND, "amount": next(amounts)}, key="refund-1")
        return StepOutcome.finish()

    runner = WorkflowRunner(workflow(serve, "refund_deposit"))
    run = desk.run()
    state = runner.start(run)
    assert state.pending_approval_id
    desk.vote(state.pending_approval_id)
    state = runner.resume(run)
    assert (state.status, state.error) == (RunStatus.FAILED, "contract_violation")
    assert not desk.library.landed


def test_a_run_waits_out_an_outage(desk: Desk) -> None:
    desk.library.facts_down = True
    run, runner = desk.run(), WorkflowRunner(LENDING)
    assert runner.start(run).status is RunStatus.WAITING
    desk.library.facts_down = False
    assert runner.resume(run).status is RunStatus.COMPLETED


def test_a_step_cannot_call_what_it_did_not_declare(desk: Desk) -> None:
    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        run.act("lend_tool", LEND, key="lend-1")
        return StepOutcome.finish()

    state = WorkflowRunner(workflow(serve, "read_member")).start(desk.run())
    assert state.status is RunStatus.FAILED and not desk.library.landed


def test_only_the_same_person_rejoins(desk: Desk) -> None:
    run = desk.run()
    WorkflowRunner(LENDING).start(run)
    with pytest.raises(ContractViolation):
        rejoined(desk, run, OTHER_CLERK)


def test_rejoining_does_not_widen_the_run(desk: Desk) -> None:
    """A run started with a ceiling of 20 still has it after a restart."""

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        run.act("refund_deposit", {**REFUND, "amount": "15"}, key="refund-1")
        return StepOutcome.finish()

    tight = Constraints(
        max_amount=Decimal("20"),
        currencies=frozenset({"EUR"}),
        resources=frozenset({"M-1001"}),
        max_risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
    )
    runner = WorkflowRunner(workflow(serve, "refund_deposit"))
    run = desk.run(constraints=tight)
    assert runner.start(run).status is RunStatus.WAITING
    again = rejoined(desk, run)
    assert again.delegation.body.constraints == tight
    asked = {**REFUND, "amount": "40"}
    assert desk.refused(lambda: again.act("refund_deposit", asked, key="other")) == (
        "amount_above_bound"
    )
    assert runner.resume(rejoined(desk, run)).status is RunStatus.WAITING


def test_rejoining_does_not_revive_an_emergency(desk: Desk) -> None:
    from datetime import timedelta

    flood = BreakGlass("cellar is flooding", "clerk-ines", desk.now + timedelta(days=1))
    run = desk.run(emergency=flood)
    WorkflowRunner(LENDING).start(run)
    assert rejoined(desk, run).delegation.body.break_glass is None


def test_an_action_that_did_not_run_can_be_asked_for_again(desk: Desk) -> None:
    """``NotExecuted`` frees the key, so the run must not keep waiting for the old action."""
    desk.library.before = lambda: (_ for _ in ()).throw(nothing_ran())
    _, pause = desk.approved()
    run = desk.run(run_id="run_two")
    with pytest.raises(NotExecuted):
        desk.resume(pause)

    run, pause = desk.approved(run=run, key="k-2")
    with pytest.raises(NotExecuted):
        run.act("refund_deposit", REFUND, key="k-2")
    desk.library.before = lambda: None
    with pytest.raises(ApprovalRequired) as again:
        run.act("refund_deposit", REFUND, key="k-2")
    assert again.value.action_id != pause.action_id


def test_a_subagent_holds_less_and_shares_the_budget(desk: Desk) -> None:
    run = desk.run()
    child = run.spawn(capabilities=frozenset({"lend_tool"}), purpose="lending_phone")
    with pytest.raises(AttenuationViolation):
        child.act("refund_deposit", REFUND, key="k")
    with pytest.raises(AttenuationViolation):
        child.spawn(capabilities=frozenset({"lend_tool", "sell_tool"}))
    with pytest.raises(AttenuationViolation):
        child.spawn(capabilities=frozenset({"lend_tool"}), purpose="lending")
    # The allow rule names "lending". A narrower purpose does not inherit it.
    assert desk.refused(lambda: child.act("lend_tool", LEND, key="k")) == "no_matching_rule"
    # An attempt counts, also a refused one, or guessing would be free.
    assert run.budget.subagents == 3 and run.budget is child.budget
    with pytest.raises(PolicyDenied):
        run.act("sell_tool", SELL, key="k")


def test_evidence_and_receipts_use_the_platforms_clock(desk: Desk) -> None:
    """Without a store of its own the platform makes one. Both must agree on the time."""
    from causeway.sdk import Platform

    built = Platform.build(desk.platform.spec, clock=lambda: desk.now)
    built.begin(principal=CLERK, workload=WORKLOAD, purpose="lending", subject="M-1001")
    assert {event.recorded_at for event in built.store.events()} == {desk.now}


def _refund(run: Any, state: Mapping[str, Any]) -> StepOutcome:
    receipt = run.act("refund_deposit", REFUND, key="refund-1")
    return StepOutcome.finish(refunded=receipt.action_id)


def test_a_step_may_ask_again_once_it_is_certain_that_nothing_landed(desk: Desk) -> None:
    """The second try is a new action. It is checked again, and people are asked again."""
    runner, run = WorkflowRunner(workflow(_refund, "refund_deposit")), desk.run()
    first = runner.start(run)
    desk.vote(first.pending_approval_id or "")
    desk.library.before = raising(TimeoutError())
    blocked = runner.resume(rejoined(desk, run))
    assert blocked.status is RunStatus.BLOCKED
    with pytest.raises(NotExecuted):
        desk.guard.reconcile(blocked.pending_action_id)

    desk.library.before = lambda: None
    second = runner.resume(rejoined(desk, run))
    assert second.status is RunStatus.WAITING and not desk.library.landed
    assert second.pending_action_id != first.pending_action_id
    assert second.pending_approval_id not in (None, first.pending_approval_id)
    assert runner.resume(rejoined(desk, run)).status is RunStatus.WAITING
    desk.vote(second.pending_approval_id or "")
    assert runner.resume(rejoined(desk, run)).status is RunStatus.COMPLETED
    assert desk.library.did("refund_deposit") == 1


def test_asking_again_meets_todays_facts(desk: Desk) -> None:
    runner, run = WorkflowRunner(workflow(_refund, "refund_deposit")), desk.run()
    first = runner.start(run)
    desk.vote(first.pending_approval_id or "")
    desk.library.before = raising(TimeoutError())
    blocked = runner.resume(run)
    with pytest.raises(NotExecuted):
        desk.guard.reconcile(blocked.pending_action_id)
    desk.library.facts["address_confirmed"] = False
    state = runner.resume(run)
    assert (state.status, state.error) == (RunStatus.FAILED, "not_permitted")
    assert not desk.library.landed


def test_a_step_does_not_ask_again_while_it_is_in_doubt(desk: Desk) -> None:
    runner, run = WorkflowRunner(LENDING), desk.run()
    desk.library.after = raising(TimeoutError())
    assert runner.start(run).status is RunStatus.BLOCKED
    for _ in range(3):
        assert runner.resume(run).status is RunStatus.BLOCKED
    assert desk.library.did("lend_tool") == 1 and len(desk.store.actions()) == 1


def test_a_handler_that_says_no_is_not_asked_twice(desk: Desk) -> None:
    """That answer was never in doubt, so the step hears it and decides."""
    calls: list[int] = []

    def refuse() -> None:
        calls.append(1)
        raise nothing_ran()

    desk.library.before = refuse
    state = WorkflowRunner(LENDING).start(desk.run())
    assert (state.status, state.error, len(calls)) == (RunStatus.FAILED, "not_executed", 1)


def test_a_run_gets_past_a_proposal_its_store_lost(desk: Desk) -> None:
    runner, run = WorkflowRunner(LENDING), desk.run()

    def store_goes_away() -> None:
        desk.judge.when_asked = lambda: None
        desk.store.fail_before, desk.store.stay_down = desk.store.writes + 1, True

    desk.judge.when_asked = store_goes_away
    with pytest.raises(StoreUnavailable):
        # The runner cannot save either. The last checkpoint says "running".
        runner.start(run)
    desk.store.heal()
    desk.store.stay_down = False
    assert runner.resume(rejoined(desk, run)).status is RunStatus.BLOCKED
    desk.wait(minutes=6)
    assert runner.resume(rejoined(desk, run)).status is RunStatus.COMPLETED
    assert desk.library.did("lend_tool") == 1


# -- the end of a run ----------------------------------------------------------------


def _tell(run: Any, state: Mapping[str, Any]) -> StepOutcome:
    seen = run.act("read_member", READ).output
    run.act(
        "change_address",
        {"member_id": "M-1001", "address": f"c/o {seen['name']}, 4 Mill Lane"},
        key="move-1",
    )
    return StepOutcome.finish(name=seen["name"])


def finished(desk: Desk) -> tuple[Any, Any, WorkflowRunner]:
    runner = WorkflowRunner(workflow(_tell, "read_member", "change_address"))
    run = desk.run()
    state = runner.start(run)
    assert state.status is RunStatus.WAITING and run.run_id in desk.guard._vaults
    desk.vote(state.pending_approval_id or "")
    state = runner.resume(run)
    assert state.status is RunStatus.COMPLETED
    return run, state, runner


def test_a_finished_run_leaves_no_values_in_memory(desk: Desk) -> None:
    _, state, _ = finished(desk)
    assert desk.guard._vaults == {}
    assert state.data["name"].startswith("[") and "Ostrander" not in str(state.data)


def test_evidence_does_not_need_the_vault(desk: Desk) -> None:
    """Whoever looks later reads real values from restricted evidence, not tokens."""
    run, _, _ = finished(desk)
    (moved,) = [r for r in desk.store.actions() if r.intent.capability == "change_address"]
    assert "Wilhelmina Ostrander" in moved.intent.arguments["address"]
    (proposed,) = [
        e
        for e in desk.events(events.ACTION_PROPOSED)
        if e.action_id == moved.intent.action_id
    ]
    detail = desk.store.protected(proposed.protected_ref or "", reader="auditor", reason="test")
    assert "Wilhelmina Ostrander" in detail["arguments"]["address"]
    package = forensic_package(
        desk.store, run.run_id, reader="auditor", reason="test", include_protected=True
    )
    assert package["chain_intact"] is True and "Wilhelmina Ostrander" in str(package)
    settled = desk.guard.resume(moved.intent.action_id, run_id=run.run_id)
    assert settled.result_class is ResultClass.DUPLICATE
    assert desk.guard._vaults == {}


def test_a_failed_run_can_still_be_explained(desk: Desk) -> None:
    desk.library.facts["member_in_good_standing"] = False
    run = desk.run()
    state = WorkflowRunner(LENDING).start(run)
    assert state.status is RunStatus.FAILED and desk.guard._vaults == {}
    (record,) = desk.store.actions()
    assert desk.why(record.intent.action_id) == "fact_missing:member_in_good_standing"


def test_an_ended_run_starts_nothing_new(desk: Desk) -> None:
    """With an empty vault the guard would no longer know a member's name when it saw one,
    so the name could leave under no label. It refuses instead, also after a restart."""
    run, state, _ = finished(desk)
    count = len(desk.library.landed)
    remark = {**LEND, "remark": f"for {state.data['name']}"}
    for handle in (run, rejoined(desk, run)):
        assert desk.refused(lambda h=handle: h.act("lend_tool", remark, key="k-9")) == (  # type: ignore[misc]
            "run_ended"
        )
        assert desk.refused(lambda h=handle: h.act("read_member", READ)) == (  # type: ignore[misc]
            "run_ended"
        )
        with pytest.raises(ContractViolation):
            handle.recall("anything")
    assert len(desk.library.landed) == count and desk.guard._vaults == {}


def test_a_run_that_meets_another_runs_doubt_is_not_stuck_on_it(desk: Desk) -> None:
    """Both runs belong to one person and use one key, as after a restart from scratch."""
    desk.library.after = raising(TimeoutError())
    WorkflowRunner(LENDING).start(desk.run())
    desk.library.after = lambda: None
    runner, second = WorkflowRunner(LENDING), desk.run()
    state = runner.start(second)
    assert state.status is RunStatus.BLOCKED
    assert runner.resume(second).status is RunStatus.BLOCKED
    desk.guard.reconcile(state.pending_action_id)
    assert runner.resume(second).status is RunStatus.COMPLETED
    assert desk.library.did("lend_tool") == 1


def in_another_process(desk: Desk) -> Desk:
    """A second platform over the same store and systems, with its own memory."""
    return Desk(desk.store, desk.library, now=desk.now)


ENDS: Mapping[str, Callable[[AgentRun], RunState]] = {
    "by hand": lambda run: run.end(reason="done"),
    "by a workflow": lambda run: WorkflowRunner(
        workflow(lambda r, state: StepOutcome.finish())
    ).start(run),
}


@pytest.mark.parametrize("how", ENDS)
def test_an_end_holds_everywhere(desk: Desk, how: str) -> None:
    """In this process, in one that still holds the run, and after a restart."""
    run, other = desk.run(), in_another_process(desk)
    twin = AgentRun(other.platform, run.delegation, run.budget)
    twin.act("read_member", READ)
    assert run.run_id in other.guard._vaults
    state = ENDS[how](run)
    assert state.status is RunStatus.COMPLETED
    landed = len(desk.library.landed)
    for where, handle in (
        (desk, run),
        (other, twin),
        (other, rejoined(other, run)),
        (in_another_process(desk), None),
    ):
        handle = handle or rejoined(where, run)
        for capability, asked in (("lend_tool", LEND), ("read_member", READ)):
            call = lambda h=handle, c=capability, a=asked: h.act(c, a, key="k")  # noqa: E731
            assert where.refused(call) == "run_ended"
        with pytest.raises(ContractViolation):
            handle.recall("anything")
        assert run.run_id not in where.guard._vaults
    assert len(desk.library.landed) == landed


def test_ending_twice_changes_nothing(desk: Desk) -> None:
    run = desk.run()
    run.act("lend_tool", LEND, key="k")
    first = run.end(reason="done")
    count = len(desk.store.events())
    assert run.end(reason="again") == first
    assert WorkflowRunner(LENDING).cancel(run, reason="late") == first
    assert len(desk.store.events()) == count
    (event,) = desk.events(events.RUN_FINISHED)
    detail = desk.store.protected(event.protected_ref or "", reader="auditor", reason="test")
    assert (event.run_id, detail["detail"]) == (run.run_id, "done")


@pytest.mark.parametrize("turn", [1, 2, 3])
def test_an_end_that_broke_off_is_finished_by_the_next(desk: Desk, turn: int) -> None:
    """The end, the sweep and the event are three writes, and the store may fail at each."""
    run, pause = desk.approved()
    desk.store.fail_before = desk.store.writes + turn
    with pytest.raises(StoreUnavailable):
        run.end()
    desk.store.heal()
    if turn > 1:
        assert desk.refused(lambda: run.act("lend_tool", LEND, key="k-2")) == "run_ended"
    run.end()
    assert desk.status(pause.action_id) is ActionStatus.STALE
    assert len(desk.events(events.RUN_FINISHED)) == 1


@pytest.mark.parametrize("votes", [0, 1])
def test_what_waited_is_closed_with_the_run(desk: Desk, votes: int) -> None:
    """Also when the approval is complete. Nobody may still decide it, or spend it."""
    run, pause = desk.waiting()
    if votes:
        desk.vote(pause.approval_id)
    _, other = desk.waiting(key="k-2", run=desk.run())
    run.end()
    assert desk.status(pause.action_id) is ActionStatus.STALE
    assert desk.why(pause.action_id) == "run_ended"
    assert [i.approval_id for i in desk.platform.approvals.pending()] == [other.approval_id]
    with pytest.raises(ContractViolation, match="closed"):
        desk.vote(pause.approval_id, SECOND_LEAD)
    with pytest.raises(PolicyDenied):
        desk.resume(pause)
    assert not desk.library.landed
    # Another run of the same person is not touched, and the key is free again.
    desk.vote(other.approval_id)
    assert desk.resume(other).verified is True
    assert desk.waiting(key="k-1", run=desk.run())[1].action_id != pause.action_id


@pytest.mark.parametrize("what", ["lend_tool", "refund_deposit"])
def test_an_end_reaches_an_action_that_is_being_checked(desk: Desk, what: str) -> None:
    """The run ends elsewhere while the judge thinks. Nothing may start, or wait."""
    run = desk.run()
    twin = AgentRun(in_another_process(desk).platform, run.delegation, run.budget)

    def ends() -> None:
        twin.end()

    desk.judge.when_asked = ends
    with pytest.raises(PolicyDenied) as caught:
        run.act(what, LEND if what == "lend_tool" else REFUND, key="k")
    assert_says_little(caught.value)
    assert desk.status(str(caught.value.action_id)) is ActionStatus.DENIED
    assert desk.platform.approvals.pending() == () and not desk.library.landed


def test_an_end_while_the_question_is_put_closes_it(desk: Desk) -> None:
    """The run ends after the last check, with the item already in the queue. Only the
    sweep can catch this one, while the action is still a proposal."""
    run, save = desk.run(), desk.store.save_approval
    seen: list[ActionStatus] = []

    def ends_after(item: Any) -> None:
        save(item)
        run.end()
        seen.append(desk.status(item.action_id))

    desk.store.save_approval = ends_after
    with pytest.raises(PolicyDenied):
        run.act("refund_deposit", REFUND, key="k")
    assert seen == [ActionStatus.DENIED]
    assert desk.platform.approvals.pending() == ()


def test_nothing_starts_to_wait_once_the_end_is_on_file(desk: Desk) -> None:
    """The end is stored while the judge thinks, and the sweep has not come by yet."""
    run = desk.run()
    state = RunState(run.run_id, "", "", RunStatus.COMPLETED, "", run.identity())
    desk.judge.when_asked = lambda: desk.store.save_run(run.run_id, state.as_json())
    call = lambda: run.act("refund_deposit", REFUND, key="k")  # noqa: E731
    assert desk.refused(call) == "run_ended"
    assert desk.platform.approvals.pending() == ()


def test_an_end_just_before_the_effect_is_seen(desk: Desk) -> None:
    """The end is on file and the sweep has not come by yet. The last look must find it."""
    run, pause = desk.approved()
    fetch = desk.platform.guard._facts.gather

    def ends_first(*asked: Any, **how: Any) -> Any:
        state = RunState(run.run_id, "", "", RunStatus.COMPLETED, "", run.identity())
        desk.store.save_run(run.run_id, state.as_json())
        return fetch(*asked, **how)

    desk.guard._facts.gather = ends_first
    assert desk.refused(lambda: desk.resume(pause)) == "run_ended"
    assert desk.status(pause.action_id) is ActionStatus.STALE


def test_a_run_that_ends_while_its_handler_works_keeps_the_result(desk: Desk) -> None:
    """The effect cannot be undone. Its output is masked, and its values are not kept."""
    masks = Desk(
        desk.store,
        change=fields_only(
            "lend_tool",
            lambda c: replace(c, outputs=(OutputSpec("reference", "personal"),)),
        ),
    )
    run = masks.run()

    def ends() -> None:
        run.end()

    masks.library.after = ends
    receipt = run.act("lend_tool", LEND, key="k")
    assert receipt.verified is True and receipt.output["reference"].startswith("[")
    assert masks.status(receipt.action_id) is ActionStatus.SUCCEEDED
    assert masks.guard._vaults == {}


@pytest.mark.parametrize("ending", ["finishes", "goes on", "waits"])
def test_a_workflow_cannot_undo_an_end_it_did_not_hear_of(desk: Desk, ending: str) -> None:
    """Another process cancels the run while a step works. The step's checkpoint loses."""

    def first(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        AgentRun(in_another_process(desk).platform, run.delegation, run.budget).end(reason="stop")
        if ending == "waits":
            raise ApprovalRequired("x", action_id="a", approval_id="b", run_id=run.run_id)
        return StepOutcome.finish() if ending == "finishes" else StepOutcome.go("last")

    steps = (
        Step("first", first, edges=frozenset({"last"}), terminal=True),
        Step("last", lambda run, state: StepOutcome.finish(), terminal=True),
    )
    runner = WorkflowRunner(Workflow(id="desk", version="1", start="first", steps=steps))
    run = desk.run()
    state = runner.start(run)
    assert (state.status, state.error) == (RunStatus.CANCELLED, "cancelled")
    raw = desk.store.load_run(run.run_id)
    assert raw is not None and raw["status"] == "cancelled"
    assert len(desk.events(events.RUN_FAILED)) == 1 and not desk.events(events.RUN_FINISHED)
    with pytest.raises(ContractViolation):
        runner.resume(run)


def test_what_a_bug_leaves_waiting_is_closed_when_the_workflow_fails(desk: Desk) -> None:
    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        with pytest.raises(ApprovalRequired):
            run.act("refund_deposit", REFUND, key="refund-1")
        raise ValueError

    state = WorkflowRunner(workflow(serve, "refund_deposit")).start(desk.run())
    assert state.status is RunStatus.FAILED
    assert desk.platform.approvals.pending() == ()


def test_every_run_status_either_continues_or_has_ended() -> None:
    assert set(RunStatus) == ENDED | RESUMABLE and not ENDED & RESUMABLE


# -- a step that forgets what it waits for ------------------------------------------


@pytest.mark.parametrize("handed_on", [False, True])
def test_a_step_cannot_leave_its_action_waiting(desk: Desk, handed_on: bool) -> None:
    """The run would complete while people can still approve the action, and its key would
    stay taken."""
    entered: list[int] = []

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        entered.append(1)
        if len(entered) == 1:
            run.act("refund_deposit", REFUND, key="refund-1")
        return StepOutcome.finish(served=True)

    def swallow(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        with suppress(ApprovalRequired):
            run.act("refund_deposit", REFUND, key="refund-1")
        return StepOutcome.finish(served=True)

    runner = WorkflowRunner(workflow(swallow if handed_on else serve, "refund_deposit"))
    run = desk.run()
    state = runner.start(run)
    if not handed_on:
        assert state.status is RunStatus.WAITING
        state = runner.resume(run)
    assert (state.status, state.error) == (RunStatus.FAILED, "left_waiting")
    assert "served" not in state.data
    assert not desk.library.landed and desk.platform.approvals.pending() == ()
    (record,) = desk.store.actions(status=ActionStatus.STALE)
    assert record.reason_code == "run_ended"
    # The key is free: a new run may ask again.
    desk.waiting(key="refund-1")


def test_a_step_cannot_forget_an_effect_that_is_in_doubt(desk: Desk) -> None:
    desk.library.after = raising(TimeoutError("no answer"))
    entered: list[int] = []

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        entered.append(1)
        if len(entered) == 1:
            run.act("lend_tool", LEND, key="lend-1")
        return StepOutcome.finish()

    runner = WorkflowRunner(workflow(serve, "lend_tool"))
    run = desk.run()
    assert runner.start(run).status is RunStatus.BLOCKED
    state = runner.resume(run)
    assert (state.status, state.error) == (RunStatus.FAILED, "left_waiting")
    # Failing the run does not decide what happened. That is still for ``reconcile``.
    assert len(desk.store.actions(status=ActionStatus.UNKNOWN)) == 1


def test_a_step_may_hand_a_doubt_to_someone(desk: Desk) -> None:
    desk.library.after = raising(TimeoutError("no answer"))

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        try:
            run.act("lend_tool", LEND, key="lend-1")
        except OutcomeUnknown as doubt:
            return StepOutcome.finish(to_check=doubt.action_id)
        return StepOutcome.finish()

    state = WorkflowRunner(workflow(serve, "lend_tool")).start(desk.run())
    assert state.status is RunStatus.COMPLETED and state.data["to_check"]


# -- what never reaches the guard -----------------------------------------------------


def rejected(desk: Desk) -> list[tuple[str, tuple[str, ...]]]:
    """The reason and the capabilities of each refusal the guard did not see."""
    found = []
    for event in desk.events(events.DELEGATION_REJECTED):
        detail = desk.store.protected(event.protected_ref or "", reader="auditor", reason="test")
        found.append((detail["reason_code"], tuple(detail["capabilities"])))
    return found


def test_a_step_cannot_reach_further_through_a_subagent(desk: Desk) -> None:
    kept: list[Any] = []
    tried: list[str] = []

    def attempt(run: Any, name: str, arguments: Any) -> None:
        try:
            run.act(name, arguments, key="k-1" if name != "read_member" else None)
        except (PolicyDenied, AttenuationViolation) as refusal:
            tried.append(refusal.reason_code)

    def first(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        child = run.spawn(capabilities=frozenset({"lend_tool", "read_member"}))
        kept.append(child)
        attempt(child, "lend_tool", LEND)
        attempt(child.spawn(capabilities=frozenset({"read_member"})), "lend_tool", LEND)
        child.act("read_member", READ)
        return StepOutcome.go("second")

    def second(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        # Neither what this step may do nor what the first one might is enough alone.
        attempt(kept[0], "read_member", READ)
        attempt(kept[0], "lend_tool", LEND)
        run.act("lend_tool", LEND, key="k-2")
        return StepOutcome.finish()

    steps = (
        Step(
            "first", first, edges=frozenset({"second"}), capabilities=frozenset({"read_member"})
        ),
        Step("second", second, capabilities=frozenset({"lend_tool"}), terminal=True),
    )
    state = WorkflowRunner(Workflow("desk", "1", "first", steps)).start(desk.run())
    assert (state.status, state.error) == (RunStatus.COMPLETED, None)
    assert tried == ["undeclared_in_step"] * 4
    assert desk.library.did("lend_tool") == 1
    reasons = [reason for reason, _ in rejected(desk)]
    assert reasons == ["undeclared_in_step"] * 4


def test_a_refusal_before_the_guard_is_on_record(desk: Desk) -> None:
    run = desk.run(capabilities=frozenset({"read_member"}))
    with pytest.raises(AttenuationViolation):
        run.act("sell_tool", SELL, key="k-1")
    with pytest.raises(AttenuationViolation):
        run.act("no such tool, ask Wilhelmina", {}, key="k-1")
    with pytest.raises(AttenuationViolation):
        run.spawn(capabilities=frozenset({"sell_tool"}))
    desk.wait(minutes=11)
    with pytest.raises(AttenuationViolation):
        run.act("read_member", READ)
    assert rejected(desk) == [
        ("attenuation_violation", ("sell_tool",)),
        ("attenuation_violation", ("no such tool, ask Wilhelmina",)),
        ("attenuation_violation", ("sell_tool",)),
        ("attenuation_violation", ("read_member",)),
    ]
    for event in desk.events(events.DELEGATION_REJECTED):
        assert event.run_id == run.run_id and dict(event.payload) == {
            "public_code": "not_permitted"
        }


def test_a_spent_budget_is_said_once(desk: Desk) -> None:
    run = desk.run(budget=RunBudget(max_tool_calls=1))
    run.act("read_member", READ)
    for _ in range(5):
        with pytest.raises(BudgetExhausted):
            run.act("read_member", READ)
    assert rejected(desk) == [("budget_exhausted", ("read_member",))]


def test_a_refusal_stands_when_it_cannot_be_recorded(desk: Desk) -> None:
    run = desk.run(capabilities=frozenset({"read_member"}))
    desk.store.fail_before, desk.store.stay_down = desk.store.writes + 1, True
    with pytest.raises(AttenuationViolation):
        run.act("sell_tool", SELL, key="k-1")


def test_a_subagent_cannot_leave_its_action_waiting(desk: Desk) -> None:
    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        helper = run.spawn(capabilities=frozenset({"refund_deposit"}))
        with suppress(ApprovalRequired):
            helper.act("refund_deposit", REFUND, key="refund-1")
        return StepOutcome.finish()

    state = WorkflowRunner(workflow(serve, "refund_deposit")).start(desk.run())
    assert (state.status, state.error) == (RunStatus.FAILED, "left_waiting")
    assert desk.platform.approvals.pending() == ()


# -- a budget holds across a restart -------------------------------------------------


def test_what_a_step_used_is_on_file_before_it_does_the_work(desk: Desk) -> None:
    """A process that dies in the middle of the work has still paid for it."""
    seen: list[tuple[str, int]] = []

    def used(name: str) -> None:
        raw = desk.store.load_run(run.run_id)
        assert raw is not None
        seen.append((name, raw["budget"][name]))

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        used("steps")
        run.ask("state", {"q": Noul("Is it so?")})
        run.act("lend_tool", LEND, key="lend-1")
        run.spawn(capabilities=frozenset({"lend_tool"}))
        used("subagents")
        return StepOutcome.finish()

    run = desk.run()
    desk.judge.when_asked = lambda: used("judgment_calls")
    desk.library.before = lambda: used("tool_calls")
    state = WorkflowRunner(workflow(serve, "lend_tool")).start(run)
    assert (state.status, state.error) == (RunStatus.COMPLETED, None)
    # The guardrail judge is the guard's own call, and the run does not pay for that one.
    assert dict(seen) == {"steps": 1, "judgment_calls": 1, "tool_calls": 1, "subagents": 1}


def test_a_restart_neither_refills_nor_raises_a_budget(desk: Desk) -> None:
    turn: list[int] = []

    class Killed(BaseException):
        """The process is gone, so nothing after this runs."""

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        turn.append(1)
        for _ in range(2):
            run.act("read_member", READ)
        if len(turn) < 3:
            raise Killed
        return StepOutcome.finish()

    runner = WorkflowRunner(workflow(serve, "read_member"))
    run = desk.run(budget=RunBudget(max_tool_calls=5, max_steps=50))
    with pytest.raises(Killed):
        runner.start(run)
    generous = RunBudget(max_tool_calls=1000, max_steps=3)
    again = desk.platform.rejoin(
        run.run_id, principal=CLERK, workload=WORKLOAD, budget=generous
    )
    assert again.budget.tool_calls == 2
    assert (again.budget.budget.max_tool_calls, again.budget.budget.max_steps) == (5, 3)
    with pytest.raises(Killed):
        runner.resume(again)
    assert rejoined(desk, run).budget.budget == again.budget.budget
    # A new handle that was not given the stored ceilings gets them on resume.
    fresh = desk.run(run_id=run.run_id, budget=generous)
    state = runner.resume(fresh)
    assert (state.status, state.error) == (RunStatus.FAILED, "budget_exhausted")


def test_every_way_to_the_judge_is_charged_before_the_call(desk: Desk) -> None:
    question: dict[str, Question] = {"q": Noul("Is it so?")}
    suite = FalsificationSuite("s", "One way", (Falsifier("f", "It is fine", "Is it so?"),))
    case = ReviewCase.build(subject={"x": 1}, risk_tier=RiskTier.R3_CUSTOMER_IMPACT)

    class Asks:
        """A supervisor that puts one question."""

        id, charter, veto_from, weight = "asks", "ask", None, 1.0

        def review(self, case: ReviewCase, judge: SystemOne) -> SupervisorVerdict:
            judge.ask("state", question)
            return SupervisorVerdict("asks", "ask", Position.CLEAR, 0.0, 1.0)

    ways: dict[str, Callable[[Any], Any]] = {
        "ask": lambda run: run.ask("state", question),
        "judge": lambda run: run.judge().ask("state", question),
        "falsify": lambda run: run.falsify(suite, "state"),
        "deliberate": lambda run: run.deliberate(case, [Asks()]),
    }
    for name, way in ways.items():
        run = desk.run(budget=RunBudget(max_judgment_calls=1))
        way(run)
        assert (run.budget.judgment_calls, desk.judge.calls) == (1, 1), name
        assert run.budget.spend > 0
        with pytest.raises(BudgetExhausted):
            way(run)
        assert desk.judge.calls == 1, name
        desk.judge.calls = 0

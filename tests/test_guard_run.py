"""``AgentRun`` and the workflow runner on top of the guard: pausing, resuming, rejoining."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import replace
from datetime import timedelta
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
    Case,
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
    AUDITOR,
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
        id="desk", case=Case("desk", "case", "@") if capabilities else None,
        version="1",
        start="serve",
        steps=(Step("serve", step, capabilities=frozenset(capabilities), terminal=True),),
    )


def _lend(run: Any, state: Mapping[str, Any]) -> StepOutcome:
    receipt = run.act("lend_tool", LEND, part="lend-1")
    return StepOutcome.finish(lent=receipt.action_id)


LENDING = workflow(_lend, "lend_tool")


def rejoined(desk: Desk, run: Any, who: Any = CLERK) -> Any:
    return desk.platform.rejoin(run.run_id, principal=who, workload=WORKLOAD)


def test_a_run_waits_hours_and_then_finishes(desk: Desk) -> None:
    """The envelope is long dead by then, so the person signs in again."""

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        run.act("refund_deposit", REFUND, part="refund-1")
        return StepOutcome.finish()

    runner = WorkflowRunner(workflow(serve, "refund_deposit"))
    run = desk.run()
    state = runner.start(run, initial={"case": "A"})
    assert state.status is RunStatus.WAITING and state.pending_approval_id
    desk.wait(hours=2)
    desk.vote(state.pending_approval_id, signed_in=desk.now)
    fresh = replace(CLERK, authenticated_at=desk.now)
    assert runner.resume(rejoined(desk, run, fresh)).status is RunStatus.COMPLETED
    assert desk.library.did("refund_deposit") == 1


def test_a_step_may_do_something_before_the_thing_it_waits_for(desk: Desk) -> None:
    """The step starts from the top when it continues. Its first action has the same key,
    so asking for it again is a repeat and not a change of plan."""

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        run.act("read_member", READ)
        run.act("lend_tool", LEND, part="lend-1")
        run.act("refund_deposit", REFUND, part="refund-1")
        return StepOutcome.finish()

    runner = WorkflowRunner(workflow(serve, "read_member", "lend_tool", "refund_deposit"))
    run = desk.run()
    state = runner.start(run, initial={"case": "A"})
    assert state.status is RunStatus.WAITING and state.pending_approval_id
    desk.vote(state.pending_approval_id)
    state = runner.resume(rejoined(desk, run))
    assert (state.status, state.error) == (RunStatus.COMPLETED, None)
    assert (desk.library.did("lend_tool"), desk.library.did("refund_deposit")) == (1, 1)


def test_a_step_that_changes_its_mind_is_stopped(desk: Desk) -> None:
    amounts = iter(["40.00", "41.00"])

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        run.act("refund_deposit", {**REFUND, "amount": next(amounts)}, part="refund-1")
        return StepOutcome.finish()

    runner = WorkflowRunner(workflow(serve, "refund_deposit"))
    run = desk.run()
    state = runner.start(run, initial={"case": "A"})
    assert state.pending_approval_id
    desk.vote(state.pending_approval_id)
    state = runner.resume(run)
    assert (state.status, state.error) == (RunStatus.FAILED, "contract_violation")
    assert not desk.library.landed


def test_a_run_waits_out_an_outage(desk: Desk) -> None:
    desk.library.facts_down = True
    run, runner = desk.run(), WorkflowRunner(LENDING)
    assert runner.start(run, initial={"case": "A"}).status is RunStatus.WAITING
    desk.library.facts_down = False
    assert runner.resume(run).status is RunStatus.COMPLETED


def test_a_step_cannot_call_what_it_did_not_declare(desk: Desk) -> None:
    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        run.act("lend_tool", LEND, part="lend-1")
        return StepOutcome.finish()

    state = WorkflowRunner(workflow(serve, "read_member")).start(desk.run(), initial={"case": "A"})
    assert state.status is RunStatus.FAILED and not desk.library.landed


def test_only_the_same_person_rejoins(desk: Desk) -> None:
    run = desk.run()
    WorkflowRunner(LENDING).start(run, initial={"case": "A"})
    with pytest.raises(ContractViolation):
        rejoined(desk, run, OTHER_CLERK)


def test_rejoining_does_not_widen_the_run(desk: Desk) -> None:
    """A run started with a ceiling of 20 still has it after a restart."""

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        run.act("refund_deposit", {**REFUND, "amount": "15"}, part="refund-1")
        return StepOutcome.finish()

    tight = Constraints(
        max_amount=Decimal("20"),
        currencies=frozenset({"EUR"}),
        resources=frozenset({"M-1001"}),
        max_risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
    )
    runner = WorkflowRunner(workflow(serve, "refund_deposit"))
    run = desk.run(constraints=tight)
    assert runner.start(run, initial={"case": "A"}).status is RunStatus.WAITING
    again = rejoined(desk, run)
    assert again.delegation.body.constraints == tight
    asked = {**REFUND, "amount": "40"}
    assert desk.refused(lambda: again.act("refund_deposit", asked, part="other")) == (
        "amount_above_bound"
    )
    assert runner.resume(rejoined(desk, run)).status is RunStatus.WAITING


def test_rejoining_does_not_revive_an_emergency(desk: Desk) -> None:
    from datetime import timedelta

    flood = BreakGlass("cellar is flooding", "clerk-ines", desk.now + timedelta(days=1))
    run = desk.run(emergency=flood)
    WorkflowRunner(LENDING).start(run, initial={"case": "A"})
    assert rejoined(desk, run).delegation.body.break_glass is None


def test_an_action_that_did_not_run_can_be_asked_for_again(desk: Desk) -> None:
    """``NotExecuted`` frees the key, so the run must not keep waiting for the old action."""
    desk.library.before = lambda: (_ for _ in ()).throw(nothing_ran())
    _, pause = desk.approved()
    run = desk.run()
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
    built.begin(
        principal=CLERK, workload=WORKLOAD, purpose="lending", subject="M-1001",
        capabilities=built.registry.ids(),
    )
    assert {event.recorded_at for event in built.store.events()} == {desk.now}


def _refund(run: Any, state: Mapping[str, Any]) -> StepOutcome:
    receipt = run.act("refund_deposit", REFUND, part="refund-1")
    return StepOutcome.finish(refunded=receipt.action_id)


def test_a_step_may_ask_again_once_it_is_certain_that_nothing_landed(desk: Desk) -> None:
    """The second try is a new action. It is checked again, and people are asked again."""
    runner, run = WorkflowRunner(workflow(_refund, "refund_deposit")), desk.run()
    first = runner.start(run, initial={"case": "A"})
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
    first = runner.start(run, initial={"case": "A"})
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
    assert runner.start(run, initial={"case": "A"}).status is RunStatus.BLOCKED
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
    state = WorkflowRunner(LENDING).start(desk.run(), initial={"case": "A"})
    assert (state.status, state.error, len(calls)) == (RunStatus.FAILED, "not_executed", 1)


def test_a_run_gets_past_a_proposal_its_store_lost(desk: Desk) -> None:
    runner, run = WorkflowRunner(LENDING), desk.run()

    def store_goes_away() -> None:
        desk.judge.when_asked = lambda: None
        desk.store.fail_before, desk.store.stay_down = desk.store.writes + 1, True

    desk.judge.when_asked = store_goes_away
    with pytest.raises(StoreUnavailable):
        # The runner cannot save either. The last checkpoint says "running".
        runner.start(run, initial={"case": "A"})
    desk.store.heal()
    desk.store.stay_down = False
    runner.cancel(run, reason="store failed")
    assert runner.start(desk.run(), initial={"case": "A"}).status is RunStatus.COMPLETED
    assert run.model_use.open_calls == 0
    assert len(desk.events(events.RUN_FINISHED)) == 1
    assert desk.library.did("lend_tool") == 1


# -- the end of a run ----------------------------------------------------------------


def _tell(run: Any, state: Mapping[str, Any]) -> StepOutcome:
    seen = run.act("read_member", READ).output
    run.act(
        "change_address",
        {"member_id": "M-1001", "address": f"c/o {seen['name']}, 4 Mill Lane"},
        part="move-1",
    )
    return StepOutcome.finish(name=seen["name"])


def finished(desk: Desk) -> tuple[Any, Any, WorkflowRunner]:
    runner = WorkflowRunner(workflow(_tell, "read_member", "change_address"))
    run = desk.run()
    state = runner.start(run, initial={"case": "A"})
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
    detail = desk.store.protected(proposed.protected_ref or "", reader=AUDITOR, reason="test")
    assert "Wilhelmina Ostrander" in detail["arguments"]["address"]
    package = forensic_package(
        desk.store, run.run_id, reader=AUDITOR, reason="test", include_protected=True
    )
    assert package["chain_intact"] is True and "Wilhelmina Ostrander" in str(package)
    settled = desk.guard.resume(moved.intent.action_id, run_id=run.run_id, caller=run.delegation)
    assert settled.result_class is ResultClass.DUPLICATE
    assert desk.guard._vaults == {}


def test_a_failed_run_can_still_be_explained(desk: Desk) -> None:
    desk.library.facts["member_in_good_standing"] = False
    run = desk.run()
    state = WorkflowRunner(LENDING).start(run, initial={"case": "A"})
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
        assert desk.refused(lambda h=handle: h.act("lend_tool", remark, part="k-9")) == (  # type: ignore[misc]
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
    WorkflowRunner(LENDING).start(desk.run(), initial={"case": "A"})
    desk.library.after = lambda: None
    runner, second = WorkflowRunner(LENDING), desk.run()
    state = runner.start(second, initial={"case": "A"})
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
    ).start(run, initial={"case": "A"}),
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
            with pytest.raises(PolicyDenied) as denied:
                handle.act(capability, asked, key="k")
            reason = denied.value.reason_code
            if denied.value.action_id:
                reason = where.why(denied.value.action_id)
            assert reason == "run_ended"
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
    detail = desk.store.protected(event.protected_ref or "", reader=AUDITOR, reason="test")
    assert (event.run_id, detail["detail"]) == (run.run_id, "done")


@pytest.mark.parametrize("turn", [0, 1, 2, 3])
def test_an_end_that_broke_off_is_finished_by_the_next(desk: Desk, turn: int, monkeypatch) -> None:
    run, pause = desk.approved()
    _, other = desk.waiting(run=desk.run(run_id=run.run_id), key="k-2")
    saved = desk.store._save_action
    count = 0

    def stop(db, record):
        nonlocal count
        result = saved(db, record)
        count += 1
        if count == turn:
            raise StoreUnavailable("interrupted")
        return result

    monkeypatch.setattr(desk.store, "_save_action", stop)
    if turn == 0:
        desk.store.fail_before = desk.store.writes + 1
    if turn == 3:
        desk.store.fail_after = desk.store.writes + 1
    with pytest.raises(StoreUnavailable):
        run.end()
    desk.store.heal()
    if turn == 3:
        assert desk.queue() == ()
        assert desk.refused(lambda: run.act("lend_tool", LEND, key="k-2")) == "run_ended"
    else:
        assert not desk.events(events.RUN_FAILED)
        assert desk.status(pause.action_id) is desk.status(other.action_id) is ActionStatus.WAITING
    monkeypatch.setattr(desk.store, "_save_action", saved)
    run.end()
    assert desk.status(pause.action_id) is ActionStatus.STALE
    assert desk.status(other.action_id) is ActionStatus.STALE
    assert len(desk.events(events.RUN_FAILED)) == 1
    assert not desk.events(events.RUN_FINISHED)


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
    assert [i.approval_id for i in desk.queue()] == [other.approval_id]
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
    assert desk.queue() == () and not desk.library.landed


def test_an_end_while_the_question_is_put_closes_it(desk: Desk) -> None:
    """The run ends after the last check, just before or just after the question is in the
    queue. Either way nobody is left with it."""
    for first, left in ((True, ActionStatus.DENIED), (False, ActionStatus.STALE)):
        run, move = desk.run(), desk.store.move_action

        def ends(
            action_id: str, *, run: Any = run, move: Any = move, first: bool = first, **how: Any
        ) -> Any:
            asks = how["events"][0].event_type == events.APPROVAL_REQUESTED
            if asks and first:
                run.end()
            moved = move(action_id, **how)
            if asks:
                run.end()
            return moved

        desk.store.move_action = ends
        with pytest.raises(PolicyDenied if first else ApprovalRequired) as caught:
            run.act("refund_deposit", REFUND, key="k")
        desk.store.move_action = move
        assert desk.status(str(caught.value.action_id)) is left
        assert desk.queue() == ()


def test_nothing_starts_to_wait_once_the_end_is_on_file(desk: Desk) -> None:
    """The end is stored while the judge thinks, and the sweep has not come by yet."""
    run = desk.run()
    state = RunState(run.run_id, "", "", RunStatus.CANCELLED, "", run.identity())
    desk.judge.when_asked = lambda: desk.store.swap_run(
            run.run_id, {k: v for k, v in state.as_json().items() if k != "status"},
            was=None, event=run._end_event(state, "test", "run.cancel"),
        )
    call = lambda: run.act("refund_deposit", REFUND, key="k")  # noqa: E731
    assert desk.refused(call) == "run_ended"
    assert desk.queue() == ()


def test_an_end_just_before_the_effect_is_seen(desk: Desk) -> None:
    """The end is on file and the sweep has not come by yet. The last look must find it."""
    run, pause = desk.approved()
    fetch = desk.platform.guard._facts.gather

    def ends_first(*asked: Any, **how: Any) -> Any:
        state = RunState(run.run_id, "", "", RunStatus.CANCELLED, "", run.identity())
        desk.store.swap_run(
            run.run_id, {k: v for k, v in state.as_json().items() if k != "status"},
            was=None, event=run._end_event(state, "test", "run.cancel"),
        )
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
    state = runner.start(run, initial={"case": "A"})
    assert (state.status, state.error) == (RunStatus.CANCELLED, "cancelled")
    raw = desk.store.load_run(run.run_id)
    assert raw is not None and raw["status"] == "cancelled"
    assert len(desk.events(events.RUN_FAILED)) == 1 and not desk.events(events.RUN_FINISHED)
    with pytest.raises(ContractViolation):
        runner.resume(run)


def test_what_a_bug_leaves_waiting_is_closed_when_the_workflow_fails(desk: Desk) -> None:
    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        with pytest.raises(ApprovalRequired):
            run.act("refund_deposit", REFUND, part="refund-1")
        raise ValueError

    runner = WorkflowRunner(workflow(serve, "refund_deposit"))
    state = runner.start(desk.run(), initial={"case": "A"})
    assert state.status is RunStatus.FAILED
    assert desk.queue() == ()


def test_every_run_status_either_continues_or_has_ended() -> None:
    from causeway.life.run import next_work

    for status in RunStatus:
        expected = "held" if status == "running" else (
            "resume" if status in ("waiting", "blocked") else "closed"
        )
        assert next_work({"workflow_id": "w", "status": status.value}) == expected


# -- a step that forgets what it waits for ------------------------------------------


@pytest.mark.parametrize("handed_on", [False, True])
def test_a_step_cannot_leave_its_action_waiting(desk: Desk, handed_on: bool) -> None:
    """The run would complete while people can still approve the action, and its key would
    stay taken."""
    entered: list[int] = []

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        entered.append(1)
        if len(entered) == 1:
            run.act("refund_deposit", REFUND, part="refund-1")
        return StepOutcome.finish(served=True)

    def swallow(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        with suppress(ApprovalRequired):
            run.act("refund_deposit", REFUND, part="refund-1")
        return StepOutcome.finish(served=True)

    runner = WorkflowRunner(workflow(swallow if handed_on else serve, "refund_deposit"))
    run = desk.run()
    state = runner.start(run, initial={"case": "A"})
    if not handed_on:
        assert state.status is RunStatus.WAITING
        state = runner.resume(run)
    assert (state.status, state.error) == (RunStatus.BLOCKED, "work_open")
    assert "served" not in state.data
    assert not desk.library.landed and desk.queue()
    runner.cancel(run, reason="withdrawn")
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
            run.act("lend_tool", LEND, part="lend-1")
        return StepOutcome.finish()

    runner = WorkflowRunner(workflow(serve, "lend_tool"))
    run = desk.run()
    assert runner.start(run, initial={"case": "A"}).status is RunStatus.BLOCKED
    state = runner.resume(run)
    assert (state.status, state.error) == (RunStatus.BLOCKED, "work_open")
    # Blocking the run does not decide what happened. That is still for ``reconcile``.
    assert len(desk.store.actions(status=ActionStatus.UNKNOWN)) == 1


def test_catching_an_uncertain_outcome_still_blocks_completion(desk: Desk) -> None:
    desk.library.after = raising(TimeoutError("no answer"))

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        try:
            run.act("lend_tool", LEND, part="lend-1")
        except OutcomeUnknown as doubt:
            return StepOutcome.finish(to_check=doubt.action_id)
        return StepOutcome.finish()

    state = WorkflowRunner(workflow(serve, "lend_tool")).start(desk.run(), initial={"case": "A"})
    assert state.status is RunStatus.BLOCKED and state.pending_action_id
    assert "to_check" not in state.data
    assert not desk.events(events.RUN_FINISHED)


# -- what never reaches the guard -----------------------------------------------------


def rejected(desk: Desk) -> list[tuple[str, tuple[str, ...]]]:
    """The reason and the capabilities of each refusal the guard did not see."""
    found = []
    for event in desk.events(events.DELEGATION_REJECTED):
        detail = desk.store.protected(event.protected_ref or "", reader=AUDITOR, reason="test")
        found.append((detail["reason_code"], tuple(detail["capabilities"])))
    return found


def test_a_step_cannot_reach_further_through_a_subagent(desk: Desk) -> None:
    kept: list[Any] = []
    tried: list[str] = []

    def attempt(run: Any, name: str, arguments: Any) -> None:
        try:
            run.act(name, arguments, part="k-1" if name != "read_member" else None)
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
        run.act("lend_tool", LEND, part="k-2")
        return StepOutcome.finish()

    steps = (
        Step(
            "first", first, edges=frozenset({"second"}), capabilities=frozenset({"read_member"})
        ),
        Step("second", second, capabilities=frozenset({"lend_tool"}), terminal=True),
    )
    runner = WorkflowRunner(Workflow("desk", "1", "first", steps, case=Case("desk", "case", "@")))
    state = runner.start(desk.run(), initial={"case": "A"})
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
    with pytest.raises(PolicyDenied, match=r"This run's time is over\. Begin again\."):
        run.act("read_member", READ)
    assert rejected(desk) == [
        ("attenuation_violation", ("sell_tool",)),
        ("attenuation_violation", ("no such tool, ask Wilhelmina",)),
        ("attenuation_violation", ("sell_tool",)),
        ("run_time_over", ("read_member",)),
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
    # The tool charge succeeds. Writing the refusal fails.
    desk.store.fail_before, desk.store.stay_down = desk.store.writes + 2, True
    with pytest.raises(AttenuationViolation):
        run.act("sell_tool", SELL, key="k-1")


def test_a_subagent_cannot_leave_its_action_waiting(desk: Desk) -> None:
    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        helper = run.spawn(capabilities=frozenset({"refund_deposit"}))
        with suppress(ApprovalRequired):
            helper.act("refund_deposit", REFUND, part="refund-1")
        return StepOutcome.finish()

    runner = WorkflowRunner(workflow(serve, "refund_deposit"))
    state = runner.start(desk.run(), initial={"case": "A"})
    assert (state.status, state.error) == (RunStatus.BLOCKED, "work_open")
    assert desk.queue()


# -- a budget holds across a restart -------------------------------------------------


def test_what_a_step_used_is_on_file_before_it_does_the_work(desk: Desk) -> None:
    """A process that dies in the middle of the work has still paid for it."""
    seen: list[tuple[str, int]] = []
    model_calls: list[int] = []

    def used(name: str) -> None:
        raw = desk.store.load_run(run.run_id)
        assert raw is not None
        seen.append((name, raw["budget"][name]))

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        used("steps")
        run.ask("state", {"q": Noul("Is it so?")}, risk_tier=RiskTier.R1_INTERNAL_READ)
        run.act("lend_tool", LEND, part="lend-1")
        run.spawn(capabilities=frozenset({"lend_tool"}))
        used("subagents")
        return StepOutcome.finish()

    run = desk.run()
    desk.judge.when_asked = lambda: model_calls.append(run.model_use.calls)
    desk.library.before = lambda: used("tool_calls")
    state = WorkflowRunner(workflow(serve, "lend_tool")).start(run, initial={"case": "A"})
    assert (state.status, state.error) == (RunStatus.COMPLETED, None)
    assert dict(seen) == {"steps": 1, "tool_calls": 1, "subagents": 1}
    assert model_calls == [1, 2]  # the run's own question, and the one of the guard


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
        runner.start(run, initial={"case": "A"})
    generous = RunBudget(max_tool_calls=1000, max_steps=3)
    again = desk.platform.rejoin(
        run.run_id, principal=CLERK, workload=WORKLOAD, budget=generous
    )
    assert again.budget.tool_calls == 2
    assert again.budget.budget == run.budget.budget
    with pytest.raises(PolicyDenied, match="another worker holds"):
        runner.resume(again)
    assert rejoined(desk, run).budget.budget == run.budget.budget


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
        "ask": lambda run: run.ask("state", question, risk_tier=RiskTier.R1_INTERNAL_READ),
        "judge": lambda run: run.judge(
            risk_tier=RiskTier.R1_INTERNAL_READ).ask("state", question),
        "falsify": lambda run: run.falsify(suite, "state", risk_tier=RiskTier.R1_INTERNAL_READ),
        "deliberate": lambda run: run.deliberate(case, [Asks()]),
    }
    for name, way in ways.items():
        run = desk.run(budget=RunBudget(max_model_calls=1))
        way(run)
        assert (run.model_use.calls, desk.judge.calls) == (1, 1), name
        assert run.model_use.tokens > 0
        with pytest.raises(BudgetExhausted):
            way(run)
        assert desk.judge.calls == 1, name
        desk.judge.calls = 0


@pytest.mark.parametrize("count", ["subagents", "retrieved_chunks", "active"])
def test_every_ceiling_survives_reopening(desk: Desk, count: str) -> None:
    first = desk.run()
    budget = RunBudget(max_steps=1, max_subagents=1, max_retrieved_chunks=1,
                       max_active_time=timedelta(seconds=5))
    tight = in_another_process(desk).run(run_id=first.run_id, budget=budget)

    def spend(handle: AgentRun) -> None:
        if count == "subagents":
            handle.spawn(capabilities=frozenset({"read_member"}))
        elif count == "retrieved_chunks":
            handle.budget.charge_retrieval(1)
        else:
            handle.act("read_member", READ)

    if count == "active":
        tight.budget.resume()
        since = tight.budget.working_since
        assert since is not None
        tight.budget.pause(now=since + timedelta(seconds=6))
    else:
        spend(tight)
    for handle in (first, desk.run(run_id=first.run_id)):
        with pytest.raises(BudgetExhausted, match="stop this run"):
            spend(handle)


def test_reopening_keeps_the_tightest_tool_budget(desk: Desk) -> None:
    run = desk.run()
    run.act("read_member", READ)
    desk.run(run_id=run.run_id, budget=RunBudget(max_tool_calls=2))
    again = desk.run(run_id=run.run_id)
    again.act("read_member", READ)
    for handle in (run, again, desk.run(run_id=run.run_id)):
        with pytest.raises(BudgetExhausted, match="2 tool calls"):
            handle.act("read_member", READ)
    assert len(desk.library.grants) == 2


def test_a_workflow_shares_the_tool_budget(desk: Desk) -> None:
    run = desk.run(budget=RunBudget(max_tool_calls=1))
    desk.run(run_id=run.run_id).act("read_member", READ)
    state = WorkflowRunner(workflow(_lend, "lend_tool")).start(run, initial={"case": "A"})
    assert state.status is RunStatus.FAILED and state.error == "budget_exhausted"
    assert not desk.library.landed


def test_two_handles_cannot_spend_the_last_call(desk: Desk) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    first = desk.run(budget=RunBudget(max_tool_calls=1))
    second = desk.run(run_id=first.run_id)
    ready = Barrier(2)

    def ask(run: AgentRun) -> bool:
        ready.wait(timeout=5)
        try:
            run.act("read_member", READ)
        except BudgetExhausted:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(ask, (first, second))) == [False, True]
    assert len(desk.library.grants) == 1


def test_a_fresh_ledger_cannot_refill_a_run(desk: Desk) -> None:
    from causeway.runtime.budgets import BudgetLedger

    run = desk.run(budget=RunBudget(max_tool_calls=1))
    run.act("read_member", READ)
    twin = AgentRun(desk.platform, run.delegation, BudgetLedger(RunBudget()))
    with pytest.raises(BudgetExhausted, match="1 tool call"):
        twin.act("read_member", READ)
    assert len(desk.library.grants) == 1


def test_verification_in_a_resumed_step(store: Any) -> None:
    change = fields_only("lend_tool", lambda cap: replace(cap, reconciler=None))
    desk = Desk(store, change=change)
    desk.library.confirms = None
    runner, run = WorkflowRunner(LENDING), desk.run()
    state = runner.start(run, initial={"case": "A"})
    assert state.status is RunStatus.BLOCKED
    with pytest.raises(OutcomeUnknown, match="not checked yet"):
        desk.guard.reconcile(state.pending_action_id)
    record = store.action(state.pending_action_id)
    assert record.receipt.verified is None and not record.landed_unverified
    desk.library.confirms = True
    receipt = desk.guard.reconcile(state.pending_action_id)
    assert receipt.verified and receipt.output["reference"] == "REF-1"
    assert runner.resume(rejoined(desk, run)).status is RunStatus.COMPLETED
    assert desk.library.did("lend_tool") == 1


def test_pending_step_also_holds_its_helper(desk: Desk) -> None:
    def step(run: AgentRun, data: Any) -> StepOutcome:
        with suppress(ApprovalRequired):
            run.act("refund_deposit", REFUND, part="refund")
        helper = run.spawn(capabilities=frozenset({"lend_tool"}))
        with pytest.raises(ApprovalRequired, match="one part waits: return from the step"):
            helper.act("lend_tool", LEND, part="another")
        return StepOutcome.finish()

    runner = WorkflowRunner(workflow(step, "refund_deposit", "lend_tool"))
    state = runner.start(desk.run(), initial={"case": "A"})
    assert state.error == "work_open" and not desk.library.landed


def test_a_helper_cannot_start_inside_an_effect(desk: Desk) -> None:
    def step(run: AgentRun, data: Any) -> StepOutcome:
        helper = run.spawn(capabilities=frozenset({"lend_tool"}))

        def overlap() -> None:
            desk.library.before = lambda: None
            with pytest.raises(ContractViolation, match="finish the current action"):
                helper.act("lend_tool", LEND, part="second")

        desk.library.before = overlap
        run.act("lend_tool", LEND, part="first")
        return StepOutcome.finish()

    state = WorkflowRunner(workflow(step, "lend_tool")).start(desk.run(), initial={"case": "A"})
    assert state.status is RunStatus.COMPLETED
    assert desk.library.did("lend_tool") == 1


@pytest.mark.parametrize("person", [True, False])
def test_a_settled_call_frees_the_run(desk: Desk, person: bool) -> None:
    run = desk.run()
    desk.library.after = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown) as lost:
        run.act("lend_tool", LEND, key="loan")
    desk.library.after = lambda: None
    action = lost.value.action_id
    if person:
        desk.platform.approvals.settle(
            action_id=action, person=SECOND_LEAD, happened=True, now=desk.now,
            reason="Checked the signed loan register",
        )
    else:
        desk.guard.reconcile(action)
    run.act("take_back", {**READ, "tool_id": "T-042"}, key="back")
    assert run.pending is None and desk.library.did("lend_tool") == 1


@pytest.mark.parametrize("person", [True, False], ids=["lost answer", "failed check"])
def test_a_step_gets_the_recorded_verdict(desk: Desk, person: bool) -> None:
    def lend(run: AgentRun, data: Any) -> StepOutcome:
        answer = run.act("lend_tool", LEND, part="loan")
        return StepOutcome.finish(action=answer.action_id, verified=answer.verified)

    runner, run = WorkflowRunner(workflow(lend, "lend_tool")), desk.run()
    desk.library.after = raising(TimeoutError())
    blocked = runner.start(run, initial={"case": "A"})
    assert blocked.status is RunStatus.BLOCKED
    action = blocked.pending_action_id or ""
    if not person:
        # The lookup finds it and the check says no. Somebody has to look at that first.
        desk.library.confirms = False
        with pytest.raises(OutcomeUnknown, match="landed"):
            desk.guard.reconcile(action)
        assert runner.resume(rejoined(desk, run)).status is RunStatus.BLOCKED
    desk.platform.approvals.settle(
        action_id=action, person=SECOND_LEAD, happened=True, now=desk.now,
        reason="Checked the signed loan register",
    )
    record = desk.store.action(action)
    assert record.landed_unverified
    after = runner.resume(rejoined(desk, run))
    assert after.status is RunStatus.COMPLETED
    assert after.data == {"case": "A", "action": action, "verified": record.receipt.verified}
    assert desk.library.did("lend_tool") == 1


def test_an_expired_token_can_be_read_again(desk: Desk) -> None:
    def move(run: AgentRun, data: Any) -> StepOutcome:
        args = {**READ, "address": f"c/o {data['name']}, 4 Mill Lane"}
        run.act("change_address", args, part="move")
        return StepOutcome.finish()

    run = desk.run()
    name = run.act("read_member", READ).output["name"]
    restarted = in_another_process(desk)
    fresh = restarted.run(run_id=run.run_id)
    runner = WorkflowRunner(workflow(move, "change_address"))
    blocked = runner.start(fresh, initial={"case": "A", "name": name})
    assert (blocked.status, blocked.error) == (RunStatus.BLOCKED, "token_expired")
    assert fresh.act("read_member", READ).output["name"] == name
    waiting = runner.resume(fresh)
    assert waiting.status is RunStatus.WAITING
    restarted.vote(waiting.pending_approval_id or "")
    assert runner.resume(fresh).status is RunStatus.COMPLETED
    assert restarted.library.did("change_address") == 1


def test_an_operator_can_end_an_abandoned_run(desk: Desk) -> None:
    runner, run = WorkflowRunner(workflow(_refund, "refund_deposit")), desk.run()
    waiting = runner.start(run, initial={"case": "P"})
    end = desk.platform.end_run
    reason = "The member withdrew this request"
    for who, why in ((CLERK, "requester"), (AUDITOR, "authority"),
                     (replace(SECOND_LEAD, tenant="elsewhere"), "same tenant")):
        with pytest.raises(ContractViolation, match=why):
            end(run.run_id, person=who, reason=reason)
    with pytest.raises(ContractViolation, match="four words"):
        end(run.run_id, person=SECOND_LEAD, reason="done")
    assert desk.status(waiting.pending_action_id) is ActionStatus.WAITING
    end(run.run_id, person=SECOND_LEAD, reason=reason)
    assert desk.status(waiting.pending_action_id) is ActionStatus.STALE
    assert desk.why(waiting.pending_action_id) == "run_ended"
    assert desk.store.load_run(run.run_id)["status"] == "cancelled"
    event, = desk.events(events.RUN_FAILED)
    assert event.actor == SECOND_LEAD.id
    detail = desk.store.protected(event.protected_ref, reader=AUDITOR, reason="check")
    assert detail["reason"] == reason
    assert not desk.queue()
    desk.store.verify()


def test_an_operator_can_close_without_losing_the_doubt(desk: Desk) -> None:
    run = desk.run()
    reason = "The member withdrew this request"

    def close() -> None:
        desk.platform.end_run(run.run_id, person=SECOND_LEAD, reason=reason)

    def during() -> None:
        close()
        raise TimeoutError

    desk.library.after = during
    with pytest.raises(OutcomeUnknown) as lost:
        run.act("lend_tool", LEND, key="loan")
    close()
    desk.library.confirms = False
    with pytest.raises(OutcomeUnknown, match="landed"):
        desk.guard.reconcile(lost.value.action_id)
    close()
    desk.platform.approvals.settle(
        action_id=lost.value.action_id, person=SECOND_LEAD, happened=True, now=desk.now,
        reason="Checked the signed loan register",
    )
    desk.platform.end_run(run.run_id, person=SECOND_LEAD, reason=reason)
    assert desk.store.load_run(run.run_id)["status"] == "cancelled"


def test_operator_end_races_a_start(desk: Desk) -> None:
    run, pause = desk.approved()
    swap = desk.store.swap_run

    def start(*args: Any, **kwargs: Any) -> bool:
        desk.store.swap_run = swap
        desk.library.after = raising(TimeoutError())
        with pytest.raises(OutcomeUnknown):
            desk.resume(pause)
        return swap(*args, **kwargs)

    desk.store.swap_run = start
    desk.platform.end_run(run.run_id, person=SECOND_LEAD,
                          reason="The member withdrew this request")
    assert desk.status(pause.action_id) is ActionStatus.UNKNOWN
    assert desk.events(events.RUN_FAILED)


def test_operator_end_without_a_checkpoint(desk: Desk) -> None:
    from guard_kit import person

    run = desk.run()
    run.remember("case", "Check tomorrow")
    reason = "The member withdrew this request"
    with pytest.raises(ContractViolation, match="authority"):
        desk.platform.end_run(run.run_id, person=SECOND_LEAD, reason=reason)
    operator = person("operator", "platform-approver")
    desk.platform.end_run(run.run_id, person=operator, reason=reason)
    assert desk.store.load_run(run.run_id)["status"] == "cancelled"
    assert desk.store.load_run(run.run_id)["run_id"] == run.run_id
    assert run.end().run_id == run.run_id
    assert not desk.platform.memory._entries
    with pytest.raises(ContractViolation, match="ended"):
        rejoined(desk, run)


def test_an_old_token_in_a_task_note_also_blocks(desk: Desk) -> None:
    run = desk.run()
    name = run.act("read_member", READ).output["name"]
    fresh = in_another_process(desk).run(run_id=run.run_id)

    def note(run: AgentRun, data: Any) -> StepOutcome:
        run.remember("member", data["name"])
        return StepOutcome.finish()

    runner = WorkflowRunner(workflow(note))
    state = runner.start(fresh, initial={"case": "A", "name": name})
    assert (state.status, state.error) == (RunStatus.BLOCKED, "token_expired")
    fresh.act("read_member", READ)
    assert runner.resume(fresh).status is RunStatus.COMPLETED


def test_an_ended_run_and_its_helpers_take_no_more_work(desk: Desk) -> None:
    run = desk.run()
    child = run.spawn(capabilities=frozenset({"read_member"}))
    judge = child.judge(risk_tier=RiskTier.R1_INTERNAL_READ)
    run.record("app.started")
    run.end()
    head = desk.store.head()
    used = desk.store.load_run(f"{run.run_id}/tools")
    for handle in (run, child):
        with pytest.raises(PolicyDenied, match=r"ended.*begin"):
            handle.record("app.after", protected={"note": "private"})
        with pytest.raises(PolicyDenied, match=r"ended.*begin"):
            handle.spawn(capabilities=frozenset({"read_member"}))
        handle.keep_budget()
        assert handle.budget.keep is None
        assert handle.report().run_id == run.run_id
    with pytest.raises(PolicyDenied, match=r"ended.*begin"):
        judge.ask("state", {"q": Noul("Is it so?")})
    assert desk.store.head() == head
    assert desk.store.load_run(f"{run.run_id}/tools") == used


@pytest.mark.parametrize("spawn", [True, False])
def test_the_end_can_win_as_the_event_is_written(
    desk: Desk, spawn: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = desk.run()
    append = desk.store.append

    def end_first(event: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(desk.store, "append", append)
        run.end()
        return append(event, **kwargs)

    monkeypatch.setattr(desk.store, "append", end_first)
    with pytest.raises(PolicyDenied, match=r"ended.*begin"):
        if spawn:
            run.spawn(capabilities=frozenset({"read_member"}))
        else:
            run.record("app.after")
    assert not desk.events("app.after") and not desk.events(events.DELEGATION_ATTENUATED)


def test_a_helper_cannot_work_after_an_operator_ends_the_run(desk: Desk) -> None:
    from causeway.errors import CausewayError

    run = desk.run()
    child = run.spawn(capabilities=frozenset({"read_member"}))
    child.remember("loan", "Due Friday")
    child.act("read_member", READ)
    desk.platform.end_run(run.run_id, person=SECOND_LEAD, reason="The member left the library")
    suite = FalsificationSuite("s", "A check", (Falsifier("f", "It is fine", "Is it so?"),))
    case = ReviewCase.build(subject={"x": 1}, risk_tier=RiskTier.R3_CUSTOMER_IMPACT)
    count = desk.judge.calls
    used = desk.store.load_run(f"{run.run_id}/tools")
    for call in (
        lambda: child.say("notice"), lambda: child.quote("source"),
        lambda: child.complete("writer", None, []),
        lambda: child.judge(risk_tier=RiskTier.R1_INTERNAL_READ),
        lambda: child.ask("state", {"q": Noul("Is it so?")}, risk_tier=RiskTier.R1_INTERNAL_READ),
        lambda: child.falsify(suite, "state", risk_tier=RiskTier.R1_INTERNAL_READ),
        lambda: child.deliberate(case, []),
        lambda: child.retrieve("loan"), lambda: child.remember("loan", "Due now"),
        lambda: child.recall("loan"),
    ):
        with pytest.raises(CausewayError, match="ended"):
            call()
    assert child.report().lines == run.report().lines
    assert desk.judge.calls == count
    assert desk.store.load_run(f"{run.run_id}/tools") == used


def test_a_helper_cannot_collect_a_pending_answer_after_the_end(desk: Desk) -> None:
    run = desk.run()
    child = run.spawn(capabilities=frozenset({"refund_deposit"}))
    _, pause = desk.approved(run=child)
    desk.resume(pause)
    run.end()
    result = child.act("refund_deposit", REFUND, key="k-1")
    assert result.action_id == pause.action_id and result.result_class is ResultClass.DUPLICATE
    assert not result.output and result.external_ref is None
    assert desk.library.did("refund_deposit") == 1


@pytest.mark.parametrize("waiting", [False, True])
def test_unsaved_run(desk: Desk, waiting: bool) -> None:
    run = desk.run()
    run.act("read_member", READ)
    if waiting:
        desk.waiting(run=run)
    other = Desk(desk.store)
    with pytest.raises(ContractViolation, match="only the person"):
        rejoined(other, run, OTHER_CLERK)
    with pytest.raises(ContractViolation) as error:
        rejoined(other, run)
    assert str(error.value) == (
        f"This run saved no state. {int(waiting)} of its actions wait or are open: "
        "look at them before you start again. Call run.keep_budget() right after begin "
        "to be able to rejoin."
    )
    assert desk.store.load_run(run.run_id) is None
    saved = desk.run()
    saved.keep_budget()
    assert rejoined(other, saved).run_id == saved.run_id


@pytest.mark.parametrize("value", [float("nan"), "\ud800"])
def test_unencodable(desk: Desk, value: Any) -> None:
    run = desk.run()
    from causeway.canonical import CanonicalEncodingError

    with pytest.raises((CanonicalEncodingError, PolicyDenied)) as caught:
        run.act("read_member", {"member_id": value})
    assert isinstance(caught.value, PolicyDenied)
    assert caught.value.reason_code == "invalid_request"
    assert rejected(desk) == [("invalid_request", ("read_member",))]
    assert not run.report().all_done

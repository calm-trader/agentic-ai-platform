"""``AgentRun`` and the workflow runner on top of the guard: pausing, resuming, rejoining."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest

from causeway.contracts.action import ResultClass
from causeway.contracts.delegation import BreakGlass, Constraints
from causeway.contracts.risk import RiskTier
from causeway.errors import (
    ApprovalRequired,
    AttenuationViolation,
    ContractViolation,
    NotExecuted,
    PolicyDenied,
    StoreUnavailable,
)
from causeway.evidence import events
from causeway.evidence.replay import forensic_package
from causeway.registry.capability import OutputSpec
from causeway.runtime.workflow import RunStatus, Step, StepOutcome, Workflow, WorkflowRunner
from guard_kit import (
    CLERK,
    LEND,
    OTHER_CLERK,
    READ,
    REFUND,
    SELL,
    WORKLOAD,
    Desk,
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
            "contract_violation"
        )
        assert desk.refused(lambda h=handle: h.act("read_member", READ)) == (  # type: ignore[misc]
            "contract_violation"
        )
        with pytest.raises(ContractViolation):
            handle.recall("anything")
    assert len(desk.library.landed) == count and desk.guard._vaults == {}


def test_an_action_that_outlives_its_cancelled_run_keeps_its_result(desk: Desk) -> None:
    """The effect lands after the end. Masking its output must neither fail nor remember."""
    masks = Desk(
        desk.store,
        change=fields_only(
            "refund_deposit",
            lambda c: replace(c, outputs=(OutputSpec("reference", "personal"),)),
        ),
    )
    runner, run = WorkflowRunner(workflow(_refund, "refund_deposit")), masks.run()
    state = runner.start(run)
    masks.vote(state.pending_approval_id or "")
    runner.cancel(run, reason="the member left")
    receipt = masks.guard.resume(state.pending_action_id, run_id=run.run_id)
    assert receipt.verified is True and receipt.output["reference"].startswith("[")
    assert masks.guard._vaults == {}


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

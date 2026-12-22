"""``AgentRun`` and the workflow runner on top of the guard: pausing, resuming, rejoining."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

import pytest

from causeway.contracts.delegation import BreakGlass, Constraints
from causeway.contracts.risk import RiskTier
from causeway.errors import (
    ApprovalRequired,
    AttenuationViolation,
    ContractViolation,
    NotExecuted,
    PolicyDenied,
)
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
    nothing_ran,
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
    desk.library.before = lambda: (_ for _ in ()).throw(nothing_ran())  # type: ignore[assignment]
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

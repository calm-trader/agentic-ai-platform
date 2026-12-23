"""The workflow runtime.

A journey that matters runs as a graph somebody drew, not as a plan the model makes
up on the way. That costs flexibility: a run can only follow declared edges, so a
truly new situation ends it. In return a run can be checkpointed, paused for a
person, continued after a crash, replayed, and reviewed by someone who does not
write code.

Open-ended reasoning still happens, inside a step. A step may not choose a next step
outside its edges.

Three things keep a resume honest. The state is in the store, not in a Python object.
The version of the graph is pinned. And the action a run is waiting for is resumed by
its id, with a check that the step still asks for the same thing.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from ..contracts.store import ENDED_RUNS, ActionStatus
from ..errors import (
    ApprovalRequired,
    CausewayError,
    ConfigurationError,
    ContractViolation,
    OutcomeUnknown,
    PolicyDenied,
    PublicCode,
    StoreUnavailable,
)
from ..evidence import events

if TYPE_CHECKING:  # pragma: no cover
    from ..sdk.run import AgentRun


class RunStatus(StrEnum):
    """Where a run is."""

    RUNNING = "running"
    WAITING = "waiting"
    """For a person, or for a system of record to come back. Resumable."""
    BLOCKED = "blocked"
    """An effect may or may not have landed. Reconcile the action, then resume."""
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


RESUMABLE = frozenset({RunStatus.RUNNING, RunStatus.WAITING, RunStatus.BLOCKED})
"""``RUNNING`` is here because that is what a killed process leaves behind."""


ENDED = frozenset(RunStatus(status) for status in ENDED_RUNS)
"""Nothing continues from here. See ``AgentRun.end``."""


@dataclass(frozen=True, slots=True)
class StepOutcome:
    """What a step decided: an edge to follow, or the end."""

    next_step: str | None = None
    data: dict[str, Any] = field(default_factory=dict)

    @staticmethod
    def go(next_step: str, **data: Any) -> StepOutcome:
        """Continue to ``next_step``, merging ``data`` into the run's state."""
        return StepOutcome(next_step=next_step, data=data)

    @staticmethod
    def finish(**data: Any) -> StepOutcome:
        """End the run successfully."""
        return StepOutcome(data=data)


StepHandler = Callable[["AgentRun", Mapping[str, Any]], StepOutcome]
"""A step's body. It gets the run and the state so far.

A step can be entered twice, after a pause or a crash. Give every action in it an
idempotency key that is the same both times."""


@dataclass(frozen=True, slots=True)
class Step:
    """One node of the graph."""

    id: str
    handler: StepHandler
    description: str = ""
    edges: frozenset[str] = frozenset()
    capabilities: frozenset[str] = frozenset()
    """What this step may call. Anything else is refused, whatever the run holds."""
    terminal: bool = False


@dataclass(frozen=True, slots=True)
class Workflow:
    """A named, versioned graph of steps."""

    id: str
    version: str
    start: str
    steps: tuple[Step, ...]
    description: str = ""

    def __post_init__(self) -> None:
        by_id = {step.id: step for step in self.steps}
        if len(by_id) != len(self.steps):
            raise ConfigurationError(f"workflow {self.id} has duplicate step ids")
        if self.start not in by_id:
            raise ConfigurationError(f"workflow {self.id} starts at unknown step {self.start!r}")
        for step in self.steps:
            unknown = step.edges - set(by_id)
            if unknown:
                raise ConfigurationError(f"step {step.id!r} has unknown edges {sorted(unknown)}")
            if not step.edges and not step.terminal:
                raise ConfigurationError(f"step {step.id!r} has no edges and is not terminal")
        reached, frontier = {self.start}, [self.start]
        while frontier:
            for edge in by_id[frontier.pop()].edges - reached:
                reached.add(edge)
                frontier.append(edge)
        if reached != set(by_id):
            raise ConfigurationError(f"steps nothing leads to: {sorted(set(by_id) - reached)}")

    def step(self, step_id: str) -> Step:
        """Look up a step."""
        for step in self.steps:
            if step.id == step_id:
                return step
        raise ConfigurationError(f"workflow {self.id} has no step {step_id!r}")

    @property
    def capabilities(self) -> frozenset[str]:
        """Everything any step may call. The ceiling to start a run with."""
        return frozenset().union(*(step.capabilities for step in self.steps))

    def as_mermaid(self) -> str:
        """Draw the graph. A step that can act is a slanted box naming what it calls."""
        lines = ["flowchart TD"]
        for step in self.steps:
            calls = "<br/>".join(sorted(step.capabilities))
            lines.append(
                f'    {step.id}[/"{step.id}<br/>{calls}"/]'
                if calls
                else f'    {step.id}["{step.id}"]'
            )
            lines.extend(f"    {step.id} --> {edge}" for edge in sorted(step.edges))
        return "\n".join(lines)


@dataclass(slots=True)
class RunState:
    """The state of one run. Everything here is written to the store."""

    run_id: str
    workflow_id: str
    workflow_version: str
    status: RunStatus
    current_step: str
    owner: dict[str, Any]
    """Who and what the run is for. A resume must present the same."""
    data: dict[str, Any] = field(default_factory=dict)
    budget: dict[str, Any] = field(default_factory=dict)
    pending: dict[str, Any] | None = None
    """The action being waited for, and a digest of what the step asked."""
    error: str | None = None
    history: list[str] = field(default_factory=list)

    @property
    def pending_action_id(self) -> str | None:
        """The action this run waits for, if any."""
        return self.pending["action_id"] if self.pending else None

    @property
    def pending_approval_id(self) -> str | None:
        """The approval this run waits for, if any."""
        return self.pending.get("approval_id") if self.pending else None

    def as_json(self) -> dict[str, Any]:
        """Plain values for the store."""
        return {
            **{name: getattr(self, name) for name in self.__slots__},
            "status": self.status.value,
        }

    @staticmethod
    def from_json(raw: Mapping[str, Any]) -> RunState:
        """Rebuild a state the store returned."""
        return RunState(**{**raw, "status": RunStatus(raw["status"])})


class WorkflowRunner:
    """Runs a workflow and writes its state around every step."""

    def __init__(self, workflow: Workflow, *, max_transitions: int = 100) -> None:
        self.workflow = workflow
        self._max_transitions = max_transitions

    def start(self, run: AgentRun, *, initial: Mapping[str, Any] | None = None) -> RunState:
        """Begin at the start step."""
        if run.platform.store.load_run(run.run_id) is not None:
            raise ContractViolation(f"run {run.run_id} has already started; resume it")
        state = RunState(
            run_id=run.run_id,
            workflow_id=self.workflow.id,
            workflow_version=self.workflow.version,
            status=RunStatus.RUNNING,
            current_step=self.workflow.start,
            owner=run.identity(),
            data=dict(initial or {}),
        )
        run.record(
            events.RUN_STARTED,
            {"workflow": self.workflow.id, "workflow_version": self.workflow.version},
            by_principal=True,
        )
        return self._drive(run, state)

    def resume(self, run: AgentRun) -> RunState:
        """Continue a run from the store, in this process or a new one."""
        raw = run.platform.store.load_run(run.run_id)
        if raw is None:
            raise ContractViolation(f"run {run.run_id} was never started")
        state = RunState.from_json(raw)
        if state.status not in RESUMABLE:
            raise ContractViolation(f"run {run.run_id} is {state.status.value}")
        if (state.workflow_id, state.workflow_version) != (self.workflow.id, self.workflow.version):
            raise ConfigurationError(
                f"run {run.run_id} started on {state.workflow_id}@{state.workflow_version}"
            )
        if state.owner != run.identity():
            raise ContractViolation("a run is resumed for the same person, purpose and subject")
        run.budget.restore(state.budget)
        run.budget.resume()
        run.pending = state.pending
        state.status, state.error = RunStatus.RUNNING, None
        run.record(events.RUN_RESUMED, {"workflow": self.workflow.id}, by_principal=True)
        return self._drive(run, state)

    def cancel(self, run: AgentRun, *, reason: str) -> RunState:
        """Stop a run on purpose. An action that waits for approval is closed.

        An action that has started is not undone. Its outcome is recorded as usual.
        """
        if run.platform.store.load_run(run.run_id) is None:
            raise ContractViolation(f"run {run.run_id} was never started")
        return run.end(reason=reason)

    def _drive(self, run: AgentRun, state: RunState) -> RunState:
        """Take steps until the graph ends, waits, or something stops it."""
        detail = ""
        run.budget.keep = lambda: self._checkpoint(run, state)
        for _ in range(self._max_transitions):
            step = self.workflow.step(state.current_step)
            state.history.append(step.id)
            try:
                run.budget.charge_step()  # which also saves the state, before the step runs
                run.budget.check_time()
                with run.limited_to(step.capabilities):
                    outcome = step.handler(run, state.data)
            except ApprovalRequired:
                return self._wait(run, state, RunStatus.WAITING, "approval_required")
            except OutcomeUnknown as exc:
                return self._wait(run, state, RunStatus.BLOCKED, exc.reason_code)
            except PolicyDenied as exc:
                if exc.retryable:
                    return self._wait(run, state, RunStatus.WAITING, exc.public_code.value)
                state.status, state.error = RunStatus.FAILED, exc.public_code.value
                detail = exc.reason_code
                break
            except CausewayError as exc:
                state.status, state.error, detail = RunStatus.FAILED, exc.reason_code, str(exc)
                break
            except Exception as exc:
                state.status, state.error = RunStatus.FAILED, "step_error"
                detail = f"{type(exc).__name__}: {exc}"
                break

            if self._left_open(run, state, last=outcome.next_step is None):
                state.status, state.error = RunStatus.FAILED, "left_waiting"
                detail = f"step {step.id!r} returned while its action is still open"
                break
            state.pending = run.pending = None
            state.data.update(outcome.data)
            if outcome.next_step is None:
                if step.terminal:
                    state.status = RunStatus.COMPLETED
                else:
                    state.status, state.error = RunStatus.FAILED, "ended_early"
                    detail = f"step {step.id!r} is not declared terminal"
                break
            if outcome.next_step not in step.edges:
                state.status, state.error = RunStatus.FAILED, "undeclared_edge"
                detail = f"step {step.id!r} tried to go to {outcome.next_step!r}"
                break
            state.current_step = outcome.next_step
        else:
            state.status, state.error = RunStatus.FAILED, "too_many_transitions"
        return run.close(state, detail=detail)

    @staticmethod
    def _left_open(run: AgentRun, state: RunState, *, last: bool) -> bool:
        """Whether a step went on as if the action it waits for did not exist.

        The run would then complete while people can still approve the action, and its key
        stays taken. A step may catch an unknown outcome and hand it to someone. It may not
        forget to ask about one.
        """
        if run.pending is None:
            # A subagent may have asked, and only the store knows of that.
            return last and bool(
                run.platform.guard.actions_of(
                    run.run_id, tenant=run.tenant, status=ActionStatus.WAITING
                )
            )
        never_asked = run.pending is state.pending
        return never_asked or not run.pending.get("unknown")

    def _wait(self, run: AgentRun, state: RunState, status: RunStatus, code: str) -> RunState:
        """Stop the clock, remember what is being waited for, and let go."""
        run.budget.pause()
        state.status, state.error, state.pending = status, code, run.pending
        if not self._save(run, state):
            return self._stored(run)
        run.record(events.RUN_PAUSED, {"status": status.value, "step": state.current_step})
        return state

    @staticmethod
    def _stored(run: AgentRun) -> RunState:
        """What the store says about a run that someone ended while a step ran here."""
        raw = run.platform.store.load_run(run.run_id)
        if raw is None:
            raise ContractViolation(f"run {run.run_id} was never started")
        return RunState.from_json(raw)

    def _checkpoint(self, run: AgentRun, state: RunState) -> None:
        """Store the state and what was used, before the work that was just charged for.

        In a step this is a refusal like any other: a run that ended elsewhere does no more
        work, and one whose store is down waits.
        """
        refusal = PolicyDenied("this run has ended", reason_code="run_ended")
        try:
            if self._save(run, state):
                return
        except StoreUnavailable:
            refusal = PolicyDenied("the store is down", reason_code="store_unavailable")
            refusal.public_code, refusal.retryable = PublicCode.UNAVAILABLE, True
        raise refusal

    @staticmethod
    def _save(run: AgentRun, state: RunState) -> bool:
        """Checkpoint. ``False`` if the run has ended in the meantime, and stays so."""
        state.budget = run.budget.snapshot()
        try:
            run.platform.store.save_run(state.run_id, state.as_json())
        except ContractViolation:
            raw = run.platform.store.load_run(state.run_id)
            if raw is not None and raw["status"] in ENDED_RUNS:
                return False
            raise
        return True


__all__ = [
    "ENDED",
    "RESUMABLE",
    "RunState",
    "RunStatus",
    "Step",
    "StepHandler",
    "StepOutcome",
    "Workflow",
    "WorkflowRunner",
]

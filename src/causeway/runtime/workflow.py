"""The workflow runtime.

A journey that matters runs as a graph somebody drew, not as a plan the model makes
up on the way. That costs flexibility: a run can only follow declared edges, so a
truly new situation ends it. In return a run can be checkpointed, paused for a
person, continued after a crash, replayed, and reviewed by someone who does not
write code.

Open-ended reasoning still happens, inside a step. A step may not choose a next step
outside its edges.

Four things keep a resume honest. The state is in the store, not in a Python object.
The version of the graph is pinned. Of two workers on one run, the one whose record is on
file goes on, and the other stops at its next charge. And the action a run is waiting for
is resumed by its id, with a check that the step still asks for the same thing.
"""

from __future__ import annotations

import copy
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from ..contracts.store import ENDED_RUNS, ActionStatus, EventDraft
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
    """Reconcile an uncertain action or read an expired token's source, then resume."""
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
        for what, name in (("id", self.id), ("version", self.version)):
            events.check_identifier(f"the {what} of a workflow", name)
        for step in self.steps:
            events.check_identifier("a step id", step.id)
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
        """Rebuild a state the store returned. After a disposal only the status is left."""
        blank = {"run_id": "", "workflow_id": "", "workflow_version": "", "current_step": ""}
        return RunState(**{**blank, "owner": {}, **raw, "status": RunStatus(raw["status"])})


class Checkpoints:
    """The record of one run, as one worker keeps it.

    A run can be resumed while another worker still holds it, because nobody can tell a
    slow process from a dead one. So each save replaces exactly the state this worker saw
    last. If something else is on file, another worker has gone on from there. This one is
    then too late for good: it may neither write nor end the run.
    """

    def __init__(self, run: AgentRun, was: Mapping[str, Any] | None) -> None:
        """``was`` is what the store held when this worker took the run up."""
        self._run = run
        self._was = copy.deepcopy(was)  # the state built from it shares its lists
        self._unsure: Mapping[str, Any] | None = None
        self._lock = threading.Lock()  # a step may work in several threads
        self.overtaken = False

    def save(self, state: RunState, *, event: EventDraft | None = None) -> bool:
        """Store the state with what was used so far, and ``event`` with it. ``False`` if
        another worker went on.

        Raises ``ContractViolation`` when the run has ended.
        """
        store = self._run.platform._store
        with self._lock:
            state.budget = self._run.budget.snapshot()
            now = copy.deepcopy(state.as_json())
            if self._unsure is not None and store.load_run(state.run_id) == self._unsure:
                self._was = self._unsure  # it did land, and only the answer was lost
            self._unsure = now
            if self.overtaken or not store.swap_run(
                state.run_id, now, was=self._was, event=event
            ):
                self.overtaken = True
                return False
            self._was, self._unsure = now, None
        return True

    def ended(self) -> bool:
        """Whether the end of the run is on file, whoever wrote it."""
        raw = self._run.platform._store.load_run(self._run.run_id)
        return raw is not None and raw["status"] in ENDED_RUNS

    def stored(self) -> RunState:
        """What the store says about a run that someone ended, or took over."""
        raw = self._run.platform._store.load_run(self._run.run_id)
        if raw is None:
            raise ContractViolation(f"run {self._run.run_id} was never started")
        return RunState.from_json(raw)


class WorkflowRunner:
    """Runs a workflow and writes its state around every step."""

    def __init__(self, workflow: Workflow, *, max_transitions: int = 100) -> None:
        self.workflow = workflow
        self._max_transitions = max_transitions

    def start(self, run: AgentRun, *, initial: Mapping[str, Any] | None = None) -> RunState:
        """Begin at the start step."""
        if run.platform._store.load_run(run.run_id) is not None:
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
        run._record(
            events.RUN_STARTED,
            run.versions(state),
            by_principal=True,
        )
        return self._drive(run, state, None)

    def resume(self, run: AgentRun) -> RunState:
        """Continue a run from the store, in this process or a new one.

        A worker that still holds the run stops at the next thing it is charged for, and
        gets back what is on file, as this one does if the other was faster. That can say
        ``running``: it runs, only not here.
        """
        raw = run.platform._store.load_run(run.run_id)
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
        run.pending = state.pending
        state.status, state.error = RunStatus.RUNNING, None
        run._record(events.RUN_RESUMED, run.versions(state), by_principal=True)
        return self._drive(run, state, raw)

    def cancel(self, run: AgentRun, *, reason: str) -> RunState:
        """Stop a run on purpose. An action that waits for approval is closed.

        An action that has started is not undone. Its outcome is recorded as usual.
        """
        if run.platform._store.load_run(run.run_id) is None:
            raise ContractViolation(f"run {run.run_id} was never started")
        return run.end(reason=reason)

    def _drive(
        self, run: AgentRun, state: RunState, was: Mapping[str, Any] | None
    ) -> RunState:
        """Take steps until the graph ends, waits, or something stops it."""
        run.budget.resume()
        try:
            return self._steps(run, state, Checkpoints(run, was))
        finally:
            run.budget.pause()

    def _steps(self, run: AgentRun, state: RunState, record: Checkpoints) -> RunState:
        detail = ""
        run.budget.keep = lambda: self._checkpoint(record, state)
        for _ in range(self._max_transitions):
            step = self.workflow.step(state.current_step)
            state.history.append(step.id)
            try:
                run.budget.charge_step()  # which also saves the state, before the step runs
                run.budget.check_time()
                with run.limited_to(step.capabilities):
                    outcome = step.handler(run, state.data)
            except ApprovalRequired:
                return self._wait(run, state, record, RunStatus.WAITING, "approval_required")
            except OutcomeUnknown as exc:
                return self._wait(run, state, record, RunStatus.BLOCKED, exc.reason_code)
            except CausewayError as exc:
                if exc.reason_code == "token_expired":
                    return self._wait(run, state, record, RunStatus.BLOCKED, exc.reason_code)
                if isinstance(exc, PolicyDenied):
                    if exc.retryable:
                        return self._wait(
                            run, state, record, RunStatus.WAITING, exc.public_code.value
                        )
                    state.error, detail = exc.public_code.value, exc.reason_code
                else:
                    state.error, detail = exc.reason_code, str(exc)
                state.status = RunStatus.FAILED
                break
            except Exception as exc:
                state.status, state.error = RunStatus.FAILED, "step_error"
                detail = f"{type(exc).__name__}: {exc}"
                break

            if self._left_open(run, state, last=outcome.next_step is None):
                state.status, state.error = RunStatus.FAILED, "left_waiting"
                detail = f"step {step.id!r} returned while its action is still open"
                break
            if outcome.next_step is None and self._helper_in_doubt(run):
                return self._wait(
                    run, state, record, RunStatus.BLOCKED, OutcomeUnknown.reason_code
                )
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
        return run._close(state, detail=detail, record=record)

    @staticmethod
    def _helper_in_doubt(run: AgentRun) -> bool:
        """Whether something a subagent started may or may not have happened.

        A step that catches such an error of its own knows about it and may hand it to
        someone. Of a subagent's it may never have heard, so the run stays blocked until
        the action is settled with ``reconcile``.
        """
        doubt = (ActionStatus.STARTED, ActionStatus.UNKNOWN, ActionStatus.UNVERIFIED)
        # The run's own envelope has depth 0, and what it does itself has depth 1.
        return any(
            record.delegation.body.depth > 1 and not record.accepted_by_person
            for status in doubt
            for record in run.platform.guard.actions_of(
                run.run_id, tenant=run.tenant, status=status
            )
        )

    @staticmethod
    def _left_open(run: AgentRun, state: RunState, *, last: bool) -> bool:
        """Whether a step went on as if the action it waits for did not exist.

        The run would then complete while people can still approve the action, and its key
        stays taken. A step may catch an unknown outcome and hand it to someone. It may not
        forget to ask about one.
        """
        if run.pending is not None:
            never_asked = run.pending is state.pending
            if never_asked or not run.pending.get("unknown"):
                return True
        # A subagent may have asked, and only the store knows of that.
        return last and bool(
            run.platform.guard.actions_of(
                run.run_id, tenant=run.tenant, status=ActionStatus.WAITING
            )
        )

    def _wait(
        self,
        run: AgentRun,
        state: RunState,
        record: Checkpoints,
        status: RunStatus,
        code: str,
    ) -> RunState:
        """Stop the clock, remember what is being waited for, and let go."""
        run.budget.pause()
        state.status, state.error, state.pending = status, code, run.pending
        try:
            saved = record.save(state)
        except ContractViolation:
            if not record.ended():
                raise
            saved = False
        if not saved:
            return record.stored()
        run._record(events.RUN_PAUSED, run.standing(state))
        return state

    @staticmethod
    def _checkpoint(record: Checkpoints, state: RunState) -> None:
        """Store the state and what was used, before the work that was just charged for.

        In a step this is a refusal like any other: a run that ended elsewhere or was taken
        over does no more work here, and one whose store is down waits.
        """
        refusal = PolicyDenied("another worker continues this run", reason_code="run_taken_over")
        try:
            if record.save(state):
                return
        except ContractViolation:
            if not record.ended():
                raise
            refusal = PolicyDenied("this run has ended", reason_code="run_ended")
        except StoreUnavailable:
            refusal = PolicyDenied("the store is down", reason_code="store_unavailable")
            refusal.public_code, refusal.retryable = PublicCode.UNAVAILABLE, True
        raise refusal


__all__ = [
    "ENDED",
    "RESUMABLE",
    "Checkpoints",
    "RunState",
    "RunStatus",
    "Step",
    "StepHandler",
    "StepOutcome",
    "Workflow",
    "WorkflowRunner",
]

"""One runner enters a pause. After a crash close the run and start the case again."""

from __future__ import annotations

import copy
import inspect
import re
import threading
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .. import strict
from ..canonical import digest
from ..contracts.store import EventDraft
from ..errors import (
    ApprovalRequired,
    CausewayError,
    ConfigurationError,
    ContractViolation,
    KeyConflict,
    OutcomeUnknown,
    PolicyDenied,
    PublicCode,
    StoreUnavailable,
    check_removed,
)
from ..evidence import events
from ..ids import new_nonce
from ..life import action as life
from ..life import run as runs
from ..life.run import RunState, RunStatus
from ..registry.code import _Sources
from ..stores import codec
from .budgets import BudgetLedger

if TYPE_CHECKING:  # pragma: no cover
    from ..registry.capability import CapabilityRegistry
    from ..sdk.run import AgentRun


STEP_SCOPE: ContextVar[AgentRun | None] = ContextVar("step_scope", default=None)


def active_step(scope: str | None = None) -> AgentRun | None:
    """An async task may inherit a step that has since returned."""
    step = STEP_SCOPE.get()
    if step and step._step_capabilities is not None and scope in (None, step.run_id):
        return step
    return None


def outside_step() -> None:
    if active_step():
        raise ContractViolation(
            "run: inside a step: use spawn for a helper, or call the named part"
        )


def check_form(form: str, known: str) -> None:
    if form != known:
        raise ConfigurationError(
            f"workflow.case.form: expected {known}: use a new kind for a new form"
        )


def check_step(
    scope: str, capability: str, declared: frozenset[str] | None = None,
    *, state: Mapping[str, Any] | None = None,
) -> None:
    """Hold each entry to its own step and the capabilities on file."""
    current = active_step(scope)
    local = current._step_capabilities if current else None
    runs.check_step(capability, declared, local, state=state)


class _Graph(_Sources):
    def words(self, value: Any) -> Any:
        if inspect.isfunction(value) or inspect.ismethod(value):
            code = value.__code__
            try:
                source = inspect.getsource(value)
            except (OSError, TypeError):
                source = code.co_code.hex()
            # _Sources records the definition and the bound settings.
            return [super().words(value), source]
        return super().words(value)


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

After a pause use the same part for each effect."""


PROPOSAL = life.PROPOSAL_WORDS


@dataclass(frozen=True, slots=True)
class Case:
    """One exact spelling of a case number within a kind of work."""

    kind: str
    field: str
    form: str

    def __post_init__(self) -> None:
        strict.name(self.kind, "workflow.case.kind")
        strict.name(self.field, "workflow.case.field")
        object.__setattr__(self, "form", strict.text(self.form, "workflow.case.form"))
        if (self.form.strip() != self.form
                or not re.search("[#@]", self.form) or not self.form.isprintable()
                or re.search(r"#\+[0-9#]", self.form)):
            raise ConfigurationError('workflow.case.form: invalid: write "REQ-#+" or "D-####"')

    def number(self, data: Mapping[str, Any], run_id: str) -> str:
        try:
            value = strict.text(data.get(self.field), f"initial.{self.field}")
        except ConfigurationError:
            raise ContractViolation(
                f"initial.{self.field}: invalid case: supply plain text matching {self.form}"
            ) from None
        slots = {"#": "[0-9]", "@": "[A-Z]", "#+": "(?:0|[1-9][0-9]*)"}
        pattern = "".join(slots.get(c, re.escape(c)) for c in re.findall(r"#\+|.", self.form))
        if run_id in value or not re.fullmatch(pattern, value):
            raise ContractViolation(
                f"initial.{self.field}: invalid case: supply plain text matching {self.form} "
                "without the run id"
            )
        return value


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
    tools: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        strict.boolean(self.terminal, "step.terminal")
        strict.freeze_names(self, "step", "edges", "capabilities", "tools")
        check_removed(*self.capabilities)


@dataclass(frozen=True, slots=True)
class Workflow:
    """A named, versioned graph of steps."""

    id: str
    version: str
    start: str
    steps: tuple[Step, ...]
    description: str = ""
    case: Case | None = None
    _graph: str = field(init=False, repr=False, default="")

    def __post_init__(self) -> None:
        object.__setattr__(self, "steps", tuple(self.steps))
        for what, name in (("id", self.id), ("version", self.version)):
            events.check_identifier(f"the {what} of a workflow", name)
        if self.case is not None and type(self.case) is not Case:
            raise ConfigurationError('workflow.case: invalid: write Case("order", "id", "D-####")')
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

        object.__setattr__(self, "_graph", digest(_Graph("sandbox").words(self)))

    def check_case(self, registry: CapabilityRegistry) -> None:
        for step in self.steps:
            if any(registry.get(c).risk_tier.has_side_effect for c in step.tools):
                raise ConfigurationError(PROPOSAL)
            if not step.tools <= step.capabilities:
                raise ConfigurationError("step.tools: undeclared: list reads in capabilities")
        if self.case is None and any(registry.get(c).risk_tier.has_side_effect
                                     for c in self.capabilities):
            raise ConfigurationError(
                'workflow: effects need a case: write case=Case("order", "id", "D-####")'
            )

    def fingerprint(self) -> str:
        """Bind the declared edges, permissions and handlers to this checkpoint."""
        return self._graph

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


def ended_after(run: AgentRun, failure: ContractViolation) -> RunState:
    """Return the end that won a save, or keep the original refusal."""
    raw = run.platform._store.load_run(run.run_id)
    if raw is None or runs.next_work(raw) != "closed":
        raise failure
    return RunState.from_json(raw, run_id=run.run_id)


class Checkpoints:
    """Only the last acknowledged snapshot of this worker can be replaced."""

    def __init__(self, run: AgentRun, was: Mapping[str, Any] | None) -> None:
        self._run = run
        self._was = copy.deepcopy(was)
        self._closed = False
        self._lock = threading.Lock()  # threads of one step share the writer

    def save(
        self, state: RunState, *, event: EventDraft | None = None, entering: bool = False,
    ) -> None:
        run = self._run
        store = run.platform._store
        with self._lock:
            if self._closed:
                raise PolicyDenied(runs.HELD)
            closing = runs.next_work(state.as_json()) != "held"
            state.budget = run.budget.snapshot()
            step = None
            if entering:
                run.budget.check_time()
                step = run._renew(proposal=not state.pending), run.platform.guard._release
                state.budget["steps"] += 1
            now = copy.deepcopy(state.as_json())
            now.update(revision=state.revision + 1, save_id=new_nonce())
            if entering:
                now["history"].append(state.current_step)
            try:
                saved = store.swap_run(state.run_id, runs.request(now), was=self._was, event=event,
                                       step=step)
            except StoreUnavailable:
                # Only this write can have left this save id.
                try:
                    stored = store.load_run(state.run_id)
                except StoreUnavailable:
                    stored = store.load_run(state.run_id)
                if codec.dumps(stored) != codec.dumps(now):
                    raise
                saved = True
            if not saved:
                raise PolicyDenied(runs.HELD)
            self._closed = closing
            self._was = now
            state.revision, state.save_id = now["revision"], now["save_id"]
            if entering:
                state.history.append(state.current_step)
                run.budget.steps = state.budget["steps"]

    def wait(self, state: RunState, event: str, code: str) -> RunState:
        run = self._run
        run.budget.pause()
        state.budget = run.budget.snapshot()
        state = runs.change(state, event, error=code, pending=run.pending)
        return self.finish(state, run._draft(event, run.standing(state)))

    def given(self) -> dict[str, Any]:
        """The input of the step that is on file."""
        data: dict[str, Any] = copy.deepcopy(dict(self._was or {})["data"])
        return data

    def finish(self, state: RunState, event: EventDraft) -> RunState:
        """A concurrent cancellation stands. A stale writer never returns a live run."""
        try:
            self.save(state, event=event)
        except ContractViolation as exc:
            return ended_after(self._run, exc)
        return state


class WorkflowRunner:
    """Runs a workflow and writes its state around every step."""

    def __init__(self, workflow: Workflow, *, max_transitions: int = 100) -> None:
        self.workflow = workflow
        self._max_transitions = max_transitions

    def start(self, run: AgentRun, *, initial: Mapping[str, Any] | None = None) -> RunState:
        """Begin at the start step."""
        raw = run.platform._store.load_run(run.run_id)
        self.workflow.check_case(run.platform.registry)
        state = runs.enter(run.run_id, raw, run.identity(), self.workflow.id, self.workflow.version,
                           self.workflow.start, data=dict(initial or {}),
                           graph=self.workflow.fingerprint())
        if case := self.workflow.case:
            value = case.number(state.data, run.run_id)
            body = run.delegation.body
            state.case = run.platform.signer.tag(
                "idempotency", digest([body.audience, body.tenant, case.kind, value])
            )
        return self._drive(run, state, None)

    def resume(self, run: AgentRun) -> RunState:
        """Continue from a pause. A running checkpoint cannot be resumed."""
        raw = run.platform._store.load_run(run.run_id)
        if raw is None:
            raise ContractViolation(f"run {run.run_id} was never started")
        state = runs.enter(run.run_id, raw, run.identity())
        if (state.workflow_id, state.workflow_version) != (self.workflow.id, self.workflow.version):
            raise ConfigurationError(
                f"run {run.run_id} started on {state.workflow_id}@{state.workflow_version}"
            )
        if state.graph != self.workflow.fingerprint():
            raise ConfigurationError("workflow: graph changed: resume with the original steps")
        if state.owner != run.identity():
            raise ContractViolation("a run is resumed for the same person, purpose and subject")
        return self._drive(run, state, raw)

    def cancel(self, run: AgentRun, *, reason: str) -> RunState:
        """Close pending approvals. Already started actions can still finish."""
        if run.platform._store.load_run(run.run_id) is None:
            raise ContractViolation(f"run {run.run_id} was never started")
        return run.end(reason=reason)

    def _drive(
        self, handle: AgentRun, state: RunState, was: Mapping[str, Any] | None,
    ) -> RunState:
        """Stage entry privately. Only the winning swap can charge or attach a writer."""
        outside_step()
        run = copy.copy(handle)
        run.pending = state.pending
        run.budget = BudgetLedger(handle.budget.budget)
        if was:
            run.budget.restore(state.budget)
        store = run.platform._store
        if account := store.load_run(f"{run.run_id}/tools"):
            run.budget._read(account)
        run.platform.verifier.authenticate(run._delegation, audience=run.platform.audience)
        versions = run.versions(state)
        if not was and (case := self.workflow.case):
            versions.update(case_ref=state.case, case_kind=case.kind, case_form=case.form)
            state.earlier = [
                r.intent.action_id for r in store.actions(tenant=run.tenant, case=state.case)
                if r.intent.idempotency_key
                and run.platform.approvals.case_visible(r, run.principal)
            ]
        record = Checkpoints(run, was)
        event = run._draft(runs.RESUME if was else runs.START,
                           versions, by_principal=True)
        state.allowed = sorted(self.workflow.step(state.current_step).capabilities)
        try:
            record.save(state, entering=True, event=event)
        except ContractViolation as exc:
            ended_after(run, exc)
            raise ContractViolation("workflow: run ended: begin a new run") from None
        run.budget._bind(store, run.run_id)
        try:
            run.budget.resume()
            run.budget.keep = lambda: self._checkpoint(record, state)
            return self._steps(run, state, record)
        finally:
            run.budget.keep = None
            run.budget.pause()
            handle.budget._read(run.budget._state())
            handle.pending = run.pending

    def _steps(self, run: AgentRun, state: RunState, record: Checkpoints) -> RunState:
        detail = ""
        for index in range(self._max_transitions):
            step = self.workflow.step(state.current_step)
            entered = not index
            try:
                if index:
                    state.allowed = sorted(step.capabilities)
                    self._checkpoint(record, state, entering=True)
                    entered = True
                run.budget.check_time()
                with run.limited_to(step.capabilities):
                    outcome = step.handler(run, copy.deepcopy(state.data))
                    if (not isinstance(outcome, StepOutcome)
                            or not isinstance(outcome.data, dict)
                            or (outcome.next_step is not None
                                and not isinstance(outcome.next_step, str))):
                        raise TypeError("step: invalid return: return a StepOutcome")
                    # Snapshot the reply before it can spoil the last good checkpoint.
                    data = codec.loads(codec.dumps(outcome.data), dict)
            except ApprovalRequired:
                return record.wait(state, runs.WAIT, "approval_required")
            except CausewayError as exc:
                if (isinstance(exc, OutcomeUnknown) or exc.recovery() == "token_expired"
                        or exc.reason_code == "work_open"):
                    return record.wait(state, runs.BLOCK, exc.reason_code)
                if isinstance(exc, PolicyDenied):
                    if not entered and exc.reason_code in {"kill_switch", "stale_code", "expired"}:
                        raise
                    if exc.retryable:
                        return record.wait(state, runs.WAIT, exc.public_code.value)
                    if exc.recovery() == KeyConflict.reason_code:
                        state.error, detail = exc.reason_code, life.CASE_CONFLICT
                    else:
                        state.error, detail = exc.public_code.value, exc.reason_code
                else:
                    state.error, detail = exc.reason_code, str(exc)
                break
            except Exception as exc:
                state.error = "step_error"
                detail = f"{type(exc).__name__}: {exc}"
                break

            # The end can still be refused. Then this step runs again on what it was given.
            state.data = {**state.data, **data}
            state.pending = run.pending if outcome.next_step is None else None
            run.pending = None
            if outcome.next_step is None:
                if not step.terminal:
                    state.error = "ended_early"
                    detail = f"step {step.id!r} is not declared terminal"
                break
            if outcome.next_step not in step.edges:
                state.error = "undeclared_edge"
                detail = f"step {step.id!r} tried to go to {outcome.next_step!r}"
                break
            state.current_step = outcome.next_step
        else:
            state.error = "too_many_transitions"
        return run._close(state, detail=detail, record=record)

    @staticmethod
    def _checkpoint(record: Checkpoints, state: RunState, *, entering: bool = False) -> None:
        """Save before the work just charged for, also on a later step."""
        try:
            record.save(state, entering=entering)
        except ContractViolation as exc:
            ended_after(record._run, exc)
            raise PolicyDenied("this run has ended", reason_code="run_ended") from None
        except StoreUnavailable:
            refusal = PolicyDenied("the store is down", reason_code="store_unavailable")
            refusal.public_code, refusal.retryable = PublicCode.UNAVAILABLE, True
            raise refusal from None


__all__ = [
    "Checkpoints",
    "RunState",
    "RunStatus",
    "Step",
    "StepHandler",
    "StepOutcome",
    "Workflow",
    "WorkflowRunner",
]

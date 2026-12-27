"""``AgentRun``: what a team writes against.

Everything here goes through a control. There is no ``http()``, no raw model call and
no way to read a credential. A team that can only do governed things does not have to
remember which ones those are.

``act`` takes a capability name and arguments. It does not take an amount, a purpose
or a destination next to them, because in 0.1 it did, and the policy checked those
while the handler used the arguments.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import timedelta
from functools import wraps
from typing import TYPE_CHECKING, Any, Concatenate, ParamSpec, TypeVar

from ..canonical import digest
from ..contracts.action import ExecutionReceipt
from ..contracts.delegation import Constraints, SignedDelegation
from ..contracts.evidence import EventDomain
from ..contracts.identity import Principal
from ..contracts.judgment import JudgmentResult, Question, State, SystemOne
from ..contracts.risk import RiskTier
from ..contracts.store import SETTLED, EventDraft
from ..errors import (
    ApprovalRequired,
    AttenuationViolation,
    BudgetExhausted,
    CausewayError,
    ContractViolation,
    NotExecuted,
    OutcomeUnknown,
    PolicyDenied,
    PublicCode,
    StoreUnavailable,
    ValidationFailed,
)
from ..evidence import events
from ..gateway.model_budget import ModelUse
from ..gateway.model_gateway import ModelClient, ModelReply, RunContext
from ..gateway.transaction_guard import public_code
from ..judgment.counting import CountingJudge
from ..judgment.questions import GUARDRAIL_QUESTIONS_VERSION
from ..knowledge.memory import _NO_NOTE, MemoryEntry, MemoryScope, _memory_arguments, _owner_ref
from ..knowledge.retrieval import RetrievalResult, is_query
from ..policy.pack import RuleEffect
from ..protect.vault import WITHHELD
from ..runtime.budgets import BudgetLedger, _timed
from ..runtime.workflow import ENDED, Checkpoints, RunState, RunStatus
from ..verify.falsify import FalsificationReport, FalsificationSuite
from ..verify.supervisors import BoardDecision, ReviewCase, Supervisor, SupervisorBoard
from .report import RunReport, report_for
from .speech import Said

if TYPE_CHECKING:  # pragma: no cover
    from .platform import Platform


_P = ParamSpec("_P")
_R = TypeVar("_R")


def _active(
    call: Callable[Concatenate[AgentRun, _P], _R],
) -> Callable[Concatenate[AgentRun, _P], _R]:
    """Check before starting the clock. Even a failed call would write usage."""
    timed = _timed(call)

    @wraps(call)
    def checked(run: AgentRun, /, *args: _P.args, **kwargs: _P.kwargs) -> _R:
        run._unless_ended()
        return timed(run, *args, **kwargs)

    return checked


def _as_plain(bounds: Constraints) -> dict[str, Any]:
    """The bounds of a run, as they are stored with it.

    Letter for letter. Written in another way, an accent would let the run reach another
    resource after a restart than before, or not its own.
    """

    def listed(values: frozenset[str] | None) -> list[str] | None:
        return None if values is None else sorted(values)

    amount, tier = bounds.max_amount, bounds.max_risk_tier
    return {
        "max_amount": None if amount is None else str(amount),
        "currencies": listed(bounds.currencies),
        "destinations": listed(bounds.destinations),
        "resources": listed(bounds.resources),
        "data_classes": listed(bounds.data_classes),
        "max_risk_tier": None if tier is None else tier.value,
    }


@dataclass(slots=True)
class AgentRun:
    """One run, for one person, for one purpose."""

    platform: Platform = field(repr=False)
    delegation: SignedDelegation
    budget: BudgetLedger
    parent_run_id: str | None = None
    pending: dict[str, Any] | None = None
    """The action this run waits for. Set by ``act`` and stored by the workflow."""
    _done: list[str] = field(default_factory=list, repr=False)
    """What the current step already asked for and got. A step that continues starts from
    the top, and may ask for these again."""
    _step_capabilities: frozenset[str] | None = field(default=None, repr=False)
    _parent: AgentRun | None = field(default=None, repr=False)
    _effect: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def __post_init__(self) -> None:
        # A new handle made from a delegation must share the same counters too.
        self.budget._bind(self.platform._store, self.run_id)

    @property
    def run_id(self) -> str:
        """This run's id."""
        return self.delegation.body.run_id

    @property
    def principal(self) -> Principal:
        """The person the run acts for."""
        return self.delegation.body.principal

    @property
    def tenant(self) -> str:
        """The tenant the run belongs to."""
        return self.delegation.body.tenant

    @property
    def model_use(self) -> ModelUse:
        """The model calls and tokens this run may use and has used. Its subagents, the
        guard's own judge and every other process with this run count here too."""
        return self.platform.models.budget_of(self.run_id, tenant=self.tenant)

    def identity(self) -> dict[str, Any]:
        """Who and what this run is for. A resumed run must match."""
        body = self.delegation.body
        return {
            "tenant": body.tenant,
            "principal_id": body.principal.id,
            "purpose": body.purpose,
            "subject": body.subject,
            "capabilities": sorted(body.capabilities),
            "constraints": _as_plain(body.constraints),
        }

    # -- acting ---------------------------------------------------------------

    @_active
    def say(
        self, statement: str, *, action: str | None = None, channel: str = "reply",
        key: str | None = None,
    ) -> Said:
        """Deliver a registered statement about one action or with fixed words."""
        name = f"say.{statement}"
        with self._noted(name):
            cap = self.platform.registry.get(name)
        arguments: dict[str, Any] = {"channel": channel}
        if cap.bindings.subject:
            arguments[cap.bindings.subject] = self.delegation.body.subject
        if action is not None:
            arguments["action"] = action
        receipt = self.act(name, arguments, key=key)
        return self._said(receipt, statement, (action,) if action else ())

    def _said(
        self, receipt: ExecutionReceipt, statement: str, sources: tuple[str, ...],
    ) -> Said:
        shown = receipt.output.get("text")
        # A replay after a build change or loss of the vault can confirm delivery
        # without releasing the old words. Never invite a second delivery.
        if isinstance(shown, str):
            with suppress(ContractViolation, ValidationFailed):
                vault = self.platform.guard.vault(self.run_id)
                text = vault.resolve_tree({"text": shown})[0]["text"]
                return Said(str(text), shown, receipt.action_id, statement, sources)
        if receipt.external_ref or "landed" in receipt.notes:
            return Said(WITHHELD, WITHHELD, receipt.action_id, statement, sources)
        raise PolicyDenied(
            "statement: answer unavailable: consult the original receipt",
            reason_code="value_missing",
        )

    @_active
    def quote(
        self, citation: str, *, channel: str = "reply", key: str | None = None
    ) -> Said:
        """Quote a reviewed document as it stands."""
        receipt = self.act("say.quote", {"citation": citation, "channel": channel}, key=key)
        return self._said(receipt, "quote", (citation,))

    def report(self) -> RunReport:
        """Read this run's actions and outcomes from the store."""
        store = self.platform.store
        history = store.events(run_id=self.run_id)
        return report_for(
            self.run_id, store, history, self.tenant,
            self.platform.registry.undo_names,
        )

    def _charge_tool_call(self) -> None:
        self.budget.charge_tool_call()

    @_timed
    def act(
        self,
        capability_id: str,
        arguments: Mapping[str, Any],
        *,
        key: str | None = None,
        note: str = "",
        board: BoardDecision | None = None,
    ) -> ExecutionReceipt:
        """Propose one action, or one governed read.

        ``key`` is the idempotency key. Anything with a side effect needs one, and it
        must be the same if the same step runs again. ``note`` is shown to a reviewer
        marked as the agent's own words. ``board`` can only make the decision stricter.
        """
        with self._noted(capability_id):
            declared = self._declared()
            if declared is not None and capability_id not in declared:
                raise PolicyDenied(
                    "this step does not declare that capability", reason_code="undeclared_in_step"
                )
            self._charge_tool_call()
        if capability_id.startswith("memory."):
            arguments = _memory_arguments(self.platform.signer, self.tenant, arguments)
        asked = self._asked(capability_id, arguments, key)
        step = self
        if declared is not None:
            while step._parent is not None:
                step = step._parent
        registry = self.platform.registry
        effect = registry.has(capability_id) and not registry.get(capability_id)._while_waiting
        # A helper can enter while the first call is still asking for its approval.
        if effect and not step._effect.acquire(blocking=False):
            with self._noted(capability_id):
                raise ContractViolation(
                    "run: two effects at once: finish the current action first"
                )
        try:
            return self._act(step, asked, capability_id, arguments, key, note, board)
        except NotExecuted:
            # Give fixed advice without revealing whether another subject owns a note.
            if capability_id == "memory.forget":
                raise NotExecuted(_NO_NOTE) from None
            raise
        finally:
            if effect:
                step._effect.release()

    def _act(
        self, step: AgentRun, asked: str, capability_id: str, arguments: Mapping[str, Any],
        key: str | None, note: str, board: BoardDecision | None,
    ) -> ExecutionReceipt:
        if step.pending and step.pending["asked"] != asked:
            previous = self.platform._store.action(step._pending_id())
            if previous.status in SETTLED or previous.accepted_by_person:
                step.pending = None
        if step.pending is not None and step.pending["asked"] == asked and not step._is_ours():
            # Another run of this person holds the key. Only that run can continue the
            # action, so ask again under the same key and hear what became of it.
            step.pending = None
        if step.pending is not None and step.pending["asked"] == asked:
            # A helper may still hold the answer after its parent ended the run.
            # A finished action would return it without another start check.
            self._unless_ended()
            unsure = bool(step.pending.get("unknown"))
            try:
                return step._attempt(
                    asked,
                    lambda: self.platform.guard.resume(step._pending_id(), run_id=self.run_id),
                )
            except NotExecuted:
                if not unsure:
                    raise
            # It was in doubt, and now it is certain that nothing happened. So the step may
            # ask once more. That is a new action, with every check and approval of its own.
        with self._noted(capability_id):
            if (step.pending is not None and asked not in step._done
                    and not self.platform.registry.get(capability_id)._while_waiting):
                raise ContractViolation(
                    "run: another effect would change the step: finish the pending action first"
                )
            scoped = self.platform.issuer.attenuate(
                self.delegation,
                capabilities=frozenset({capability_id}),
                idempotency_key=key,
                now=self.platform.clock(),
            )

        def submit() -> ExecutionReceipt:
            return self.platform.guard.submit(
                capability_id=capability_id,
                arguments=arguments,
                delegation=scoped,
                idempotency_key=key,
                agent_note=note,
                advice=board.signals() if board else None,
            )

        # Something this step already did, asked again on the way to what it waits for.
        # The guard answers a repeat from the store, and the wait is not over.
        return submit() if step.pending is not None else step._attempt(asked, submit)

    def _asked(self, capability_id: str, arguments: Mapping[str, Any], key: str | None) -> str:
        """What a call asks for, so that a step can be held to it. 40 and 40.00 are one."""
        registry = self.platform.registry
        if registry.has(capability_id):
            arguments = registry.get(capability_id).as_written(arguments)
        return digest({"capability": capability_id, "arguments": arguments, "key": key})

    def _pending_id(self) -> str:
        if self.pending is None:
            raise ContractViolation("nothing is pending")
        return str(self.pending["action_id"])

    def _is_ours(self) -> bool:
        """Whether the pending action was proposed by this run."""
        try:
            record = self.platform._store.action(self._pending_id())
        except StoreUnavailable:
            return True  # the guard will say that it is unavailable
        return record.intent.run_id == self.run_id

    def _attempt(self, asked: str, call: Any) -> ExecutionReceipt:
        """Run a guard call, and remember what to wait for if it does not finish."""
        try:
            receipt: ExecutionReceipt = call()
        except ApprovalRequired as pause:
            self.pending = {
                "action_id": pause.action_id,
                "approval_id": pause.approval_id,
                "asked": asked,
                "done": list(self._done),
            }
            raise
        except OutcomeUnknown as unknown:
            self.pending = {
                "action_id": unknown.action_id,
                "unknown": True,
                "asked": asked,
                "done": list(self._done),
            }
            raise
        except PolicyDenied as refusal:
            if not (refusal.retryable and self.pending):
                self.pending = None
            raise
        except NotExecuted:
            # Certain, so there is nothing left to wait for and the key is free again.
            self.pending = None
            raise
        self.pending = None
        self._done.append(asked)
        return receipt

    @contextmanager
    def limited_to(self, capabilities: frozenset[str]) -> Iterator[None]:
        """Hold this run to what the current workflow step declared."""
        self._unless_ended()
        before = self._step_capabilities
        self._step_capabilities = capabilities
        self._done = list(self.pending["done"]) if self.pending else []
        try:
            yield
        finally:
            self._step_capabilities = before

    @contextmanager
    def _noted(self, *capabilities: str, counts: str = "tool_calls") -> Iterator[None]:
        """Put a refusal on record that the guard never gets to see. ``counts`` names what
        the call is charged as."""
        try:
            yield
        except CausewayError as refusal:
            self._reject(
                refusal.reason_code,
                *capabilities,
                code=public_code(refusal),
                detail=str(refusal),
                counts=counts,
            )
            raise

    def _reject(
        self,
        reason_code: str,
        *asked: str,
        code: PublicCode,
        detail: str = "",
        counts: str = "tool_calls",
    ) -> None:
        """Record that something was refused before it reached the guard.

        For an adapter that turns a call away itself. If the store is down the refusal
        still stands, and only its record is missing.
        """
        over = getattr(self.budget, counts) - getattr(self.budget.budget, f"max_{counts}")
        if reason_code == BudgetExhausted.reason_code and over > 1:
            return  # Said once. After that, a loop would fill the store and nothing else.
        with suppress(StoreUnavailable):
            self._record(
                events.DELEGATION_REJECTED,
                {"public_code": code.value},
                protected={
                    "reason_code": reason_code,
                    "detail": detail,
                    "capabilities": [ascii(name)[1:-1][:200] for name in sorted(asked)],
                },
                domain=EventDomain.IDENTITY,
            )

    def _declared(self) -> frozenset[str] | None:
        """What the current step may call, or ``None`` outside a workflow. A subagent is
        held to the step that started it and to the step its parent is in now."""
        found = [self._step_capabilities, self._parent._declared() if self._parent else None]
        limits = [each for each in found if each is not None]
        return frozenset.intersection(*limits) if limits else None

    # -- ending ---------------------------------------------------------------

    def end(self, *, reason: str = "") -> RunState:
        """End this run, for every process that holds it. Calling it again changes nothing.

        From here on the guard refuses any action of the run, and what waited for an
        approval is closed. An action that had already started is not undone: it finishes,
        or is settled with ``reconcile``. A workflow that was still going is cancelled.
        """
        store = self.platform._store
        while True:
            raw = store.load_run(self.run_id)
            state = self._without_workflow() if raw is None else RunState.from_json(raw)
            if state.status in ENDED:
                return self._closed(state)
            if state.workflow_id:
                state.status, state.error = RunStatus.CANCELLED, "cancelled"
            else:
                state.status = RunStatus.COMPLETED
            state.budget = self.budget.snapshot()
            try:
                if store.swap_run(
                    self.run_id, state.as_json(), was=raw, event=self._end_event(state, reason)
                ):
                    return self._closed(state)
            except ContractViolation:
                now = store.load_run(self.run_id)
                if now is None or now["status"] not in ENDED:
                    raise

    def keep_budget(self) -> None:
        """Store what this run uses as it goes, for a run without a workflow that must
        survive a restart. Picks up what an earlier process used under the same run id, and
        shares one ceiling with any other process that holds it now."""
        store = self.platform._store
        raw = store.load_run(self.run_id)
        if raw is not None:
            if raw["status"] in ENDED:
                return  # A restarted server still needs to answer that its session ended.
            self.budget.restore(raw["budget"])

        def keep() -> None:
            while True:
                raw = self._unless_ended()
                state = self._without_workflow() if raw is None else RunState.from_json(raw)
                state.budget = self.budget.snapshot()
                try:
                    if store.swap_run(self.run_id, state.as_json(), was=raw):
                        return
                except ContractViolation:
                    self._unless_ended()
                    raise

        self.budget.keep = keep
        if raw is None:
            keep()

    def _unless_ended(self) -> Mapping[str, Any] | None:
        """What is on file for this run. An ended run is refused like any other action of
        one: nothing was tried, so nobody has to look whether it happened."""
        raw = self.platform._store.load_run(self.run_id)
        if raw is not None and raw["status"] in ENDED:
            raise PolicyDenied("run: has ended: begin a new run", reason_code="run_ended")
        return raw

    def _without_workflow(self) -> RunState:
        return RunState(
            run_id=self.run_id,
            workflow_id="",
            workflow_version="",
            status=RunStatus.RUNNING,
            current_step="",
            owner=self.identity(),
        )

    def _close(self, state: RunState, *, record: Checkpoints, detail: str = "") -> RunState:
        """How the workflow runner ends a run, with the final state. You want ``end``.

        Returns what is on file: an earlier end if someone else was first, and a run that
        goes on if another worker took it over. That worker ends it then, and not this one.
        """
        if state.status not in ENDED:
            raise ContractViolation("a run is closed with a final status")
        self.budget.pause()
        state.budget = self.budget.snapshot()
        try:
            if not record.save(state, event=self._end_event(state, detail)):
                state = record.stored()
        except ContractViolation:
            if not record.ended():
                raise
            state = record.stored()
        return self._closed(state) if state.status in ENDED else state

    def _end_event(self, state: RunState, detail: str) -> EventDraft:
        """The one event for the end of this run. It is written with the end itself, so of
        two workers that end a run only the first one gives the reason."""
        return self._draft(
            events.RUN_FINISHED if state.status is RunStatus.COMPLETED else events.RUN_FAILED,
            self.standing(state),
            protected={"error": state.error, "detail": detail, "budget": state.budget},
        )

    def versions(self, state: RunState | None = None) -> dict[str, Any]:
        """Which version of everything that decides what a run does, for its open events."""
        body = self.delegation.body
        flow = {}
        if state is not None and state.workflow_id:
            flow = {"workflow": state.workflow_id, "workflow_version": state.workflow_version}
        return {
            **flow,
            "agent_version": body.agent_version,
            "policy_version": self.platform.policy.version,
            "question_set_version": GUARDRAIL_QUESTIONS_VERSION,
        }

    def standing(self, state: RunState) -> dict[str, Any]:
        """Where a run is and what it has used, for the event at a pause or at the end.

        ``None`` means that nobody counted it, and is not zero. ``active_seconds`` is time
        spent working. How long the run took with all its waiting is the time between its
        first and its last event.
        """
        used: Mapping[str, Any] = state.budget
        models = self.platform.models.use(self.run_id)
        return {
            **self.versions(state),
            "status": state.status.value,
            "step": state.current_step or None,
            "steps": len(state.history),
            "tool_calls": used.get("tool_calls"),
            "active_seconds": used.get("active_seconds"),
            "model_calls": models and models.calls,
            "model_tokens": models and models.tokens,
            "open_model_calls": models and models.open_calls,
            "unmeasured_model_calls": models and models.unmeasured_calls,
        }

    def _closed(self, state: RunState) -> RunState:
        """What follows once the end is on file, and only then.

        Every action checks for the end after it is on file and before it waits or starts,
        so whatever the sweep below misses still finds out. If this stops halfway, calling
        ``end`` again does the rest.
        """
        self.budget.keep = None
        self.pending = None
        self.budget.pause()
        self.platform.guard.end_run(self.run_id, tenant=self.tenant)
        with suppress(StoreUnavailable):  # they are gone, and only the record is missing
            self.platform.memory.forget_run(delegation=self.delegation)
        return state

    # -- judging --------------------------------------------------------------

    def judge(self, labels: Mapping[str, frozenset[str]] | None = None) -> SystemOne:
        """The judgment model, behind the model gateway. Every call is charged to this run
        before it is made, whoever makes it.

        ``labels`` says which protected data sits in which part of the state, so the
        gateway can mask what the model is not cleared for.
        """
        judge = self.platform.models.judge_for(
            self._context(RiskTier.R1_INTERNAL_READ),
            self.platform.guard.vault(self.run_id),
            labels or {},
        )
        budget = self.budget
        check = self._unless_ended

        class TimedJudge(CountingJudge):
            def ask(self, state: State, questions: dict[str, Question]) -> JudgmentResult:
                check()
                with budget._working():
                    return super().ask(state, questions)

        return TimedJudge(judge, charge=lambda questions: budget.check_in())

    def _context(self, risk_tier: RiskTier) -> RunContext:
        body = self.delegation.body
        return RunContext(
            run_id=body.run_id,
            tenant=body.tenant,
            actor=body.workload.service,
            principal_id=body.principal.id,
            purpose=body.purpose,
            risk_tier=risk_tier,
            subject=body.subject,
        )

    @_active
    def complete(
        self,
        model_id: str,
        client: ModelClient,
        messages: Sequence[Mapping[str, Any]],
        *,
        labels: Mapping[str, frozenset[str]] | None = None,
        risk_tier: RiskTier = RiskTier.R1_INTERNAL_READ,
    ) -> ModelReply:
        """Send messages to a model of the catalogue. The reply is untrusted text.

        ``labels`` says which protected data sits under which field name, so the gateway can
        mask what the model is not cleared for. ``risk_tier`` is that of the decision the
        answer will inform. The call and its tokens are charged to this run, which its
        subagents share.
        """
        self.budget.check_in()
        return self.platform.models.complete(
            self._context(risk_tier),
            self.platform.guard.vault(self.run_id),
            model_id,
            client,
            messages,
            labels or {},
        )

    @_active
    def ask(
        self,
        state: State,
        questions: Mapping[str, Question],
        *,
        labels: Mapping[str, frozenset[str]] | None = None,
    ) -> JudgmentResult:
        """Ask a batch of typed questions."""
        return self.judge(labels).ask(state, dict(questions))

    @_active
    def falsify(
        self,
        suite: FalsificationSuite,
        state: State,
        *,
        subject: str = "",
        labels: Mapping[str, frozenset[str]] | None = None,
    ) -> FalsificationReport:
        """Try to break a claim, and record what survived."""
        report = suite.run(self.judge(labels), state, subject=subject)
        self._record(
            events.FALSIFICATION_RUN,
            {
                "suite": report.suite_id,
                "verdict": report.verdict.value,
                "refuted": len(report.refutations),
            },
            protected={"refutations": [finding.falsifier_id for finding in report.refutations]},
            domain=EventDomain.JUDGMENT,
        )
        return report

    @_active
    def deliberate(
        self,
        case: ReviewCase,
        supervisors: Sequence[Supervisor],
        *,
        labels: Mapping[str, frozenset[str]] | None = None,
    ) -> BoardDecision:
        """Ask a board of model supervisors, each with a narrow charter."""
        decision = SupervisorBoard(list(supervisors)).deliberate(case, self.judge(labels))
        self._record(
            events.BOARD_DELIBERATED,
            {"outcome": decision.outcome.value, "members": len(decision.verdicts)},
            protected={
                "rationale": decision.rationale,
                "verdicts": [
                    {
                        "supervisor": verdict.supervisor_id,
                        "position": verdict.position.value,
                        "findings": [finding.code for finding in verdict.findings],
                    }
                    for verdict in decision.verdicts
                ],
            },
            domain=EventDomain.JUDGMENT,
        )
        return decision

    # -- knowledge ------------------------------------------------------------

    def _check_switches(self, asked: str) -> None:
        """Documents and notes pass neither the guard nor the model gateway, so the
        switches that stop everything are read here."""
        off = self.platform._store.switched_off(["all", f"tenant:{self.tenant}"])
        if off is None:
            return
        refusal = PolicyDenied(f"{off} is switched off", reason_code="kill_switch")
        self._record(
            events.POLICY_DENIED,
            {"public_code": refusal.public_code.value, "retryable": False},
            protected={"reason_code": refusal.reason_code, "detail": str(refusal), "asked": asked},
            domain=EventDomain.POLICY,
        )
        raise refusal

    @_active
    def retrieve(
        self, query: str, *, limit: int = 5, allowed_labels: frozenset[str] = frozenset()
    ) -> RetrievalResult:
        """Search documents this person may see, for this run's purpose.

        Labelled documents are left out unless their label is named here. The text comes
        back in clear, so a label is refused unless the agent's model is cleared for it,
        and the run is marked as having read it. To read protected data that the model may
        not see, use a capability: its output comes back as tokens.

        A document whose class is not on the card of the app's ``agent_model`` is left out.
        Without an ``agent_model`` your own code is the reader. Either way the run has read
        that class from here on, and no model with a lower card gets anything from it.
        """
        self._check_switches("retrieve")
        vault = self.platform.guard.vault(self.run_id)
        # For the record. A card code in it may not be kept there either.
        shown = vault.view(
            {"query": query}, {}, written=is_query, to_agent=False, fields={"query"}
        )
        asked = shown.data["query"]
        if matched := vault.take_silent_matches():
            self.platform._store.append(
                events.hidden_value_written(self.platform.signer, self.delegation.body, matched)
            )
        refused = sorted(allowed_labels - self.platform.guard.agent_clear_labels)
        if refused:
            self._record(
                events.RETRIEVAL_PERFORMED,
                {"returned": 0},
                protected={"query": asked, "refused_labels": refused},
                domain=EventDomain.RETRIEVAL,
            )
            raise PolicyDenied(
                "the agent's model is not cleared for that label",
                reason_code="label_not_cleared",
            )
        agent_model = self.platform.spec.agent_model
        try:
            result = self.platform.retrieval._query(
                query,
                delegation=self.delegation,
                allowed_labels=allowed_labels,
                limit=limit,
                now=self.platform.clock(),
                reader=self.platform.models.card(agent_model) if agent_model else None,
                _charge=self.budget.charge_retrieval,
            )
        except BudgetExhausted as spent:
            self._record(
                events.RETRIEVAL_PERFORMED,
                {"returned": 0},
                protected={"query": asked, "reason_code": spent.reason_code},
                domain=EventDomain.RETRIEVAL,
            )
            raise
        # Before the text is handed out. From here on it may be in anything the agent
        # writes, so the vault has to know it and the run has to carry the labels.
        shown = vault.view(*result.labelled_state(), clear=allowed_labels)
        self.platform._store.add_run_labels(self.run_id, shown.clear)
        for chunk in result.chunks:
            vault.note_shown(chunk.text)
            if chunk.label is None:
                self.platform._store.raise_run_class(self.run_id, chunk.classification)
        self._record(
            events.RETRIEVAL_PERFORMED,
            {
                "returned": len(result.chunks), "withheld": result.withheld,
                "pages": [
                    events.page_tag(self.platform.signer.tag, self.tenant, citation)
                    for citation in result.citations
                ],
            },
            protected={"query": asked, "citations": list(result.citations)},
            domain=EventDomain.RETRIEVAL,
        )
        return result

    def _note_permission(self) -> None:
        """Explain missing setup. The guard decides whether an allow rule applies."""
        packs = self.platform.spec.domain_packs
        if not self.platform.registry.has("memory.keep"):
            message = "memory: no owner: own memory and allow memory.keep in a domain pack"
        elif not any(
            rule.effect is RuleEffect.ALLOW and "memory.keep" in rule.capabilities
            and "memory" in rule.domains for pack in packs for rule in pack.rules
        ):
            message = "memory: no rule: allow memory.keep in the pack that owns memory"
        elif "memory.keep" not in self.delegation.body.capabilities:
            message = (
                "memory: lasting note not delegated: add 'memory.keep' to capabilities= "
                "in Platform.begin and each parent run.spawn"
            )
        else:
            return
        with self._noted("memory.keep"):
            raise PolicyDenied(message, reason_code="not_held")

    @_active
    def remember(
        self,
        key: str,
        value: str,
        *,
        scope: MemoryScope = MemoryScope.TASK,
        provenance: str = "agent",
        case_id: str | None = None,
        ttl: timedelta | None = None,
    ) -> MemoryEntry:
        """Write a note. It carries the labels of everything this run saw in clear."""
        self._check_switches("remember")
        memory = self.platform.memory
        if scope is MemoryScope.TASK:
            return memory.write(
                delegation=self.delegation, vault=self.platform.guard.vault(self.run_id),
                key=key, value=value, provenance=provenance, case_id=case_id, ttl=ttl,
                now=self.platform.clock(),
            )
        body = self.delegation.body
        owner = memory._owner(body, scope, case_id, writing=True)
        self._note_permission()
        args: dict[str, Any] = {
            "scope": scope.value, "key": key, "value": value,
            "owner_ref": _owner_ref(self.platform.signer, body.tenant, scope, owner[2]),
            "provenance": provenance,
        }
        if ttl is not None:
            args["ttl_us"] = ttl // timedelta(microseconds=1)
        written = self.platform.registry.get("memory.keep").as_written(args)
        request = memory._keep_key(body, owner, written, now=self.platform.clock())
        receipt = self.act("memory.keep", args, key=request)
        return memory._kept(
            delegation=self.delegation, key=written["key"], scope=scope, case_id=case_id,
            action_id=receipt.action_id, value=written["value"], now=self.platform.clock(),
        )

    def recall(
        self, key: str, *, scope: MemoryScope = MemoryScope.TASK, case_id: str | None = None
    ) -> MemoryEntry | None:
        """Read a note back. Treat it as untrusted: an earlier run wrote it."""
        # The vault drops its tokens if another process ended this run.
        vault = self.platform.guard.vault(self.run_id)
        with self.budget._working():
            self._check_switches("recall")
            return self.platform.memory.read(
                delegation=self.delegation,
                vault=vault,
                scope=scope,
                key=key,
                case_id=case_id,
                now=self.platform.clock(),
            )

    # -- evidence -------------------------------------------------------------

    @_active
    def record(self, event_type: str, *, protected: Mapping[str, Any] | None = None) -> None:
        """Write an event of your own into the run's evidence.

        Its name starts with ``app.`` and what it says belongs in ``protected``. The names
        of the platform are refused: an application could otherwise put on record that
        something happened, was approved or was answered, when it was not.
        """
        events.check_app_type(event_type)
        self._record(event_type, protected=protected)

    def _record(
        self,
        event_type: str,
        payload: Mapping[str, Any] | None = None,
        *,
        protected: Mapping[str, Any] | None = None,
        domain: EventDomain = EventDomain.AGENT,
        by_principal: bool = False,
    ) -> None:
        self.platform._store.append(
            self._draft(
                event_type, payload, protected=protected, domain=domain, by_principal=by_principal
            )
        )

    def _draft(
        self,
        event_type: str,
        payload: Mapping[str, Any] | None = None,
        *,
        protected: Mapping[str, Any] | None = None,
        domain: EventDomain = EventDomain.AGENT,
        by_principal: bool = False,
    ) -> EventDraft:
        body = self.delegation.body
        return EventDraft(
            domain=domain,
            event_type=event_type,
            run_id=self.run_id,
            tenant=self.tenant,
            actor=body.principal.id if by_principal else body.workload.service,
            payload=payload or {},
            protected=protected,
            subject_ref=(
                events.subject_ref(self.platform.signer, tenant=body.tenant, subject=body.subject)
                if body.subject
                else None
            ),
        )

    # -- subagents ------------------------------------------------------------

    @_active
    def spawn(
        self,
        *,
        capabilities: frozenset[str],
        purpose: str | None = None,
        constraints: Constraints | None = None,
        max_risk_tier: RiskTier | None = None,
        lifetime: timedelta | None = None,
    ) -> AgentRun:
        """Start a subagent that holds less than this run does.

        Widening is refused when the envelope is minted, so a subagent that is fully
        taken over still cannot reach what this run could not. That includes a resource, a
        destination or a data class that this run does not name: name them in
        ``Platform.begin`` to hand some of them on. It draws on this run's
        budget, or ten subagents would mean ten budgets. Inside a workflow step it gets
        what the step declared and nothing else, or a step could reach through it.
        """
        with self._noted(*capabilities, counts="subagents"):
            declared = self._declared()
            if declared is not None and capabilities <= self.delegation.body.capabilities:
                capabilities = capabilities & declared
            self.budget.charge_subagent()
            held, asked = self.delegation.body.constraints, constraints or Constraints()
            narrowed = held.meet(asked)
            for name in ("resources", "destinations", "data_classes"):
                if getattr(held, name) is None and getattr(asked, name):
                    raise AttenuationViolation(
                        f"this run names no {name}, so it has none to hand on; "
                        "name them in begin()"
                    )
            if max_risk_tier is not None:
                narrowed = narrowed.meet(Constraints(max_risk_tier=max_risk_tier))
            child = self.platform.issuer.attenuate(
                self.delegation,
                capabilities=capabilities,
                constraints=narrowed,
                purpose=purpose,
                lifetime=lifetime,
                now=self.platform.clock(),
            )
        self._record(
            events.DELEGATION_ATTENUATED,
            {"depth": child.body.depth, "capabilities": sorted(capabilities)},
            domain=EventDomain.IDENTITY,
        )
        return AgentRun(
            platform=self.platform,
            delegation=child,
            budget=self.budget,
            parent_run_id=self.run_id,
            _step_capabilities=declared,
            _parent=self,
        )

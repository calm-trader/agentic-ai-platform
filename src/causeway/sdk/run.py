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
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from ..canonical import digest
from ..contracts.action import ExecutionReceipt
from ..contracts.delegation import Constraints, SignedDelegation
from ..contracts.evidence import EventDomain
from ..contracts.identity import Principal
from ..contracts.judgment import JudgmentResult, Question, State, SystemOne
from ..contracts.risk import RiskTier
from ..contracts.store import EventDraft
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
)
from ..evidence import events
from ..gateway.model_gateway import RunContext
from ..gateway.transaction_guard import public_code
from ..judgment.counting import CountingJudge
from ..knowledge.memory import MemoryEntry, MemoryScope
from ..knowledge.retrieval import RetrievalResult, is_query
from ..runtime.budgets import BudgetLedger
from ..runtime.workflow import ENDED, Checkpoints, RunState, RunStatus
from ..verify.falsify import FalsificationReport, FalsificationSuite
from ..verify.supervisors import BoardDecision, ReviewCase, Supervisor, SupervisorBoard

if TYPE_CHECKING:  # pragma: no cover
    from .platform import Platform

JUDGMENT_COST = Decimal("0.0002")
"""A nominal price, so spend budgets do something in the sandbox."""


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
            self.budget.charge_tool_call()
        asked = self._asked(capability_id, arguments, key)
        if self.pending is not None and self.pending["asked"] == asked and not self._is_ours():
            # Another run of this person holds the key. Only that run can continue the
            # action, so ask again under the same key and hear what became of it.
            self.pending = None
        if self.pending is not None and self.pending["asked"] == asked:
            unsure = bool(self.pending.get("unknown"))
            try:
                return self._attempt(
                    asked,
                    lambda: self.platform.guard.resume(self._pending_id(), run_id=self.run_id),
                )
            except NotExecuted:
                if not unsure:
                    raise
            # It was in doubt, and now it is certain that nothing happened. So the step may
            # ask once more. That is a new action, with every check and approval of its own.
        if self.pending is not None and asked not in self._done:
            raise ContractViolation("the step now asks for something else than it waited for")
        with self._noted(capability_id):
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
        return submit() if self.pending is not None else self._attempt(asked, submit)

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
            record = self.platform.store.action(self._pending_id())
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
            self.reject(
                refusal.reason_code,
                *capabilities,
                code=public_code(refusal),
                detail=str(refusal),
                counts=counts,
            )
            raise

    def reject(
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
            self.record(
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
        store = self.platform.store
        while True:
            raw = store.load_run(self.run_id)
            state = self._without_workflow() if raw is None else RunState.from_json(raw)
            if state.status in ENDED:
                return self._closed(state)
            if state.workflow_id:
                state.status, state.error = RunStatus.CANCELLED, "cancelled"
            else:
                state.status = RunStatus.COMPLETED
            if raw is None:
                self.budget.pause()
                state.budget = self.budget.snapshot()
            # Else what is on file is the whole use. This handle may never have counted.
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
        store = self.platform.store
        raw = store.load_run(self.run_id)
        if raw is not None:
            if raw["status"] in ENDED:
                return  # the guard refuses whatever comes
            self.budget.restore(raw["budget"])
            self.budget.resume()
        counted = self.budget.snapshot() if raw is None else raw["budget"]

        lock = threading.Lock()

        def keep() -> None:
            # Another server may hold the same run. So what this one used since it last
            # looked is added to what is on file, and the sum is what gets checked.
            nonlocal counted
            with lock:
                while True:
                    mine = self.budget.snapshot()
                    raw = self._unless_ended()
                    state = self._without_workflow() if raw is None else RunState.from_json(raw)
                    if raw is None:
                        state.budget = mine
                    else:
                        state.budget = self.budget.shared(raw["budget"], mine, counted)
                    try:
                        saved = store.swap_run(self.run_id, state.as_json(), was=raw)
                    except ContractViolation:
                        self._unless_ended()  # it ended just now, and this says so
                        raise
                    if saved:
                        break
                counted = state.budget
                self.budget.catch_up(counted, mine)

        self.budget.keep = keep

    def _unless_ended(self) -> Mapping[str, Any] | None:
        """What is on file for this run. An ended run is refused like any other action of
        one: nothing was tried, so nobody has to look whether it happened."""
        raw = self.platform.store.load_run(self.run_id)
        if raw is not None and raw["status"] in ENDED:
            raise PolicyDenied("this run has ended", reason_code="run_ended")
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

    def close(self, state: RunState, *, record: Checkpoints, detail: str = "") -> RunState:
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
            {
                "status": state.status.value,
                "step": state.current_step,
                "steps": len(state.history),
            },
            protected={"error": state.error, "detail": detail, "budget": state.budget},
        )

    def _closed(self, state: RunState) -> RunState:
        """What follows once the end is on file, and only then.

        Every action checks for the end after it is on file and before it waits or starts,
        so whatever the sweep below misses still finds out. If this stops halfway, calling
        ``end`` again does the rest.
        """
        self.budget.pause()
        self.budget.keep = None
        self.pending = None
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
        body = self.delegation.body
        judge = self.platform.models.judge_for(
            RunContext(
                run_id=body.run_id,
                tenant=body.tenant,
                actor=body.workload.service,
                purpose=body.purpose,
                risk_tier=RiskTier.R1_INTERNAL_READ,
                subject=body.subject,
            ),
            self.platform.guard.vault(body.run_id),
            labels or {},
        )
        return CountingJudge(
            judge, charge=lambda questions: self.budget.charge_judgment(cost=JUDGMENT_COST)
        )

    def ask(
        self,
        state: State,
        questions: Mapping[str, Question],
        *,
        labels: Mapping[str, frozenset[str]] | None = None,
    ) -> JudgmentResult:
        """Ask a batch of typed questions."""
        return self.judge(labels).ask(state, dict(questions))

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
        self.record(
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

    def deliberate(
        self,
        case: ReviewCase,
        supervisors: Sequence[Supervisor],
        *,
        labels: Mapping[str, frozenset[str]] | None = None,
    ) -> BoardDecision:
        """Ask a board of model supervisors, each with a narrow charter."""
        decision = SupervisorBoard(list(supervisors)).deliberate(case, self.judge(labels))
        self.record(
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
        off = self.platform.store.switched_off(["all", f"tenant:{self.tenant}"])
        if off is None:
            return
        refusal = PolicyDenied(f"{off} is switched off", reason_code="kill_switch")
        self.record(
            events.POLICY_DENIED,
            {"public_code": refusal.public_code.value, "retryable": False},
            protected={"reason_code": refusal.reason_code, "detail": str(refusal), "asked": asked},
            domain=EventDomain.POLICY,
        )
        raise refusal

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
            self.platform.store.append(
                events.hidden_value_written(self.platform.signer, self.delegation.body, matched)
            )
        refused = sorted(allowed_labels - self.platform.guard.agent_clear_labels)
        if refused:
            self.record(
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
        result = self.platform.retrieval.query(
            query,
            delegation=self.delegation,
            allowed_labels=allowed_labels,
            limit=limit,
            now=self.platform.clock(),
            reader=self.platform.models.card(agent_model) if agent_model else None,
        )
        # First of all: a search that is refused hands out nothing, so it marks nothing.
        try:
            self.budget.charge_retrieval(len(result.chunks))
        except BudgetExhausted as spent:
            self.record(
                events.RETRIEVAL_PERFORMED,
                {"returned": 0},
                protected={"query": asked, "reason_code": spent.reason_code},
                domain=EventDomain.RETRIEVAL,
            )
            raise
        # Before the text is handed out. From here on it may be in anything the agent
        # writes, so the vault has to know it and the run has to carry the labels.
        shown = vault.view(*result.labelled_state(), clear=allowed_labels)
        self.platform.store.add_run_labels(self.run_id, shown.clear)
        for chunk in result.chunks:
            vault.note_shown(chunk.text)
            if chunk.label is None:
                self.platform.store.raise_run_class(self.run_id, chunk.classification)
        self.record(
            events.RETRIEVAL_PERFORMED,
            {"returned": len(result.chunks), "withheld": result.withheld},
            protected={"query": asked, "citations": list(result.citations)},
            domain=EventDomain.RETRIEVAL,
        )
        return result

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
        return self.platform.memory.write(
            delegation=self.delegation,
            vault=self.platform.guard.vault(self.run_id),
            scope=scope,
            key=key,
            value=value,
            provenance=provenance,
            case_id=case_id,
            ttl=ttl,
            now=self.platform.clock(),
        )

    def recall(
        self, key: str, *, scope: MemoryScope = MemoryScope.TASK, case_id: str | None = None
    ) -> MemoryEntry | None:
        """Read a note back. Treat it as untrusted: an earlier run wrote it."""
        self._check_switches("recall")
        return self.platform.memory.read(
            delegation=self.delegation,
            vault=self.platform.guard.vault(self.run_id),
            scope=scope,
            key=key,
            case_id=case_id,
            now=self.platform.clock(),
        )

    # -- evidence -------------------------------------------------------------

    def record(
        self,
        event_type: str,
        payload: Mapping[str, Any] | None = None,
        *,
        protected: Mapping[str, Any] | None = None,
        domain: EventDomain = EventDomain.AGENT,
        by_principal: bool = False,
    ) -> None:
        """Write an event into the run's evidence.

        Your own events start with ``app.`` and their detail belongs in ``protected``.
        """
        self.platform.store.append(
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
        self.record(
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

"""``AgentRun``: what a team writes against.

Everything here goes through a control. There is no ``http()``, no raw model call and
no way to read a credential. A team that can only do governed things does not have to
remember which ones those are.

``act`` takes a capability name and arguments. It does not take an amount, a purpose
or a destination next to them, because in 0.1 it did, and the policy checked those
while the handler used the arguments.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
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
from ..errors import ApprovalRequired, ContractViolation, OutcomeUnknown, PolicyDenied
from ..evidence import events
from ..gateway.model_gateway import RunContext
from ..knowledge.retrieval import RetrievalResult
from ..runtime.budgets import BudgetLedger
from ..verify.falsify import FalsificationReport, FalsificationSuite
from ..verify.supervisors import BoardDecision, ReviewCase, Supervisor, SupervisorBoard

if TYPE_CHECKING:  # pragma: no cover
    from .platform import Platform

JUDGMENT_COST = Decimal("0.0002")
"""A nominal price, so spend budgets do something in the sandbox."""


@dataclass(slots=True)
class AgentRun:
    """One run, for one person, for one purpose."""

    platform: Platform
    delegation: SignedDelegation
    budget: BudgetLedger
    parent_run_id: str | None = None
    pending: dict[str, Any] | None = None
    """The action this run waits for. Set by ``act`` and stored by the workflow."""
    _step_capabilities: frozenset[str] | None = field(default=None, repr=False)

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
        if self._step_capabilities is not None and capability_id not in self._step_capabilities:
            raise PolicyDenied(
                "this step does not declare that capability", reason_code="undeclared_in_step"
            )
        self.budget.charge_tool_call()
        asked = digest({"capability": capability_id, "arguments": dict(arguments), "key": key})
        if self.pending is not None:
            if self.pending["asked"] != asked:
                raise ContractViolation("the step now asks for something else than it waited for")
            return self._attempt(asked, lambda: self.platform.guard.resume(self._pending_id()))
        scoped = self.platform.issuer.attenuate(
            self.delegation,
            capabilities=frozenset({capability_id}),
            idempotency_key=key,
            now=self.platform.clock(),
        )
        return self._attempt(
            asked,
            lambda: self.platform.guard.submit(
                capability_id=capability_id,
                arguments=arguments,
                delegation=scoped,
                idempotency_key=key,
                agent_note=note,
                advice=board.signals() if board else None,
            ),
        )

    def _pending_id(self) -> str:
        if self.pending is None:
            raise ContractViolation("nothing is pending")
        return str(self.pending["action_id"])

    def _attempt(self, asked: str, call: Any) -> ExecutionReceipt:
        """Run a guard call, and remember what to wait for if it does not finish."""
        try:
            receipt: ExecutionReceipt = call()
        except ApprovalRequired as pause:
            self.pending = {
                "action_id": pause.action_id,
                "approval_id": pause.approval_id,
                "asked": asked,
            }
            raise
        except OutcomeUnknown as unknown:
            self.pending = {"action_id": unknown.action_id, "asked": asked}
            raise
        except PolicyDenied as refusal:
            if not (refusal.retryable and self.pending):
                self.pending = None
            raise
        self.pending = None
        return receipt

    @contextmanager
    def limited_to(self, capabilities: frozenset[str]) -> Iterator[None]:
        """Hold this run to what the current workflow step declared."""
        before = self._step_capabilities
        self._step_capabilities = capabilities
        try:
            yield
        finally:
            self._step_capabilities = before

    # -- judging --------------------------------------------------------------

    def judge(self, labels: Mapping[str, frozenset[str]] | None = None) -> SystemOne:
        """The judgment model, behind the model gateway.

        ``labels`` says which protected data sits in which part of the state, so the
        gateway can mask what the model is not cleared for.
        """
        body = self.delegation.body
        return self.platform.models.judge_for(
            RunContext(
                run_id=body.run_id,
                tenant=body.tenant,
                actor=body.workload.service,
                purpose=body.purpose,
                risk_tier=RiskTier.R1,
            ),
            self.platform.guard.vault(body.run_id),
            labels or {},
        )

    def ask(
        self,
        state: State,
        questions: Mapping[str, Question],
        *,
        labels: Mapping[str, frozenset[str]] | None = None,
    ) -> JudgmentResult:
        """Ask a batch of typed questions."""
        self.budget.charge_judgment(cost=JUDGMENT_COST)
        return self.judge(labels).ask(state, questions)

    def falsify(
        self, suite: FalsificationSuite, state: State, *, subject: str = ""
    ) -> FalsificationReport:
        """Try to break a claim, and record what survived."""
        self.budget.charge_judgment(cost=JUDGMENT_COST)
        report = suite.run(self.judge(), state, subject=subject)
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

    def deliberate(self, case: ReviewCase, supervisors: Sequence[Supervisor]) -> BoardDecision:
        """Ask a board of model supervisors, each with a narrow charter."""
        self.budget.charge_judgment(calls=len(supervisors), cost=JUDGMENT_COST * len(supervisors))
        decision = SupervisorBoard(list(supervisors)).deliberate(case, self.judge())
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

    def retrieve(self, query: str, *, limit: int = 5) -> RetrievalResult:
        """Search documents this person may see, for this run's purpose."""
        result = self.platform.retrieval.query(query, delegation=self.delegation, limit=limit)
        self.budget.charge_retrieval(len(result.chunks))
        self.record(
            events.RETRIEVAL_PERFORMED,
            {"returned": len(result.chunks), "withheld": result.withheld},
            protected={"query": query, "citations": list(result.citations)},
            domain=EventDomain.RETRIEVAL,
        )
        return result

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
        body = self.delegation.body
        self.platform.store.append(
            EventDraft(
                domain=domain,
                event_type=event_type,
                run_id=self.run_id,
                tenant=self.tenant,
                actor=body.principal.id if by_principal else body.workload.service,
                payload=payload or {},
                protected=protected,
                subject_ref=(
                    events.subject_ref(
                        self.platform.signer, tenant=body.tenant, subject=body.subject
                    )
                    if body.subject
                    else None
                ),
            )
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
        taken over still cannot reach what this run could not. It draws on this run's
        budget, or ten subagents would mean ten budgets.
        """
        self.budget.charge_subagent()
        narrowed = self.delegation.body.constraints.meet(constraints or Constraints())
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
        )

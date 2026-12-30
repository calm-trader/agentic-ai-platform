"""The supervisor board: many narrow reviewers, one deterministic aggregation.

A single "judge" model asked whether an agent's proposal is acceptable has to
hold safety, policy, evidence quality, domain correctness and business
consequence in mind at once. It will produce one answer, and that answer will
be dominated by whichever concern the prompt happened to emphasise. Worse, the
answer arrives as a single number with no way to see which concern drove it.

The members are *model supervisors*: a set of questions put to a judgment model, with
a threshold. They are not people and hold no licence. A model supervisor is not a
registered principal, a clinical supervisor or a contracting officer, and its verdict
does not satisfy a rule that requires one of those to review something.

So the platform runs a board instead. Each supervisor has a narrow charter, its
own questions and its own verdict. They do not talk to each other, deliberately:
independent reviewers who cannot see each other's answers disagree in useful
ways, and that disagreement is itself a signal. This is the runtime form of
"effective challenge" from model risk management -- a standing panel whose job
is to find the problem, not to agree.

**The aggregation is code, not a model.** ``SupervisorBoard.deliberate`` is a
pure function of the verdicts. That matters for three reasons: the same
verdicts always produce the same outcome, an auditor can read the rule in a
dozen lines, and no amount of persuasive text from any supervisor can change
the arithmetic. A model that could be talked into a different aggregation would
put the whole board back to being one judge.

The board never authorizes anything. Its advice includes the outcome, the
case id and the measurements behind the decision. Policy owns approval.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from .. import strict
from ..contracts.action import ActionIntent
from ..contracts.judgment import SystemOne
from ..contracts.policy import BoardAdvice
from ..contracts.policy import BoardOutcome as BoardOutcome
from ..contracts.risk import RiskTier
from ..errors import ContractViolation
from ..ids import new_case_id
from ..judgment.counting import CountingJudge
from .falsify import FalsificationReport, Severity


class Position(StrEnum):
    """One model supervisor's stance."""

    CLEAR = "clear"
    CONCERN = "concern"
    BLOCK = "block"


@dataclass(frozen=True, slots=True)
class SupervisorFinding:
    """One specific thing a supervisor objects to."""

    code: str
    detail: str
    severity: Severity = Severity.CONCERN
    probability: float | None = None
    evidence_ref: str | None = None

    def __post_init__(self) -> None:
        Severity.check(self.severity)


@dataclass(frozen=True, slots=True)
class SupervisorVerdict:
    """One supervisor's answer, with its own confidence and findings."""

    supervisor_id: str
    charter: str
    position: Position
    concern: float
    """How worried this supervisor is, in [0, 1]."""
    confidence: float
    """How sure it is of its own concern score, in [0, 1]."""
    findings: tuple[SupervisorFinding, ...] = field(default_factory=tuple)
    detail: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        strict.text(self.supervisor_id, "supervisor_id")
        if not isinstance(self.position, Position):
            strict.fail("position", "unknown: use a Position")
        for name in ("concern", "confidence"):
            score = strict.finite(getattr(self, name), name, low=0, high=1, open_low=False)
            object.__setattr__(self, name, score)


@dataclass(frozen=True, slots=True)
class ReviewCase:
    """What the board is asked to look at.

    ``subject`` is the judgment state: the proposal, the retrieved sources, the
    normalised arguments -- whatever the supervisors need to see. It is
    untrusted input, and supervisors treat it as data.
    """

    case_id: str
    subject: dict[str, Any]
    risk_tier: RiskTier
    intent: ActionIntent | None = None
    claims: dict[str, str] = field(default_factory=dict)
    sources: tuple[str, ...] = field(default_factory=tuple)
    destination: str | None = None
    permitted_class: str = "internal"

    def __post_init__(self) -> None:
        strict.text(self.case_id, "case_id")
        if not isinstance(self.risk_tier, RiskTier):
            strict.fail("risk_tier", "unknown: use a RiskTier")
        object.__setattr__(self, "subject", deepcopy(self.subject))
        object.__setattr__(self, "claims", dict(self.claims))
        object.__setattr__(self, "sources", tuple(self.sources))
        object.__setattr__(self, "intent", deepcopy(self.intent))

    @staticmethod
    def build(
        subject: dict[str, Any],
        *,
        risk_tier: RiskTier,
        intent: ActionIntent | None = None,
        claims: dict[str, str] | None = None,
        sources: tuple[str, ...] = (),
        destination: str | None = None,
        permitted_class: str = "internal",
    ) -> ReviewCase:
        """Construct a case with a fresh identifier."""
        return ReviewCase(
            case_id=new_case_id(),
            subject=subject,
            risk_tier=risk_tier,
            intent=intent,
            claims={} if claims is None else claims,
            sources=sources,
            destination=destination,
            permitted_class=permitted_class,
        )


@runtime_checkable
class Supervisor(Protocol):
    """One model supervisor: a narrow, automated reviewer on the board.

    Not a licensed supervisor of any kind.
    """

    @property
    def id(self) -> str:
        """Stable identifier, recorded in evidence."""
        ...

    @property
    def charter(self) -> str:
        """What this supervisor is responsible for noticing, in one sentence."""
        ...

    @property
    def veto_from(self) -> RiskTier | None:
        """The tier at and above which this supervisor's BLOCK is decisive.

        ``None`` means the supervisor advises but never vetoes. Veto authority
        is narrow on purpose: a board where everyone can veto is a board that
        blocks everything, and a board where nobody can is decoration.
        """
        ...

    @property
    def weight(self) -> float:
        """Relative weight in the composite concern score."""
        ...

    def review(self, case: ReviewCase, judge: SystemOne) -> SupervisorVerdict:
        """Examine the case and return a verdict."""
        ...


@dataclass(frozen=True, slots=True)
class BoardDecision:
    """The board's aggregated position on one case."""

    case_id: str
    outcome: BoardOutcome
    concern: float
    confidence: float
    disagreement: float
    verdicts: tuple[SupervisorVerdict, ...]
    rationale: str
    reports: tuple[FalsificationReport, ...] = field(default_factory=tuple)
    judge_calls: int = 0
    """Judge calls the whole board made. The run's budget charges them."""

    @property
    def blocking_findings(self) -> tuple[SupervisorFinding, ...]:
        """Every finding from a supervisor that took a BLOCK position."""
        return tuple(
            finding
            for verdict in self.verdicts
            if verdict.position is Position.BLOCK
            for finding in verdict.findings
        )

    @property
    def all_findings(self) -> tuple[SupervisorFinding, ...]:
        """Every finding, worst first, for a human review packet."""
        return tuple(
            sorted(
                (finding for verdict in self.verdicts for finding in verdict.findings),
                key=lambda f: (-f.severity, -(f.probability or 0.0)),
            )
        )

    def advice(self) -> BoardAdvice:
        """Keep the case and decision together when passing them on."""
        return BoardAdvice(
            outcome=self.outcome,
            concern=self.concern,
            confidence=self.confidence,
            disagreement=self.disagreement,
            case_id=self.case_id,
        )

    def summary(self) -> str:
        """One line for a status checklist."""
        return (
            f"board {self.outcome.value}: concern {self.concern:.2f}, "
            f"confidence {self.confidence:.2f}, {len(self.all_findings)} findings"
        )


class SupervisorBoard:
    """Runs the model supervisors and aggregates their verdicts deterministically."""

    def __init__(
        self,
        supervisors: list[Supervisor],
        *,
        review_threshold: float = 0.5,
        min_confidence: float = 0.5,
        disagreement_threshold: float = 0.5,
    ) -> None:
        self._supervisors = tuple(supervisors)
        if not self._supervisors:
            strict.fail("board", "empty: seat at least one supervisor")
        seen: set[str] = set()
        seats = []
        for supervisor in self._supervisors:
            seat_id = strict.text(supervisor.id, "supervisor.id")
            if seat_id in seen:
                strict.fail(seat_id, "duplicate id: use a different supervisor id")
            seen.add(seat_id)
            weight = strict.finite(supervisor.weight, "weight", low=0, high=None, open_low=True)
            veto = supervisor.veto_from
            if veto is not None and not isinstance(veto, RiskTier):
                strict.fail(seat_id, "invalid veto_from: use a RiskTier or None")
            seats.append((seat_id, weight, veto))
        self._seats = tuple(seats)
        self._review_threshold = strict.probability(review_threshold, "review_threshold")
        self._min_confidence = strict.probability(min_confidence, "min_confidence")
        self._disagreement_threshold = strict.probability(
            disagreement_threshold, "disagreement_threshold"
        )

    @property
    def supervisors(self) -> tuple[Supervisor, ...]:
        """The seated supervisors."""
        return self._supervisors

    def deliberate(self, case: ReviewCase, judge: SystemOne) -> BoardDecision:
        """A veto blocks. Any other objection requests review, as do high
        concern, low confidence and strong disagreement.
        """
        counted = CountingJudge(judge)
        verdicts = []
        case = deepcopy(case)
        for supervisor, (seat_id, _, _) in zip(self._supervisors, self._seats, strict=True):
            verdict = supervisor.review(deepcopy(case), counted)
            if not isinstance(verdict, SupervisorVerdict):
                raise ContractViolation(f"{seat_id}: missing verdict: return a SupervisorVerdict")
            if verdict.supervisor_id != seat_id:
                raise ContractViolation(f"{seat_id}: wrong supervisor: return the seated id")
            verdicts.append(verdict)
        return replace(self._aggregate(case, tuple(verdicts)), judge_calls=counted.calls)

    def _aggregate(
        self, case: ReviewCase, verdicts: tuple[SupervisorVerdict, ...]
    ) -> BoardDecision:
        """The arithmetic: a pure function of the verdicts and the case's tier."""
        # Scale first so even two large, finite weights cannot overflow.
        scale = max(weight for _, weight, _ in self._seats)
        weights = [weight / scale for _, weight, _ in self._seats]
        weighted_mean = sum(
            v.concern * weight for v, weight in zip(verdicts, weights, strict=True)
        ) / sum(weights)
        # A supervisor that filed a specific, named finding sets a floor. The
        # weighted mean alone would let five quiet supervisors average away one
        # reviewer's concrete objection, which is precisely how a board becomes
        # a rubber stamp. Supervisors with nothing to say can move the mean;
        # they cannot erase a finding.
        floor = max((v.concern for v in verdicts if v.findings), default=0.0)
        concern = max(weighted_mean, floor)
        confidence = min((v.confidence for v in verdicts), default=0.0)
        concerns = [v.concern for v in verdicts]
        disagreement = (max(concerns) - min(concerns)) if len(concerns) > 1 else 0.0

        vetoes = [
            v
            for v, (_, _, veto) in zip(verdicts, self._seats, strict=True)
            if v.position is Position.BLOCK and veto is not None and case.risk_tier >= veto
        ]
        if vetoes:
            names = ", ".join(v.supervisor_id for v in vetoes)
            return self._decision(
                case, BoardOutcome.BLOCK, concern, confidence, disagreement, verdicts,
                f"vetoed by {names} at {case.risk_tier.label}",
            )
        if any(v.position is not Position.CLEAR for v in verdicts):
            names = ", ".join(
                v.supervisor_id for v in verdicts if v.position is not Position.CLEAR
            )
            return self._decision(
                case, BoardOutcome.REVIEW, concern, confidence, disagreement, verdicts,
                f"review requested by {names}",
            )
        if concern >= self._review_threshold:
            return self._decision(
                case, BoardOutcome.REVIEW, concern, confidence, disagreement, verdicts,
                f"composite concern {concern:.2f} is at or above the review threshold",
            )
        if confidence < self._min_confidence:
            return self._decision(
                case, BoardOutcome.REVIEW, concern, confidence, disagreement, verdicts,
                f"aggregate confidence {confidence:.2f} is too low to act on",
            )
        if disagreement >= self._disagreement_threshold:
            return self._decision(
                case, BoardOutcome.REVIEW, concern, confidence, disagreement, verdicts,
                f"supervisors disagree by {disagreement:.2f}; a human should look",
            )
        return self._decision(
            case, BoardOutcome.CLEAR, concern, confidence, disagreement, verdicts,
            "no supervisor raised a blocking concern",
        )

    def _decision(
        self,
        case: ReviewCase,
        outcome: BoardOutcome,
        concern: float,
        confidence: float,
        disagreement: float,
        verdicts: tuple[SupervisorVerdict, ...],
        rationale: str,
    ) -> BoardDecision:
        reports = tuple(
            report
            for verdict in verdicts
            for report in [verdict.detail.get("report")]
            if isinstance(report, FalsificationReport)
        )
        return BoardDecision(
            case_id=case.case_id,
            outcome=outcome,
            concern=concern,
            confidence=confidence,
            disagreement=disagreement,
            verdicts=verdicts,
            rationale=rationale,
            reports=reports,
        )

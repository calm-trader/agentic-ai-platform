"""Policy decisions: the platform's answer to "may this happen?".

A policy decision is produced by deterministic code from trusted state. It is
never produced by a language model, and no model output can create, widen or
substitute one. The judgment plane may *inform* a decision by supplying typed
signals (a proposed risk tier, an injection probability), but the decision
itself -- the effect, the obligations and the reason code -- comes from the
policy engine.

Decisions are tiered, because a single monolithic "sub-100ms policy engine" is
the wrong abstraction: cheap deterministic authorization is always enforced,
and expensive contextual analysis runs only where risk requires it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import IntEnum, StrEnum

from .. import strict
from ..errors import PublicCode as PublicCode
from .delegation import Constraints
from .facts import Fact, FactCondition
from .risk import RiskTier


class Effect(StrEnum):
    """What the policy engine decided.

    ``REVIEW`` is a first-class outcome, not a soft deny: it routes to the
    human decision service with an evidence packet. Nothing here can express
    "probably fine" -- an unresolved decision is ``DENY``.
    """

    ALLOW = "allow"
    DENY = "deny"
    REVIEW = "review"


class DecisionTier(IntEnum):
    """How deep the evaluation had to go before it could answer.

    Recorded on every decision so that the platform can measure how often the
    expensive paths run, and so an auditor can see which checks actually ran
    for a given action rather than which checks exist.
    """

    L0_LOCAL_INVARIANT = 0
    """Token validity, capability presence, hard deny, action shape, tenant."""

    L1_CACHED_AUTHORIZATION = 1
    """ABAC/RBAC, purpose, data class, resource scope, obligations."""

    L2_TRANSACTIONAL_RISK = 2
    """Amount, destination, egress, anomaly, velocity, privilege expansion."""

    L3_EXCEPTIONAL = 3
    """Irreversible, high-loss, regulatory or novel. Never times out into allow."""


class Obligation(StrEnum):
    """Something that must be done for an ALLOW to stand.

    Obligations are how policy says "yes, but". The guard maps each one to code
    that enforces it and refuses any it has no code for. A test runs each
    obligation alone and proves it changes what happens, because in 0.1 one of
    them was accepted and did nothing.
    """

    REQUIRE_HUMAN_APPROVAL = "require_human_approval"
    REQUIRE_DUAL_CONTROL = "require_dual_control"
    REQUIRE_STEP_UP_AUTH = "require_step_up_auth"
    REQUIRE_ATTESTED_WORKLOAD = "require_attested_workload"
    REQUIRE_IDEMPOTENCY_KEY = "require_idempotency_key"
    REQUIRE_COMPENSATION_DECLARED = "require_compensation_declared"
    VERIFY_AFTER_EXECUTE = "verify_after_execute"
    EMIT_ENHANCED_EVIDENCE = "emit_enhanced_evidence"
    REDACT_PROTECTED_FIELDS = "redact_protected_fields"
    """Labelled output values are replaced by tokens or withheld before the caller sees them."""
    REQUIRE_SEPARATION_OF_DUTIES = "require_separation_of_duties"
    """The requester must not have performed a conflicting capability on this resource."""
    RECORD_DISCLOSURE = "record_disclosure"
    """Write a disclosure entry indexed by the person the data is about."""
    RETAIN_AS_RECORD = "retain_as_record"
    """Keep the evidence under the retention class the policy named."""


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    """The policy engine's answer for one action digest.

    Nothing outside the guard can hand one of these in: the guard has no method
    that accepts a decision. In 0.1 it did, and a hand-made ALLOW executed.
    """

    decision_id: str
    action_digest: str
    effect: Effect
    risk_tier: RiskTier
    reason_code: str
    """The exact reason. Restricted evidence only, unless ``disclose_reason``."""
    policy_version: str
    tier_reached: DecisionTier
    decided_at: datetime
    complete: bool
    board: BoardAdvice | None
    conditions: tuple[FactCondition, ...]
    public_code: PublicCode = PublicCode.NOT_PERMITTED
    disclose_reason: bool = False
    obligations: frozenset[Obligation] = field(default_factory=frozenset)
    constraints: Constraints = field(default_factory=Constraints)
    explanation: str = ""
    signals: Mapping[str, float] = field(default_factory=dict)
    """What judgment models said. They can only have tightened this decision."""
    facts: tuple[Fact, ...] = ()
    """What systems of record said, with their references."""
    waived_facts: frozenset[str] = frozenset()
    """Facts a declared emergency skipped. Skipping a fact opens a review at start."""
    matched_rules: tuple[str, ...] = ()
    permitted_fields: frozenset[str] = frozenset()
    """Fields the request and all matching rules permit."""
    retention_class: str | None = None
    waiver: str | None = None
    waiver_ends_at: datetime | None = None

    def __post_init__(self) -> None:
        strict.boolean(self.complete, "complete")

    @property
    def effective(self) -> Effective:
        """The terms of this decision, including the checks actually selected."""
        return Effective(
            fields=self.permitted_fields, conditions=self.conditions, waived=self.waived_facts,
            obligations=self.obligations, retention_class=self.retention_class,
        )

    @property
    def allows_execution(self) -> bool:
        """Whether execution may proceed once obligations are discharged."""
        return self.complete and self.effect is Effect.ALLOW


class BoardOutcome(StrEnum):
    CLEAR = "clear"
    REVIEW = "review"
    BLOCK = "block"


@dataclass(frozen=True, slots=True, kw_only=True)
class BoardAdvice:
    outcome: BoardOutcome
    concern: float
    confidence: float
    disagreement: float
    case_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.outcome, BoardOutcome):
            strict.fail("outcome", "invalid advice: use BoardOutcome")
        strict.text(self.case_id, "case_id")
        for name in ("concern", "confidence", "disagreement"):
            score = strict.finite(getattr(self, name), name, low=0, high=1, open_low=False)
            object.__setattr__(self, name, score)


@dataclass(frozen=True, slots=True, kw_only=True)
class Effective:
    """The same fields and duties for fact requests, approval and execution."""

    fields: frozenset[str]
    conditions: tuple[FactCondition, ...]
    waived: frozenset[str]
    obligations: frozenset[Obligation]
    retention_class: str | None

    def __post_init__(self) -> None:
        strict.members(self.fields, "fields", strict.text, kind=frozenset, empty=True)
        strict.members(self.waived, "waived", strict.text, kind=frozenset, empty=True)
        if self.retention_class is not None:
            strict.text(self.retention_class, "retention_class")
        if type(self.conditions) is not tuple:
            strict.fail("conditions", "invalid facts: give a tuple of FactCondition")
        for condition in self.conditions:
            if type(condition) is not FactCondition:
                strict.fail("conditions", "invalid fact: give a FactCondition")
            strict.name(condition.name, "conditions")
            if condition.max_age is not None:
                strict.duration(condition.max_age, "max_age")
        if type(self.obligations) is not frozenset or not all(
            isinstance(item, Obligation) for item in self.obligations
        ):
            strict.fail("obligations", "invalid duties: give a frozenset of Obligation")

"""Signed, attenuating delegation.

This module holds the single most important invariant in the platform:

    Delegation can only attenuate. A child may receive equal or narrower
    rights than its parent, never broader.

It is enforced structurally rather than by review. ``Delegation.attenuate()``
is the only way to derive a child, and it raises ``AttenuationViolation``
before a widened envelope exists to be signed. There is no code path that
produces a signed envelope holding rights its parent did not hold, so an agent
that is fully compromised still cannot mint itself authority: the worst it can
do is spend the authority it was already given.

The envelope body is what gets signed and hashed. Signatures live outside it in
``SignedDelegation`` so that the body digest is stable and can serve as the
``parent_hash`` of the next link in the chain.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Final

from .. import strict
from ..canonical import digest, utc
from ..errors import AttenuationViolation, ContractViolation
from .identity import Identity, Principal, WorkloadIdentity, same_subject
from .purpose import PurposeRegistry
from .risk import RiskTier

_NONE_WHEN_SILENT: Final = frozenset({"destinations", "resources", "data_classes"})
"""Where an envelope that says nothing holds nothing it could hand on."""


@dataclass(frozen=True, slots=True)
class Constraints:
    """Resource, amount and destination bounds carried by a delegation.

    Each dimension is either ``None`` (this envelope does not narrow it) or a
    bound. Attenuation compares dimension by dimension; see :meth:`narrows`.
    """

    max_amount: Decimal | None = None
    currencies: frozenset[str] | None = None
    destinations: frozenset[str] | None = None
    resources: frozenset[str] | None = None
    data_classes: frozenset[str] | None = None
    max_risk_tier: RiskTier | None = None

    def __post_init__(self) -> None:
        for name in ("currencies", "destinations", "resources", "data_classes"):
            bound = getattr(self, name)
            if bound is not None:
                ids = strict.members(bound, name, strict.text, kind=frozenset, empty=True)
                object.__setattr__(self, name, ids)
        if self.max_amount is not None:
            object.__setattr__(self, "max_amount", strict.amount(self.max_amount, "max_amount"))
        if self.max_risk_tier is not None and not isinstance(self.max_risk_tier, RiskTier):
            strict.fail("max_risk_tier", "invalid tier: use RiskTier")
        if self.currencies is not None:
            units = frozenset(map(Identity.currency, self.currencies))
            object.__setattr__(self, "currencies", units)

    def narrows(self, parent: Constraints) -> bool:
        """Whether ``self`` is at least as restrictive as ``parent``.

        A parent that names no destination, resource or data class holds none that it could
        hand on: retrieval and the policy read its silence as "none" or as a
        low cap. So a child that names one asks for more, and is refused.
        """
        if parent.max_amount is not None and (
            self.max_amount is None or self.max_amount > parent.max_amount
        ):
            return False
        if parent.max_risk_tier is not None and (
            self.max_risk_tier is None or self.max_risk_tier > parent.max_risk_tier
        ):
            return False
        for name in ("currencies", "destinations", "resources", "data_classes"):
            parent_set: frozenset[str] | None = getattr(parent, name)
            child_set: frozenset[str] | None = getattr(self, name)
            if parent_set is None:
                if name in _NONE_WHEN_SILENT and child_set:
                    return False
                continue
            if child_set is None or not child_set <= parent_set:
                return False
        return True

    def meet(self, other: Constraints) -> Constraints:
        """What is left of ``self``, the wider side, when ``other`` is asked for.

        ``None`` on ``other`` changes nothing. ``None`` on ``self`` is "no bound" for an
        amount, a tier or a currency. For destinations, resources and data classes it is
        "none", as in ``narrows``, so asking for one there gives the empty set.
        """
        def tighter_set(
            a: frozenset[str] | None, b: frozenset[str] | None, *, silent_is_none: bool = True
        ) -> frozenset[str] | None:
            if a is None:
                if silent_is_none and b is not None:
                    return frozenset()
                return b
            if b is None:
                return a
            return a & b

        amounts = [v for v in (self.max_amount, other.max_amount) if v is not None]
        tiers = [v for v in (self.max_risk_tier, other.max_risk_tier) if v is not None]
        return Constraints(
            max_amount=min(amounts) if amounts else None,
            currencies=tighter_set(
                self.currencies, other.currencies, silent_is_none=False
            ),
            destinations=tighter_set(self.destinations, other.destinations),
            resources=tighter_set(self.resources, other.resources),
            data_classes=tighter_set(self.data_classes, other.data_classes),
            max_risk_tier=min(tiers) if tiers else None,
        )

    def under(self, registered: Constraints) -> Constraints:
        """These bounds together with those a capability is registered with.

        An envelope that names no destination may use the ones the capability has.
        """
        if self.destinations is None:
            return replace(self, destinations=registered.destinations).meet(registered)
        return self.meet(registered)

    def permits_amount(self, amount: Decimal | None) -> bool:
        """Whether ``amount`` is within the declared bound."""
        if amount is None:
            return True
        if self.max_amount is None:
            return True
        return amount <= self.max_amount

    def permits(self, dimension: str, value: str | None) -> bool:
        """Whether ``value`` is inside the allowlist for ``dimension``."""
        allowed: frozenset[str] | None = getattr(self, dimension)
        if allowed is None:
            return True
        if value is None:
            # A constrained dimension with no value supplied is ambiguous, and
            # authorization uncertainty fails closed.
            return False
        return value in allowed


MAX_REVIEW_DELAY: Final = timedelta(days=7)
"""The latest an emergency may be reviewed. Skipped checks are paid for with this review.
After a week people no longer know what they saw, and a misuse has had a week to repeat."""


@dataclass(frozen=True, slots=True)
class BreakGlass:
    """A declared emergency.

    Set only when a person starts a run, never by narrowing and never by a model.
    It can skip facts a rule names as waivable. A deny rule still holds.
    Review opens at start only when at least one fact is waived.
    """

    reason: str
    declared_by: str
    review_by: datetime
    """When someone must have looked at it. At most ``MAX_REVIEW_DELAY`` after the run starts."""

    def __post_init__(self) -> None:
        if not self.reason.strip():
            raise ContractViolation("an emergency must state its reason")


@dataclass(frozen=True, slots=True)
class Delegation:
    """The signed body of a delegation envelope.

    Every field here is set by the platform from trusted inputs. None of them
    are ever populated from model output, retrieved documents or tool results.
    """

    delegation_id: str
    principal: Principal
    workload: WorkloadIdentity
    tenant: str
    domain: str
    run_id: str
    capabilities: frozenset[str]
    purpose: str
    constraints: Constraints
    audience: str
    nonce: str
    issued_at: datetime
    expires_at: datetime
    policy_context_hash: str
    agent_version: str = "unknown"
    workflow_id: str | None = None
    workflow_version: str | None = None
    parent_hash: str | None = None
    depth: int = 0
    idempotency_key: str | None = None
    labels: frozenset[str] = field(default_factory=frozenset)
    subject: str | None = None
    """The one patient, customer or claimant this run is about, when it is about one.
    An action that names anyone else is refused."""
    break_glass: BreakGlass | None = None
    root_owner: str = ""
    """A child keeps the signed scope of its root, even when its own is narrower."""

    @property
    def owner(self) -> str:
        if self.depth:
            return self.root_owner
        scope = digest([self.capabilities, self.constraints])
        return digest(Identity.owner(self.audience, self.tenant, self.principal.id,
                                     self.subject, self.purpose, scope))

    def __post_init__(self) -> None:
        if utc(self.expires_at) <= utc(self.issued_at):
            raise ContractViolation("delegation expires before it is issued")
        for key in ("tenant", "audience", "agent_version"):
            object.__setattr__(self, key, strict.identifier(getattr(self, key), key))
        if self.principal.tenant != self.tenant:
            raise ContractViolation("delegation tenant does not match the principal's tenant")
        for name in ("roles", "entitlements"):
            values = getattr(self.principal, name)
            strict.members(values, name, strict.text, kind=frozenset, empty=True)
        strict.members(self.labels, "labels", strict.text, kind=frozenset, empty=True)
        strict.members(self.capabilities, "capabilities", strict.text, kind=frozenset, empty=True)
        if not isinstance(self.constraints, Constraints):
            strict.fail("constraints", "invalid bounds: use Constraints")
        if not self.capabilities:
            raise ContractViolation("a delegation with no capabilities grants nothing; refuse it")
        if not self.purpose:
            raise ContractViolation("purpose-of-use is mandatory")
        if self.break_glass and self.break_glass.declared_by != self.principal.id:
            raise ContractViolation("an emergency must be declared by the run's own principal")

    @property
    def body_digest(self) -> str:
        """The digest that is signed and that the next link chains onto."""
        return digest(self)

    def is_live(self, *, now: datetime | None = None, leeway: timedelta = timedelta(0)) -> bool:
        """Whether the envelope is inside its validity window."""
        moment = utc(now) if now is not None else datetime.now(UTC)
        return utc(self.issued_at) - moment <= leeway and moment - utc(self.expires_at) < leeway

    def attenuate(
        self,
        *,
        capabilities: frozenset[str] | None = None,
        constraints: Constraints | None = None,
        purpose: str | None = None,
        purposes: PurposeRegistry | None = None,
        subject: str | None = None,
        expires_at: datetime | None = None,
        delegation_id: str,
        nonce: str,
        now: datetime | None = None,
        idempotency_key: str | None = None,
    ) -> Delegation:
        """Derive an equal or narrower child delegation.

        Refuses every widening: extra capabilities, looser constraints, a later
        expiry, a purpose that is not underneath the parent's, or a different
        subject. A parent about nobody has only children about nobody: whom a run is about
        is decided where it begins. A child asked for before its parent starts begins with
        the parent.
        Audience and workload cannot be changed at all; 0.1 allowed both, and let a child
        take any purpose it liked.
        """
        # Clocks differ. A child that counts from before its parent would be good while the
        # parent is not.
        moment = max(utc(now) if now is not None else datetime.now(UTC), utc(self.issued_at))

        child_capabilities = self.capabilities if capabilities is None else capabilities
        strict.members(child_capabilities, "capabilities", strict.text, kind=frozenset, empty=True)
        if not child_capabilities <= self.capabilities:
            missing = ", ".join(map(repr, sorted(child_capabilities - self.capabilities)))
            raise AttenuationViolation(
                f"delegation: the parent does not hold {missing} and no policy was asked: "
                f"if needed, add {missing} to capabilities= in Platform.begin and each "
                "parent run.spawn"
            )

        child_constraints = self.constraints if constraints is None else constraints
        if not child_constraints.narrows(self.constraints):
            raise AttenuationViolation(
                "child delegation constraints are broader than the parent's"
            )

        child_purpose = self.purpose if purpose is None else purpose
        if child_purpose != self.purpose and (
            purposes is None or not purposes.may_narrow(self.purpose, child_purpose)
        ):
            raise AttenuationViolation(
                f"purpose {child_purpose!r} is not a narrowing of {self.purpose!r}"
            )
        if subject is not None and not same_subject(self.subject, subject):
            raise AttenuationViolation("child delegation names a different subject")

        child_expiry = utc(self.expires_at if expires_at is None else expires_at)
        if child_expiry > utc(self.expires_at):
            raise AttenuationViolation("child delegation outlives its parent")
        if child_expiry <= moment:
            raise AttenuationViolation("child delegation would already be expired")

        return replace(
            self,
            delegation_id=delegation_id,
            capabilities=child_capabilities,
            constraints=child_constraints,
            purpose=child_purpose,
            nonce=nonce,
            issued_at=moment,
            expires_at=child_expiry,
            parent_hash=self.body_digest,
            depth=self.depth + 1,
            root_owner=self.owner,
            idempotency_key=idempotency_key,
        )


@dataclass(frozen=True, slots=True)
class SignedDelegation:
    """A delegation body plus the signature that makes it presentable.

    The signature is deliberately not part of the body: the body digest must
    stay stable so it can be the ``parent_hash`` of the next link and so the
    same body signed by a rotated key still chains identically.
    """

    body: Delegation
    signature: str
    key_id: str
    algorithm: str

    @property
    def body_digest(self) -> str:
        """Convenience accessor for the signed body's digest."""
        return self.body.body_digest

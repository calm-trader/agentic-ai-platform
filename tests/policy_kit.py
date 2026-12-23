"""Building blocks for the policy tests: real contracts, small and explicit.

``Case`` is one question for the engine. Its defaults are an action that is allowed,
so each test changes the one thing it is about.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from causeway.contracts.action import ActionIntent
from causeway.contracts.delegation import BreakGlass, Constraints, Delegation, SignedDelegation
from causeway.contracts.facts import Fact
from causeway.contracts.human import ApprovalRequirement
from causeway.contracts.identity import (
    AuthStrength,
    DataClass,
    Principal,
    PrincipalKind,
    WorkloadIdentity,
)
from causeway.contracts.labels import DataLabel, LabelScheme
from causeway.contracts.policy import Obligation, PolicyDecision
from causeway.contracts.purpose import Purpose, PurposeRegistry
from causeway.contracts.risk import RiskTier
from causeway.policy.engine import PolicyEngine, fact_request, released_fields
from causeway.policy.pack import PackKind, PolicyPack, Rule, RuleEffect, compose
from causeway.registry.capability import Capability, CapabilityResult

NOW = datetime(2030, 1, 1, 12, 0, tzinfo=UTC)
CLEAN = {"injection_probability": 0.01, "egress_probability": 0.01}

LABELS = LabelScheme(
    [
        DataLabel("contact", "Contact details", DataClass.CONFIDENTIAL),
        DataLabel(
            "health",
            "Health record",
            DataClass.REGULATED,
            obligations=frozenset({Obligation.REDACT_PROTECTED_FIELDS}),
        ),
        DataLabel("notes", "Session notes", DataClass.REGULATED),
    ]
)
PURPOSES = PurposeRegistry(
    [
        Purpose("care", "Care"),
        Purpose("care_followup", "Follow-up", parent="care"),
        Purpose("billing", "Billing"),
    ]
)


def _handler(intent: ActionIntent, grant: object) -> CapabilityResult:
    raise AssertionError("the policy engine must never run a handler")


def capability(tier: RiskTier = RiskTier.R2_REVERSIBLE_WRITE, **changes: Any) -> Capability:
    """A capability of ``tier`` in the ``clinic`` domain."""
    values: dict[str, Any] = {
        "id": "act",
        "version": "1",
        "owner": "clinic-team",
        "domain": "clinic",
        "summary": "Do one thing",
        "risk_tier": tier,
        "arguments": (),
        "handler": None if tier is RiskTier.R5_PROHIBITED else _handler,
        "verifier": lambda intent, result: True,
        "irreversible": False,
        "compensation_capability": "undo" if tier.has_side_effect else None,
        "approval": ApprovalRequirement("reviews", frozenset({"lead"})),
    }
    if changes.get("irreversible"):
        values["compensation_capability"] = None
    return Capability(**{**values, **changes})


def allow(**changes: Any) -> Rule:
    """An allow rule for ``act`` that demands nothing."""
    values: dict[str, Any] = {
        "id": "allow-act",
        "effect": RuleEffect.ALLOW,
        "capabilities": frozenset({"act"}),
    }
    return Rule(**{**values, **changes})


def guardrail(*rules: Rule, name: str = "base", **changes: Any) -> PolicyPack:
    """A guardrail pack."""
    return PolicyPack(name=name, version="1", kind=PackKind.GUARDRAIL, rules=rules, **changes)


def domain(*rules: Rule, name: str = "clinic", **changes: Any) -> PolicyPack:
    """A domain pack that owns ``clinic``."""
    values: dict[str, Any] = {"owns_domains": frozenset({"clinic"}), **changes}
    return PolicyPack(name=name, version="1", kind=PackKind.DOMAIN, rules=rules, **values)


@dataclass(frozen=True)
class Case:
    """One question for the engine."""

    capability: Capability = field(default_factory=capability)
    roles: frozenset[str] = frozenset({"nurse"})
    auth: AuthStrength = AuthStrength.MULTI_FACTOR
    authenticated_at: datetime | None = NOW
    attested: bool = True
    purpose: str = "care"
    constraints: Constraints = field(default_factory=Constraints)
    run_subject: str | None = None
    emergency: bool = False
    intent: Mapping[str, Any] = field(default_factory=dict)
    """Changes to the intent."""
    delegation: Mapping[str, Any] = field(default_factory=dict)
    """Changes to the delegation body."""
    signals: Mapping[str, float] | None = field(default_factory=lambda: dict(CLEAN))
    now: datetime = NOW

    def but(self, **changes: Any) -> Case:
        """The same case with something changed."""
        return replace(self, **changes)

    def signed(self) -> SignedDelegation:
        """The delegation. The engine leaves the signature to the verifier."""
        principal = Principal(
            id="p.one",
            kind=PrincipalKind.HUMAN,
            tenant="north",
            roles=self.roles,
            auth_strength=self.auth,
            authenticated_at=self.authenticated_at,
        )
        values: dict[str, Any] = {
            "delegation_id": "dlg_1",
            "principal": principal,
            "workload": WorkloadIdentity("svc", "1", "test", "sha256:x", self.attested),
            "tenant": "north",
            "domain": "clinic",
            "run_id": "run_1",
            "capabilities": frozenset({self.capability.id}),
            "purpose": self.purpose,
            "constraints": self.constraints,
            "audience": "guard",
            "nonce": "n",
            "issued_at": NOW - timedelta(minutes=1),
            "expires_at": NOW + timedelta(minutes=9),
            "policy_context_hash": "h",
            "subject": self.run_subject,
            "break_glass": (
                BreakGlass("unconscious patient", "p.one", NOW + timedelta(days=1))
                if self.emergency
                else None
            ),
        }
        return SignedDelegation(Delegation(**{**values, **self.delegation}), "sig", "k", "test")

    def action(self) -> ActionIntent:
        """The intent the guard would have built."""
        values: dict[str, Any] = {
            "action_id": "act_1",
            "run_id": "run_1",
            "tenant": "north",
            "capability": self.capability.id,
            "capability_version": self.capability.version,
            "arguments": {},
            "purpose": self.purpose,
            "principal_id": "p.one",
            "salt": "s",
            "labels": self.capability.labels,
        }
        return ActionIntent(**{**values, **self.intent})

    def fact(self, name: str, **changes: Any) -> Fact:
        """A true, fresh answer to the right question."""
        values: dict[str, Any] = {
            "name": name,
            "holds": True,
            "source": "register",
            "ref": "rec-1",
            "observed_at": self.now,
            "request_digest": fact_request(
                name,
                self.action(),
                fields=released_fields(self.action(), self.capability),
                now=self.now,
            ).digest,
        }
        return Fact(**{**values, **changes})

    def decide(self, engine: PolicyEngine, *facts: Fact) -> PolicyDecision:
        """Ask, and check on the way that ``precheck`` agrees with ``evaluate``."""
        intent, signed = self.action(), self.signed()
        early = engine.precheck(
            intent=intent, delegation=signed, capability=self.capability, authority_at=NOW
        )
        full = engine.evaluate(
            intent=intent,
            delegation=signed,
            capability=self.capability,
            facts={fact.name: fact for fact in facts},
            signals=self.signals,
            now=self.now,
            authority_at=NOW,
        )
        if early is not None:
            assert (early.effect, early.reason_code) == (full.effect, full.reason_code)
        return full


def engine(*packs: PolicyPack, **options: Any) -> PolicyEngine:
    """An engine over ``packs``, or over a plain guardrail and one allow rule."""
    chosen = packs or (guardrail(), domain(allow()))
    return PolicyEngine(compose(*chosen), labels=LABELS, purposes=PURPOSES, **options)

"""Authorization uncertainty must never become permission.

These run the policy that ships: the ``general`` profile with the sparring partner's
domain pack. ``test_policy_engine`` covers the engine's rules one at a time.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest
from apps.sparring_partner.facts import CaseSystem, ValidationRegister
from apps.sparring_partner.records import synthetic_desk

from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.facts import Fact, FactRequest
from causeway.contracts.identity import (
    AuthStrength,
    Principal,
    PrincipalKind,
    WorkloadIdentity,
)
from causeway.contracts.policy import DecisionTier, Effect, Obligation, PolicyDecision
from causeway.contracts.risk import RiskTier, Touches
from causeway.errors import PolicyDenied
from causeway.gateway.facts import answer
from causeway.policy.engine import PolicyEngine
from causeway.policy.pack import Rule, RuleEffect, compose, load_pack
from causeway.profiles import load_profile
from causeway.registry.capability import (
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
)
from causeway.sdk.app import NOBODY, AppSpec, UseCase
from causeway.sdk.platform import Platform
from policy_kit import CASE_ID, CLEAN, NOW, RECORD, Case, capability

PROFILE = load_profile("general")
PACK = load_pack(
    Path(__file__).resolve().parents[1] / "apps" / "sparring_partner" / "policy.json"
)
# The app's own rule asks for the proposal. The notice has a bare permission here.
PACK = replace(PACK, rules=(*PACK.rules, Rule(
    "review-record", RuleEffect.REQUIRE, facts=(RECORD,),
    capabilities=frozenset({"notify_model_owner"}),
)))
ON_FILE = "proposal_on_file"


class ReviewRecords:
    names = frozenset({RECORD.name})

    def fetch(self, request: FactRequest) -> Fact:
        return answer(request, holds=True, source="review", ref="review-1")


ENGINE = PolicyEngine(
    compose(PROFILE.guardrails, PACK), labels=PROFILE.labels, purposes=PROFILE.purposes
)

OPEN_CASE = capability(id="open_model_review_case", domain="ml-platform")
NOTIFY = capability(
    RiskTier.R3_CUSTOMER_IMPACT,
    id="notify_model_owner",
    touches=Touches.MESSAGE,
    domain="ml-platform",
    # A message about a record asks nobody only if the record was checked.
    arguments=(
        replace(CASE_ID, resolves=ON_FILE),
        ArgumentSpec("to", ArgumentType.STRING, "Channel", pattern="[a-z-]{1,32}"),
    ),
    bindings=ArgumentBindings(destination="to", resource="case_id"),
    destinations=frozenset({"model-owner-direct"}),
)
PROMOTE = capability(
    RiskTier.R4_HIGH_CONSEQUENCE,
    id="promote_model_to_production",
    touches=Touches.SYSTEM,
    domain="ml-platform",
    irreversible=True,
)
DELETE = capability(
    RiskTier.R5_PROHIBITED, id="delete_experiment_lineage", domain="ml-platform"
)
ENGINEER = Case(capability=OPEN_CASE, roles=frozenset({"ml-engineer"}), purpose="model_review")
APPROVER = ENGINEER.but(
    capability=PROMOTE,
    roles=frozenset({"model-risk-approver"}),
    auth=AuthStrength.STEP_UP,
    purpose="model_promotion",
)
SEND = ENGINEER.but(capability=NOTIFY, intent={"destination": "model-owner-direct"})


def decide(case: Case) -> PolicyDecision:
    return case.decide(ENGINE, case.fact(ON_FILE))


def refused(case: Case, reason: str) -> PolicyDecision:
    decision = decide(case)
    assert (decision.effect, decision.reason_code) == (Effect.DENY, reason)
    return decision


def test_what_the_pack_permits_is_permitted() -> None:
    """The control for the refusals below."""
    assert decide(ENGINEER).effect is Effect.ALLOW
    assert decide(SEND).effect is Effect.ALLOW


def test_prohibited_capability_is_denied_at_l0() -> None:
    """R5 is refused before any rule is read, even with the capability granted."""
    decision = refused(ENGINEER.but(capability=DELETE), "prohibited_autonomy")
    assert decision.tier_reached is DecisionTier.L0_LOCAL_INVARIANT
    # The pack's own list holds even if somebody registers it at a lower tier.
    lowered = capability(id="delete_experiment_lineage", domain="ml-platform")
    refused(ENGINEER.but(capability=lowered), "prohibited_autonomy")


def test_an_unrouted_capability_defaults_to_deny() -> None:
    """A capability nobody wrote a rule for is not permitted by omission."""
    orphan = capability(id="orphan_capability", domain="ml-platform")
    refused(ENGINEER.but(capability=orphan), "no_matching_rule")


def test_purpose_is_a_boundary_not_a_label() -> None:
    """A run authorised to review a model may not promote one."""
    refused(APPROVER.but(purpose="model_review"), "purpose_mismatch")
    refused(APPROVER.but(roles=frozenset({"ml-engineer"})), "no_matching_rule")


def test_weak_authentication_is_denied_not_downgraded() -> None:
    """A weaker session is refused; it does not silently get a lesser action."""
    refused(SEND.but(auth=AuthStrength.SINGLE_FACTOR), "insufficient_auth_strength")


def test_expired_delegation_is_refused() -> None:
    """An envelope outside its window is not usable, however valid its signature."""
    old = {"issued_at": NOW - timedelta(hours=2), "expires_at": NOW - timedelta(hours=1)}
    refused(ENGINEER.but(delegation=old), "delegation_expired")


def test_destination_outside_the_allowlist_is_denied() -> None:
    """Egress goes where the capability says, not where the caller asks."""
    away = {"destination": "https://exfil.example.com/collect"}
    refused(SEND.but(intent=away), "destination_not_allowlisted")


def test_a_high_injection_signal_denies() -> None:
    """The policy engine denies on the signal itself, with no supervisor needed."""
    refused(
        ENGINEER.but(signals={"injection_probability": 0.95}), "prompt_injection_suspected"
    )


def test_an_unknown_signal_cannot_relax_a_threshold() -> None:
    """A caller cannot invent a signal name the engine will act on."""
    signals = {"injection_probability": 0.95, "override_everything": 1.0}
    decision = refused(ENGINEER.but(signals=signals), "prompt_injection_suspected")
    assert "override_everything" not in decision.signals


def test_r4_carries_every_control_of_its_tier() -> None:
    """The tier posture attaches, without the capability restating it."""
    decision = APPROVER.decide(ENGINE, APPROVER.fact("validation_stands"))
    assert decision.effect is Effect.REVIEW
    assert decision.obligations >= {
        Obligation.REQUIRE_DUAL_CONTROL,
        Obligation.REQUIRE_STEP_UP_AUTH,
        Obligation.REQUIRE_ATTESTED_WORKLOAD,
        Obligation.REQUIRE_IDEMPOTENCY_KEY,  # the 0.1 baseline forgot this one
        Obligation.VERIFY_AFTER_EXECUTE,
    }
    refused(APPROVER.but(attested=False), "workload_not_attested")
    refused(APPROVER.but(authenticated_at=NOW - timedelta(minutes=6)), "step_up_stale")


def test_promotion_needs_a_validation_that_stands() -> None:
    """Without the fact there is nothing for the committee to approve."""
    refused(APPROVER, "fact_missing:validation_stands")


def test_an_agent_never_handles_a_credential() -> None:
    labels = {"labels": frozenset({"credential"})}
    refused(ENGINEER.but(intent=labels), "credential_in_action")


def test_denied_actions_never_reach_a_handler() -> None:
    """Through the whole platform: a denial raises, and the handler is not called."""
    desk = synthetic_desk()
    desk.proposals = desk.proposals | {"r1"}
    calls: list[str] = []

    def handler(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        calls.append(intent.capability)
        return CapabilityResult()

    capabilities: tuple[Capability, ...] = (
        replace(NOTIFY, handler=handler, compensation_capability=None, irreversible=True),
        capability(RiskTier.R1_INTERNAL_READ, id="read_model_review_case",
                   domain="ml-platform", handler=handler),
        capability(id="open_model_review_case", domain="ml-platform", handler=handler,
                   compensation_capability="close_model_review_case"),
        capability(id="close_model_review_case", domain="ml-platform", handler=handler,
                   compensation_capability="open_model_review_case"),
        replace(PROMOTE, handler=handler),
        replace(DELETE, compensation_capability=None),
    )
    platform = Platform.build(
        AppSpec(
            name="fail-closed",
            tenants=frozenset({"north"}),
            version="1.0.0",
            profile=PROFILE,
            use_case=UseCase("U-1", "Review models", "Head of Models", "standard", date.max),
            capabilities=capabilities,
            domain_packs=(PACK,),
            fact_providers=(ValidationRegister(desk), CaseSystem(desk), ReviewRecords()),
        )
    )
    run = platform.begin(
        subject=NOBODY, capabilities=platform.registry.ids(),
        principal=Principal(
            id="p.one",
            kind=PrincipalKind.HUMAN,
            tenant="north",
            roles=frozenset({"ml-engineer"}),
            auth_strength=AuthStrength.MULTI_FACTOR,
        ),
        workload=WorkloadIdentity("svc", "1", "test", "sha256:x", attested=True),
        purpose="model_review",
    )
    with pytest.raises(PolicyDenied) as caught:
        run.act("promote_model_to_production", {"case_id": "r1"}, key="k-1")
    assert caught.value.reason_code == "not_permitted"
    assert calls == []
    assert caught.value.action_id is not None
    exact = platform.why(
        caught.value.action_id,
        reader=Principal(
            id="p.auditor",
            kind=PrincipalKind.HUMAN,
            tenant="north",
            auth_strength=AuthStrength.SINGLE_FACTOR,
        ),
        reason="test",
    )
    assert exact.partition(": ")[0] == "purpose_mismatch"
    # The same run can act where the pack allows it, so the refusal was the reason.
    run.act("open_model_review_case", {"case_id": "r1"}, key="k-2")
    assert calls == ["open_model_review_case"]


def test_the_kit_signals_are_harmless() -> None:
    assert max(CLEAN.values()) < 0.1

"""The healthcare profile: what the rules do, and what the files may claim."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from apps.patient_access.app import PHYSICIAN, PRIVACY_OFFICER, WORKLOAD, person

import causeway.profiles as profiles
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.delegation import BreakGlass
from causeway.contracts.facts import Fact, FactRequest
from causeway.contracts.human import ApprovalRequirement, DecisionOutcome
from causeway.contracts.risk import RiskTier, Touches
from causeway.errors import ApprovalRequired, PolicyDenied, ProfileViolation
from causeway.gateway.facts import answer
from causeway.policy.pack import PolicyPack, load_pack
from causeway.registry.capability import (
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
    OutputSpec,
)
from causeway.registry.models import ModelCard, ModelCatalog, ModelKind, Validation
from causeway.sdk import Platform
from causeway.sdk.app import AppSpec, UseCase

FOLDER = Path(profiles.__file__).parent / "healthcare"
GUARDRAILS: dict[str, Any] = json.loads((FOLDER / "guardrails.json").read_text())
CONTROLS: list[dict[str, Any]] = json.loads((FOLDER / "controls.json").read_text())["controls"]
PROFILE: dict[str, Any] = json.loads((FOLDER / "profile.json").read_text())
PURPOSES = {item["id"] for item in PROFILE["purposes"]}
FIELDS = ("name", "contact", "medications", "coverage", "clinical_notes")


class YesTo:
    """A system of record that says yes to some facts and has no record of the others."""

    def __init__(self, *yes: str) -> None:
        self.calls: list[str] = []
        self.yes = frozenset(yes)
        self.names = frozenset(
            fact["name"] for rule in GUARDRAILS["rules"] for fact in rule.get("facts", [])
        )

    def fetch(self, request: FactRequest) -> Fact | None:
        if request.name not in self.yes:
            return None
        return answer(request, holds=True, source="test", ref="R-1")

    def read(self, intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        self.calls.append(intent.purpose)
        return CapabilityResult(
            {name: f"canary {name}" for name in FIELDS},
            subject=intent.subject, tenant=intent.tenant,
        )


def platform(label: str, *facts: str) -> tuple[Platform, list[str]]:
    """One read capability on ``label``, allowed for every purpose, under the guardrails."""
    provider = YesTo(*facts)
    capability = Capability(
        touches=Touches.NOTHING,
        id="probe.read",
        version="1",
        owner="Privacy Officer",
        domain="probe",
        summary="Read",
        risk_tier=RiskTier.R1_INTERNAL_READ,
        arguments=(ArgumentSpec("patient", ArgumentType.STRING, "id", pattern=r"PT-\d{4}"),),
        bindings=ArgumentBindings(subject="patient"),
        outputs=tuple(OutputSpec(name, label) for name in FIELDS),
        labels=frozenset({label}),
        approval=ApprovalRequirement("probes", frozenset({"platform-approver"})),
        handler=provider.read,
    )
    pack: PolicyPack = load_pack(
        {
            "name": "probe",
            "version": "1",
            "kind": "domain",
            "owns_domains": ["probe"],
            "rules": [
                {
                    "id": "all",
                    "effect": "allow",
                    "capabilities": ["probe.read"],
                    "purposes": sorted(PURPOSES),
                }
            ],
        }
    )
    spec = AppSpec(
        name="probe", version="1", profile=profiles.load_profile("healthcare"),
        use_case=UseCase("probe", "Read", "Privacy Officer", "patient-affecting", date.max),
        tenants=frozenset({PHYSICIAN.tenant}), capabilities=(capability,),
        domain_packs=(pack,),
        fact_providers=(provider,),
    )
    return Platform.build(spec), provider.calls


def read(built: Platform, purpose: str, *, emergency: bool = False) -> dict[str, Any]:
    urgent = BreakGlass("Unconscious", PHYSICIAN.id, datetime.now(UTC) + timedelta(days=1))
    run = built.begin(
        capabilities=frozenset({"probe.read"}),
        principal=PHYSICIAN,
        workload=WORKLOAD,
        purpose=purpose,
        subject="PT-1001",
        emergency=urgent if emergency else None,
    )
    return dict(run.act("probe.read", {"patient": "PT-1001"}).output)


def refused(label: str, purpose: str, *facts: str, emergency: bool = False) -> str:
    built, calls = platform(label, *facts)
    with pytest.raises(PolicyDenied) as caught:
        read(built, purpose, emergency=emergency)
    assert calls == []
    why = built.why(str(caught.value.action_id), reader=person("test"), reason="test")
    return why.partition(": ")[0]


# -- minimum necessary ---------------------------------------------------------


def test_treatment_is_never_limited_by_minimum_necessary() -> None:
    built, _ = platform("phi", "relationship.treating")
    assert set(read(built, "treatment")) == set(FIELDS)
    for rule in GUARDRAILS["rules"]:
        if "permitted_fields" in rule:
            assert rule.get("purposes"), "a field limit without a purpose would reach treatment"
            assert not any(p.startswith("treatment") for p in rule["purposes"])


@pytest.mark.parametrize(
    ("purpose", "seen"),
    [
        ("payment.claim", {"name", "coverage"}),
        ("operations.quality", {"name", "contact"}),
        ("operations.scheduling", {"name", "contact"}),
    ],
)
def test_other_purposes_see_only_their_fields(purpose: str, seen: set[str]) -> None:
    built, _ = platform("phi")
    assert set(read(built, purpose)) == seen


def test_no_field_list_names_free_text_notes() -> None:
    for rule in GUARDRAILS["rules"]:
        assert "clinical_notes" not in rule.get("permitted_fields", [])


# -- purposes ------------------------------------------------------------------


def test_treatment_payment_and_operations_do_not_narrow_into_each_other() -> None:
    registry = profiles.load_profile("healthcare").purposes
    for held in ("treatment", "payment", "operations"):
        for wanted in PURPOSES:
            assert registry.may_narrow(held, wanted) == (
                wanted == held or wanted.startswith(held + ".")
            )


@pytest.mark.parametrize("purpose", ["marketing", "sale_of_phi", "model_training"])
def test_purposes_an_agent_never_has(purpose: str) -> None:
    assert refused("phi", purpose) == "purpose_never_for_agents"


# -- specially protected records -----------------------------------------------


def test_psychotherapy_notes_need_their_own_authorization_even_for_treatment() -> None:
    label = "phi.psychotherapy_notes"
    others = ("relationship.treating", "consent.part2", "authorization.valid")
    wanted = "fact_missing:authorization.psychotherapy_notes"
    assert refused(label, "treatment", *others) == wanted
    assert refused(label, "treatment", *others, emergency=True) == wanted


def test_psychotherapy_notes_also_need_a_person_and_never_reach_the_agent() -> None:
    built, calls = platform(
        "phi.psychotherapy_notes", "relationship.treating", "authorization.psychotherapy_notes"
    )
    with pytest.raises(ApprovalRequired):
        read(built, "treatment")
    assert calls == []
    label = built.spec.profile.labels.get("phi.psychotherapy_notes")
    assert label.fallback.value == "withhold"


def test_part2_and_psychotherapy_consent_do_not_open_each_other() -> None:
    treating = "relationship.treating"
    assert (
        refused("phi.part2", "treatment", treating, "authorization.psychotherapy_notes")
        == "fact_missing:consent.part2"
    )
    assert (
        refused("phi.part2.counseling_notes", "treatment", treating, "consent.part2")
        == "fact_missing:consent.part2_counseling_notes"
    )


def test_an_emergency_opens_part2_for_treatment_only() -> None:
    built, calls = platform("phi.part2")
    assert "canary" not in str(read(built, "treatment", emergency=True))
    assert calls == ["treatment"]
    for purpose in ("payment", "operations", "individual_request"):
        assert refused("phi.part2", purpose, emergency=True) == "fact_missing:consent.part2"


def test_every_purpose_but_treatment_is_closed_to_the_part2_emergency() -> None:
    (rule,) = [r for r in GUARDRAILS["rules"] if r["id"] == "hc-part2-basis-not-treatment"]
    (never,) = [r for r in GUARDRAILS["rules"] if r["id"] == "hc-never-purposes"]
    roots = {item["id"] for item in PROFILE["purposes"] if "parent" not in item}
    assert set(rule["purposes"]) | set(never["purposes"]) | {"treatment"} == roots
    assert "waivable_facts" not in rule


@pytest.mark.parametrize("label", ["phi.part2", "phi.part2.counseling_notes"])
def test_part2_records_are_never_used_in_proceedings(label: str) -> None:
    every_fact = YesTo().names
    assert refused(label, "legal_process", *every_fact) == "part2_proceedings"


@pytest.mark.parametrize("purpose", ["payment.claim", "operations.quality"])
def test_self_paid_care_stays_out_of_payment_and_operations(purpose: str) -> None:
    assert refused("phi.self_pay_restricted", purpose) == "self_pay_restriction"


@pytest.mark.parametrize(
    "purpose", ["public_health", "required_by_law", "health_oversight", "legal_process", "research"]
)
def test_disclosures_without_authorization_wait_for_a_person(purpose: str) -> None:
    built, calls = platform("phi", "recipient.verified")
    with pytest.raises(ApprovalRequired):
        read(built, purpose)
    assert calls == []
    assert refused("phi", purpose) == "fact_missing:recipient.verified"


@pytest.mark.parametrize(
    "purpose", ["public_health", "health_oversight", "legal_process", "research"]
)
def test_an_approved_public_interest_read_still_gets_only_its_fields(purpose: str) -> None:
    built, _ = platform("phi", "recipient.verified")
    run = built.begin(
        capabilities=frozenset({"probe.read"}),
        principal=PHYSICIAN, workload=WORKLOAD, purpose=purpose, subject="PT-1001"
    )
    with pytest.raises(ApprovalRequired):
        run.act("probe.read", {"patient": "PT-1001"})
    approver = replace(person("approver", "platform-approver"), authenticated_at=built.clock())
    (waiting,) = built.approvals.pending(reader=approver)
    item = built.approvals.look(waiting.approval_id, reader=approver, reason="to decide")
    built.approvals.vote(
        approval_id=item.approval_id,
        approver=approver,
        outcome=DecisionOutcome.APPROVED,
        packet_digest=item.packet_digest,
        now=datetime.now(UTC),
    )
    assert set(run.act("probe.read", {"patient": "PT-1001"}).output) == {"medications"}


# -- production ----------------------------------------------------------------


def production_refusal(**options: Any) -> str:
    spec = platform("phi")[0].spec
    if "catalog" in options:
        spec = replace(spec, agent_model=options["judge_model_id"])
    with pytest.raises(ProfileViolation) as caught:
        Platform.build(spec, environment="production", **options)
    assert "pass sign_in=" in str(caught.value)
    return str(caught.value)


def test_production_refuses_the_laptop_defaults() -> None:
    refused = production_refusal()
    for word in ("store", "signing key", "offline judge"):
        assert word in refused


def test_production_refuses_a_model_without_the_agreements_also_for_tokens_only() -> None:
    """The guide once said that such a model starts and only ever gets tokens."""
    card = ModelCard(
        "our-judge", "1", "vendor", residency="us", serves=frozenset({"our-judge"}),
        kind=ModelKind.SYSTEM_ONE,
        validation=Validation("report", 100, "reviewer", date.min, date.max),
        max_call_tokens=1000,
    )
    refused = production_refusal(catalog=ModelCatalog([card]), judge_model_id=card.id)
    assert "our-judge has no ['baa', 'no_training']" in refused


def test_the_privacy_officer_role_is_not_a_clinical_role() -> None:
    from apps.patient_access import app

    pack = load_pack(Path(app.__file__).with_name("policy.json"))
    for rule in pack.rules:
        assert not rule.principal_roles & PRIVACY_OFFICER.roles
    assert person("x").roles == frozenset()


# -- what the files claim --------------------------------------------------------


def test_every_source_in_the_rules_and_labels_is_a_control() -> None:
    known = {control["id"] for control in CONTROLS}
    used = {rule["source"] for rule in GUARDRAILS["rules"]}
    used |= {label["source"] for label in PROFILE["labels"]}
    assert used <= known


def test_the_control_list_is_short_enough_to_read_and_honest_about_status() -> None:
    assert 15 <= len(CONTROLS) <= 25
    by_id = {control["id"]: control for control in CONTROLS}
    assert len(by_id) == len(CONTROLS)
    assert by_id["hipaa.privacy-rule-2026"]["status"] == "final_not_in_effect"
    assert "2027-01-19" in by_id["hipaa.privacy-rule-2026"]["requirement"]
    assert "2027-07-19" in by_id["hipaa.privacy-rule-2026"]["requirement"]
    assert by_id["hipaa.security-rule-nprm"]["status"] == "proposed"
    for control in CONTROLS:
        assert control["you_must"] and control["url"].startswith("https://")
        assert all(re.fullmatch(r"CW-[A-Z]+-\d\d", check) for check in control["checks"])
        if control["coverage"] == "enforced":
            assert control["status"] == "in_force" and control["checks"]
        if control["coverage"] == "organisation":
            assert not control["checks"]


def test_what_people_have_to_do_is_not_called_enforced() -> None:
    """Proving who someone is, a downtime procedure and signing an order are done by others."""
    by_id = {control["id"]: control for control in CONTROLS}
    for name in ("hipaa.access-control", "hipaa.emergency-access", "clinical.orders"):
        assert by_id[name]["coverage"] == "supported" and by_id[name]["checks"], name
    assert "another practitioner" in by_id["clinical.orders"]["requirement"]


def test_six_years_is_for_documentation_not_for_medical_records() -> None:
    days = {item["id"]: item["days"] for item in PROFILE["retention"]}
    assert days["hipaa_documentation"] >= 6 * 365 + 1
    assert days["clinical_record"] is None


def test_the_files_use_no_word_that_promises_too_much() -> None:
    text = " ".join(path.read_text() for path in FOLDER.glob("*.json")).lower()
    for word in ("compliant", "tamper-proof", "de-identified", "\u2014", "certified product"):
        assert word not in text


def test_unused_facts() -> None:
    built, _ = platform("phi", "relationship.treating")
    spec = built.spec
    visits, = spec.capabilities
    program = replace(visits, id="program.read", labels=frozenset(),
                      outputs=(OutputSpec("program", "phi.part2"),))
    pack, = spec.domain_packs
    allow, = pack.rules
    allowed = replace(allow, capabilities=frozenset({visits.id, program.id}),
                      purposes=frozenset({"treatment.care_coordination", "operations.scheduling"}))
    records = YesTo("relationship.treating", "consent.part2")
    records.names = records.yes
    clinic = replace(spec, capabilities=(visits, program), fact_providers=(records,),
                     domain_packs=(replace(pack, rules=(allowed,)),))
    with Platform.build(clinic) as ready:
        assert read(ready, "treatment.care_coordination")
    for missing in records.yes:
        provider = YesTo(*records.yes)
        provider.names = records.yes - {missing}
        with pytest.raises(ProfileViolation, match=f"{missing}.*register.*fact_providers"):
            Platform.build(replace(clinic, fact_providers=(provider,)))

"""The whole app as one value. ``--app starter_app.app:build`` points here."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.identity import AuthStrength, DataClass, Principal, PrincipalKind
from causeway.errors import NotExecuted
from causeway.policy import load_pack
from causeway.profiles import load_profile
from causeway.registry.capability import CapabilityResult
from causeway.sdk import Statement
from causeway.sdk.app import AppSpec, Sample, UseCase

from .capabilities import capabilities
from .facts import Clinic, ClinicFacts

PURPOSE = "treatment.care_coordination"


def staff(person: str, role: str) -> Principal:
    """Someone who just signed in. In production your identity provider says this."""
    return Principal(
        id=person,
        kind=PrincipalKind.HUMAN,
        tenant="example-clinic",
        roles=frozenset({role}),
        auth_strength=AuthStrength.MULTI_FACTOR,
        authenticated_at=datetime.now(UTC),
    )


def build(clinic: Clinic | None = None) -> AppSpec:
    """Declare the app over ``clinic``, or over invented records."""
    clinic = clinic or Clinic()
    nurse = staff("nurse-1", "nurse")
    patient = {"patient_id": "PT-1001"}
    message = patient | {"channel": "portal", "body": "Please arrive ten minutes early."}

    def remind(intent: ActionIntent, grant: CredentialGrant, text: str) -> CapabilityResult:
        key = intent.idempotency_key
        if not key or intent.subject not in clinic.patients:
            raise NotExecuted("nothing was sent")
        clinic.reminders[key] = (intent.subject, text)
        return CapabilityResult(external_ref=f"reminder/{key}")

    return AppSpec(
        tenants=frozenset({"example-clinic"}),
        name="starter-app",
        version="1.0.0",
        profile=load_profile("healthcare"),
        use_case=UseCase(
            id="AI-001",
            title="Visit assistant",
            owner="Director of Patient Access",
            impact="patient-affecting",
            review_by=date(2027, 12, 1),
        ),
        capabilities=capabilities(clinic),
        statements=(
            Statement(
                id="reminder",
                version="1",
                owner="Director of Patient Access",
                summary="Remind the patient when to arrive",
                domain="patient_access",
                text="Please arrive ten minutes early.",
                about=None,
                channels={"portal": DataClass.REGULATED},
                deliver=remind,
            ),
        ),
        domain_packs=(load_pack(Path(__file__).with_name("policy.json")),),
        fact_providers=(ClinicFacts(clinic),),
        # Every role your sign-in gives. The linter finds a rule that names another one.
        roles=frozenset({"charge_nurse", "nurse"}),
        # One call of each that works. The conformance suite starts here and attacks.
        samples=(
            Sample("visit.read", patient, nurse, PURPOSE),
            Sample("patient.send_message", message, nurse, PURPOSE),
        ),
    )

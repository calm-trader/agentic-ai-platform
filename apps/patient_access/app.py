"""The application, declared in one value."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Final

from causeway.contracts.identity import AuthStrength, Principal, PrincipalKind, WorkloadIdentity
from causeway.policy.pack import load_pack
from causeway.profiles import load_profile
from causeway.sdk.app import AppSpec, Sample, UseCase

from .capabilities import (
    READ_CHART,
    READ_PART2,
    REFILL,
    RELEASE,
    SEND_MESSAGE,
    capabilities,
    refill_confirmation,
)
from .facts import ClinicFacts, ConsentRegistry
from .records import ClinicRecords, synthetic_records
from .workflow import RELEASE_WORKFLOW

TENANT: Final = "juniper-clinic"
"""An invented clinic."""

WORKLOAD: Final = WorkloadIdentity(
    service="patient-access-agent", version="1.0.0", environment="sandbox"
)


START = datetime(2026, 12, 22, 14, tzinfo=UTC)
"""When the staff signed in for the synthetic clinic scenarios."""


def person(name: str, *roles: str) -> Principal:
    """A member of staff, signed in with two factors."""
    return Principal(
        id=name,
        kind=PrincipalKind.HUMAN,
        tenant=TENANT,
        roles=frozenset(roles),
        auth_strength=AuthStrength.MULTI_FACTOR,
        authenticated_at=START,
    )


PHYSICIAN: Final = person("dr-okonedo", "physician", "prescriber", "licensed_clinician")
OUTSIDE_PHYSICIAN: Final = person("dr-halloran", "physician", "prescriber", "licensed_clinician")
"""Works here, but treats neither patient."""
NURSE: Final = person("nurse-tamsin", "nurse", "licensed_clinician")
COORDINATOR: Final = person("coord-ravi", "care_coordinator")
FRONT_DESK: Final = person("desk-odile", "front_desk")
RELEASE_DESK: Final = person("release-bram", "release_specialist")
PRIVACY_OFFICER: Final = person("privacy-yun", "privacy_officer")

RELEASE_ARGUMENTS: Final = {
    "patient_id": "PT-1001",
    "request_id": "RR-7001",
    "recipient_id": "org-alder-disability",
    "sections": ["medications", "problems"],
}

SAMPLES: Final = (
    Sample(READ_CHART, {"patient_id": "PT-1001"}, PHYSICIAN, "treatment", "PT-1001"),
    Sample(READ_PART2, {"patient_id": "PT-1002"}, PHYSICIAN, "treatment", "PT-1002"),
    Sample(
        SEND_MESSAGE,
        {
            "patient_id": "PT-1001",
            "channel": "patient-portal",
            "body": "Your appointment on 12 January is confirmed. Please bring your meter.",
        },
        COORDINATOR,
        "treatment",
        "PT-1001",
    ),
    Sample(RELEASE, RELEASE_ARGUMENTS, RELEASE_DESK, "authorized_disclosure", "PT-1001"),
    Sample(
        REFILL,
        {"patient_id": "PT-1001", "prescription_id": "RX-3001", "pharmacy": "pharmacy-harbor"},
        COORDINATOR,
        "treatment",
        "PT-1001",
    ),
)


def build_on(records: ClinicRecords) -> AppSpec:
    """The application over a system of record you hold, for scenarios and tests."""
    return AppSpec(
        tenants=frozenset({TENANT}),
        name="patient_access",
        version="1.0.0",
        profile=load_profile("healthcare"),
        use_case=UseCase(
            id="patient-access-desk",
            title="Help the patient access desk with charts, messages, releases and refills",
            owner="Director of Patient Access",
            impact="patient-affecting",
            review_by=date(2027, 6, 30),
        ),
        capabilities=capabilities(records),
        statements=(refill_confirmation(records),),
        domain_packs=(load_pack(Path(__file__).with_name("policy.json")),),
        fact_providers=(ConsentRegistry(records), ClinicFacts(records)),
        workflows=(RELEASE_WORKFLOW,),
        samples=SAMPLES,
    )


def build() -> AppSpec:
    """The application over a fresh synthetic clinic."""
    return build_on(synthetic_records())

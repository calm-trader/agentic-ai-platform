"""The application as one value. ``--app apps.benefits_casework.app:build`` points here."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Final

from causeway.contracts.identity import AuthStrength, Principal, PrincipalKind
from causeway.policy.pack import load_pack
from causeway.profiles import load_profile
from causeway.sdk.app import AppSpec, Sample, UseCase

from .capabilities import capabilities
from .facts import fact_providers
from .records import CaseSystem, sample_system
from .workflow import CASE_REVIEW

TENANT: Final = "bureau-of-household-support"
"""An invented agency."""


def staff(person: str, role: str, *, signed_in: datetime | None = None) -> Principal:
    """A member of staff, signed in just now with a hardware-bound credential."""
    return Principal(
        id=person,
        kind=PrincipalKind.HUMAN,
        tenant=TENANT,
        roles=frozenset({role}),
        auth_strength=AuthStrength.HARDWARE_BOUND,
        authenticated_at=signed_in or datetime.now(UTC),
    )


def build(system: CaseSystem | None = None) -> AppSpec:
    """Declare the application over ``system``, or over a fresh invented caseload."""
    office = system or sample_system()
    now = office.clock()
    if system is None:
        # A notice that is ready to go, so the sample call below is a real one.
        ready = office.add_notice(
            case_id="CASE-90001",
            outcome="reduce",
            reason_codes=("income_over_limit",),
            reasons="Your household income is above the limit for two people.",
            evidence_ids=("EVD-90001",),
            key="sample-notice",
        ).id
    else:
        ready = "NTC-90001-v1"
    caseworker = staff("caseworker-17", "caseworker", signed_in=now)
    clerk = staff("records-clerk-4", "records_clerk", signed_in=now)
    case = {"case_id": "CASE-90001", "claimant_id": "CLM-90001"}
    decide = "eligibility_determination"
    profile = load_profile("government")
    return AppSpec(
        name="benefits-casework",
        profile=profile,
        use_case=UseCase(
            id="BHS-AI-007",
            title="Casework assistant for household support",
            owner="Director of Casework Operations",
            impact="high-impact",
            review_by=date(2027, 6, 30),
        ),
        capabilities=capabilities(
            office, banner=profile.labels.get("privacy_act_record").marking
        ),
        domain_packs=(load_pack(Path(__file__).with_name("policy.json")),),
        fact_providers=fact_providers(office),
        workflows=(CASE_REVIEW,),
        samples=(
            Sample("case.read", case, caseworker, decide, "CLM-90001"),
            Sample(
                "evidence.request",
                {**case, "items": ["proof_of_income"]},
                caseworker,
                decide,
                "CLM-90001",
            ),
            Sample(
                "determination.draft",
                {
                    **case,
                    "outcome": "reduce",
                    "reason_codes": ["income_over_limit"],
                    "reasons": "Your household income is above the limit for two people.",
                    "evidence_ids": ["EVD-90001"],
                },
                caseworker,
                decide,
                "CLM-90001",
            ),
            Sample(
                "determination.withdraw_draft",
                {"notice_id": ready, "claimant_id": "CLM-90001"},
                caseworker,
                decide,
                "CLM-90001",
            ),
            Sample(
                "determination.issue_adverse",
                {"notice_id": ready, "claimant_id": "CLM-90001"},
                caseworker,
                decide,
                "CLM-90001",
            ),
            Sample(
                "record.release",
                {
                    **case,
                    "recipient": "state-housing-office",
                    "fields": ["case_status", "monthly_benefit"],
                },
                clerk,
                "disclosure_routine_use",
                "CLM-90001",
            ),
        ),
    )

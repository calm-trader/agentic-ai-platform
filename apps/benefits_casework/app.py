"""The application as one value. ``--app apps.benefits_casework.app:build`` points here."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Final

from causeway.contracts.identity import AuthStrength, Principal, PrincipalKind
from causeway.policy.pack import load_pack
from causeway.profiles import load_profile
from causeway.sdk.app import AppSpec, Sample, UseCase

from .capabilities import capabilities
from .facts import fact_providers
from .records import MATCH_RESPONSE_DAYS, CaseSystem, Match, sample_system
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
    office = sample_system() if system is None else system
    now = office.clock()
    if system is None:
        # Withdrawing a draft must not cancel the notice the issue sample needs.
        office.add_notice(
            case_id="CASE-90004", claimant="CLM-90004", outcome="approve",
            reason_codes=(), reasons="For caseworker review.", evidence_ids=("EVD-90004",),
            key="sample-draft",
        )
        office.cases["CASE-90001"].match = Match(
            "MAT-90001", "Wages confirmed against the pay slip.", "examiner-1", "EVD-90001",
            now - timedelta(days=MATCH_RESPONSE_DAYS + 1),
        )
        ready = office.add_notice(
            case_id="CASE-90001",
            claimant="CLM-90001",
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
    policy = load_pack(Path(__file__).with_name("policy.json"))
    return AppSpec(
        tenants=frozenset({TENANT}),
        name="benefits-casework",
        version="1.0.0",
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
        domain_packs=(policy,),
        fact_providers=fact_providers(office),
        workflows=(CASE_REVIEW,),
        samples=(
            Sample("case.read", case, caseworker, decide, "CLM-90001"),
            Sample(
                "evidence.request",
                {"case_id": "CASE-90002", "claimant_id": "CLM-90002",
                 "channel": "claimant-mail", "items": ["proof_of_income"]},
                caseworker,
                decide,
                "CLM-90002",
            ),
            Sample(
                "determination.draft",
                {
                    "case_id": "CASE-90004",
                    "claimant_id": "CLM-90004",
                    "outcome": "approve",
                    "reason_codes": [],
                    "reasons": "Evidence supplied for caseworker review.",
                    "evidence_ids": ["EVD-90004"],
                },
                caseworker,
                decide,
                "CLM-90004",
            ),
            Sample(
                "determination.withdraw_draft",
                {"notice_id": "NTC-90004-v1", "claimant_id": "CLM-90004"},
                caseworker,
                decide,
                "CLM-90004",
            ),
            Sample(
                "determination.issue_adverse",
                {"channel": "claimant-mail", "notice_id": ready, "claimant_id": "CLM-90001"},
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

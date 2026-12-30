"""The whole app as one value. ``--app starter_app.app:build`` points here."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

from causeway.contracts.identity import AuthStrength, Principal, PrincipalKind
from causeway.policy import load_pack
from causeway.profiles import load_profile
from causeway.sdk import Statement
from causeway.sdk.app import AppSpec, Sample, UseCase

from .capabilities import capabilities
from .facts import Agency, AgencyFacts

PURPOSE = "claimant_service"


def staff(person: str, role: str) -> Principal:
    """Someone who just signed in. In production your identity provider says this."""
    return Principal(
        id=person,
        kind=PrincipalKind.HUMAN,
        tenant="example-agency",
        roles=frozenset({role}),
        auth_strength=AuthStrength.STEP_UP,
        authenticated_at=datetime.now(UTC),
    )


def build(agency: Agency | None = None) -> AppSpec:
    """Declare the app over ``agency``, or over invented records."""
    agency = Agency() if agency is None else agency
    caseworker = staff("caseworker-1", "caseworker")
    claimant = {"claimant_id": "CL-1001"}
    letter = claimant | {"channel": "portal", "body": "Please send us proof of income."}
    return AppSpec(
        tenants=frozenset({"example-agency"}),
        name="starter-app",
        version="1.0.0",
        profile=load_profile("government"),
        use_case=UseCase(
            id="AI-001",
            title="Casework assistant",
            owner="Director of Casework",
            impact="high-impact",
            review_by=date(2027, 12, 1),
        ),
        capabilities=capabilities(agency),
        statements=(
            Statement(
                id="letter_sent",
                version="1",
                owner="Director of Casework",
                summary="Confirm that the letter was sent",
                domain="benefits",
                text="We sent your letter.",
                about="claimant.send_letter",
            ),
        ),
        domain_packs=(load_pack(Path(__file__).with_name("policy.json")),),
        fact_providers=(AgencyFacts(agency),),
        # Every role your sign-in gives. The linter finds a rule that names another one.
        roles=frozenset({"casework_supervisor", "caseworker"}),
        # One call of each that works. The conformance suite starts here and attacks.
        samples=(
            Sample("case.read", claimant, caseworker, PURPOSE),
            Sample("claimant.send_letter", letter, caseworker, PURPOSE),
        ),
    )

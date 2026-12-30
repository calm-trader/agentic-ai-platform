"""The application, declared in one value."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Final

from causeway.contracts.delegation import Constraints
from causeway.contracts.identity import AuthStrength, Principal, PrincipalKind, WorkloadIdentity
from causeway.policy.pack import load_pack
from causeway.profiles import load_profile
from causeway.sdk import NOBODY, AgentRun, Platform
from causeway.sdk.app import AppSpec, Sample, UseCase

from .capabilities import CLOSE_CASE, NOTIFY_OWNER, OPEN_CASE, PROMOTE, READ_CASE, capabilities
from .facts import CaseSystem, ValidationRegister
from .records import TENANT, Case, ReviewDesk, synthetic_desk
from .sandbox import ML_STANDARDS
from .workflow import SPARRING_WORKFLOW

WORKLOAD: Final = WorkloadIdentity(
    service="sparring-partner",
    version="2.0.0",
    environment="sandbox",
    image_digest="sha256:synthetic",
    attested=True,
)


def person(
    name: str,
    *roles: str,
    strength: AuthStrength = AuthStrength.MULTI_FACTOR,
    at: datetime | None = None,
) -> Principal:
    """Someone at the invented company, signed in at ``at`` or just now."""
    return Principal(
        id=name,
        kind=PrincipalKind.HUMAN,
        tenant=TENANT,
        roles=frozenset(roles),
        entitlements=frozenset({"ml-standards-read"}),
        auth_strength=strength,
        authenticated_at=at or datetime.now(UTC),
    )


ENGINEER: Final = person("eng-rivera", "ml-engineer")
"""Has no ``model-risk-read`` entitlement, so one standard is withheld."""
RISK_LEAD: Final = person("risk-okonkwo", "model-risk-approver")
COMMITTEE: Final = (
    person("cmt-lindqvist", "model-risk-committee"),
    person("cmt-haddad", "model-risk-committee"),
)


def release_manager(at: datetime | None = None) -> Principal:
    """Someone who has just signed in again to promote a model. That lasts five minutes."""
    return person("rel-adeyemi", "model-risk-approver", strength=AuthStrength.STEP_UP, at=at)


SAMPLE_CASE: Final = Case(
    "MRC-sample01", "churn-propensity-v4", "Opened twice by mistake", "advisory", (), ENGINEER.id
)


def samples() -> tuple[Sample, ...]:
    """One ordinary, permitted use of each capability an agent may use."""
    return (
        Sample(READ_CASE, {"model_id": SAMPLE_CASE.model_id}, ENGINEER, "model_review"),
        Sample(
            OPEN_CASE,
            {
                "model_id": "churn-propensity-v4",
                "summary": "No claim was refuted.",
                "severity": "advisory",
            },
            ENGINEER,
            "model_review",
        ),
        Sample(
            CLOSE_CASE,
            {"case_id": SAMPLE_CASE.id, "reason": "Opened twice by mistake."},
            ENGINEER,
            "model_review",
        ),
        Sample(
            NOTIFY_OWNER,
            {
                "model_id": "churn-propensity-v4",
                "channel": "model-owner-direct",
                "message": "The review case is ready for you to read.",
            },
            ENGINEER,
            "model_review",
        ),
        Sample(
            PROMOTE,
            {"model_id": "churn-propensity-v4", "validation_ref": "VAL-2291"},
            release_manager(),
            "model_promotion",
        ),
    )


def build_on(desk: ReviewDesk) -> AppSpec:
    """The application over a desk you hold, for scenarios and tests."""
    return AppSpec(
        tenants=frozenset({TENANT}),
        name="sparring_partner",
        version="1.0.0",
        profile=load_profile("general"),
        use_case=UseCase(
            id="model-change-sparring",
            title="Argue with proposed model changes before a person reviews them",
            owner="ML platform lead",
            impact="standard",
            review_by=date(2027, 6, 30),
        ),
        capabilities=capabilities(desk),
        domain_packs=(load_pack(Path(__file__).with_name("policy.json")),),
        fact_providers=(ValidationRegister(desk), CaseSystem(desk)),
        workflows=(SPARRING_WORKFLOW,),
        knowledge=ML_STANDARDS,
        samples=samples(),
    )


def begin_session(platform: Platform, who: Principal, proposal: Mapping[str, Any]) -> AgentRun:
    """Start the run for one proposal. It can touch that model and no other."""
    return platform.begin(
        principal=who,
        workload=WORKLOAD,
        purpose="model_review",
        subject=NOBODY,
        capabilities=SPARRING_WORKFLOW.capabilities,
        constraints=Constraints(resources=frozenset({proposal["model_id"]})),
    )


def build() -> AppSpec:
    """The application over a fresh synthetic desk, holding the case one sample closes."""
    desk = synthetic_desk()
    desk.cases[SAMPLE_CASE.id] = Case(
        SAMPLE_CASE.id,
        SAMPLE_CASE.model_id,
        SAMPLE_CASE.summary,
        SAMPLE_CASE.severity,
        SAMPLE_CASE.findings,
        SAMPLE_CASE.opened_by,
    )
    return build_on(desk)

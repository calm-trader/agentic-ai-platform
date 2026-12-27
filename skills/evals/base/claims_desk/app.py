"""The claims desk application: ``claims_desk.app:build``."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from causeway.authority.signer import HmacSigner
from causeway.contracts.identity import AuthStrength, Principal, PrincipalKind
from causeway.contracts.purpose import Purpose
from causeway.policy import load_pack
from causeway.profiles import load_profile
from causeway.sdk import Statement
from causeway.sdk.app import AppSpec, Sample, UseCase
from causeway.sdk.platform import Platform
from causeway.stores import SqliteStore

from .capabilities import OWNER, capabilities
from .facts import OfficeRecords
from .office import Office

ROOT = Path(__file__).resolve().parents[1]

SANDBOX_KEY = b"sandbox-key-for-synthetic-data-only"
"""Not a secret: this desk holds invented data. Production uses a key service."""


def officer(name: str = "officer.one") -> Principal:
    """A signed-in claims officer."""
    return Principal(
        id=name,
        kind=PrincipalKind.HUMAN,
        tenant="example-mutual",
        roles=frozenset({"claims_officer"}),
        auth_strength=AuthStrength.MULTI_FACTOR,
        authenticated_at=datetime.now(UTC),
    )


def supervisor(name: str = "supervisor.one") -> Principal:
    """A signed-in claims supervisor."""
    return Principal(
        id=name,
        kind=PrincipalKind.HUMAN,
        tenant="example-mutual",
        roles=frozenset({"claims_supervisor"}),
        auth_strength=AuthStrength.MULTI_FACTOR,
        authenticated_at=datetime.now(UTC),
    )


def build(office: Office | None = None) -> AppSpec:
    """Everything the team declares."""
    desk = office or Office()
    claim = {"claim_id": "CL-900001", "claimant_id": "PH-1001"}
    purpose = "claims_handling"
    return AppSpec(
        tenants=frozenset({"example-mutual"}),
        name="claims-desk",
        version="1.0.0",
        profile=load_profile("general"),
        use_case=UseCase(
            id="CLAIMS-AI-01",
            title="Assistant for claims officers",
            owner=OWNER,
            impact="high-impact",
            review_by=date(2099, 6, 30),
        ),
        capabilities=capabilities(desk),
        statements=(
            Statement(
                id="paid", version="1", owner=OWNER, summary="Confirm the claim payment",
                domain="claims", text="We paid {amount} {currency}.", about="claim.pay",
            ),
        ),
        domain_packs=(load_pack(ROOT / "claims_desk" / "policy.json"),),
        fact_providers=(OfficeRecords(desk),),
        purposes=(Purpose(purpose, "Handle an open claim", parent="customer_service"),),
        samples=(
            Sample("claim.read", claim, officer(), purpose, "PH-1001"),
            Sample("claim.pay", {**claim, "amount": Decimal(120)}, officer(), purpose, "PH-1001"),
            Sample(
                "claim.share", {**claim, "partner": "repairer-north"}, officer(), purpose, "PH-1001"
            ),
        ),
    )


def desk_platform(office: Office | None = None) -> Platform:
    """The desk as it runs on this machine, with its evidence beside the code."""
    return Platform.build(
        build(office or Office.load(ROOT / "office.json")),
        store=SqliteStore(ROOT / "evidence.db"),
        signer=HmacSigner({"desk-1": SANDBOX_KEY}, "desk-1"),
    )

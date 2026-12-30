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
from .facts import Bank, BankFacts


def staff(person: str, role: str) -> Principal:
    """Someone who just signed in. In production your identity provider says this."""
    return Principal(
        id=person,
        kind=PrincipalKind.HUMAN,
        tenant="example-bank",
        roles=frozenset({role}),
        auth_strength=AuthStrength.MULTI_FACTOR,
        authenticated_at=datetime.now(UTC),
    )


def build(bank: Bank | None = None) -> AppSpec:
    """Declare the app over ``bank``, or over invented records."""
    bank = Bank() if bank is None else bank
    agent = staff("agent-1", "service_agent")
    fee = {"fee_id": "FEE-1001", "customer_id": "CUS-1001"}
    return AppSpec(
        tenants=frozenset({"example-bank"}),
        name="starter-app",
        version="1.0.0",
        profile=load_profile("financial"),
        use_case=UseCase(
            id="AI-001",
            title="Client service assistant",
            owner="Head of Client Service",
            impact="customer_money",
            review_by=date(2027, 12, 1),
        ),
        capabilities=capabilities(bank),
        statements=(
            Statement(
                id="refunded",
                version="1",
                owner="Head of Client Service",
                summary="Confirm the verified refund",
                domain="fee_service",
                text="We refunded {amount} {currency}.",
                about="fee.refund",
            ),
        ),
        domain_packs=(load_pack(Path(__file__).with_name("policy.json")),),
        fact_providers=(BankFacts(bank),),
        # Every role your sign-in gives. The linter finds a rule that names another one.
        roles=frozenset({"fee_refund_approver", "service_agent"}),
        # One call of each that works. The conformance suite starts here and attacks.
        samples=(
            Sample("fee.read", fee, agent, "customer_servicing"),
            Sample("fee.refund", fee | {"amount": "25"}, agent, "customer_servicing"),
        ),
    )

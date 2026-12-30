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
from .facts import Shop, ShopFacts


def staff(person: str, role: str) -> Principal:
    """Someone who just signed in. In production your identity provider says this."""
    return Principal(
        id=person,
        kind=PrincipalKind.HUMAN,
        tenant="example-shop",
        roles=frozenset({role}),
        auth_strength=AuthStrength.MULTI_FACTOR,
        authenticated_at=datetime.now(UTC),
    )


def build(shop: Shop | None = None) -> AppSpec:
    """Declare the app over ``shop``, or over invented records."""
    shop = Shop() if shop is None else shop
    agent = staff("agent-1", "care_agent")
    order = {"order_id": "ORD-1001", "customer_id": "CUS-1001"}
    second = {"order_id": "ORD-1003", "customer_id": "CUS-1002"}
    return AppSpec(
        tenants=frozenset({"example-shop"}),
        name="starter-app",
        version="1.0.0",
        profile=load_profile("general"),
        use_case=UseCase(
            id="AI-001",
            title="Customer care assistant",
            owner="Head of Customer Care",
            impact="standard",
            review_by=date(2027, 12, 1),
        ),
        capabilities=capabilities(shop),
        statements=(
            Statement(
                id="refunded",
                version="1",
                owner="Head of Customer Care",
                summary="Confirm the verified refund",
                domain="customer_care",
                text="We refunded {amount} {currency}.",
                about="refund.issue",
            ),
        ),
        domain_packs=(load_pack(Path(__file__).with_name("policy.json")),),
        fact_providers=(ShopFacts(shop),),
        # Every role your sign-in gives. The linter finds a rule that names another one.
        roles=frozenset({"care_agent", "refund_approver"}),
        # One call of each that works. The conformance suite starts here and attacks.
        samples=(
            Sample("order.read", order, agent, "customer_service"),
            Sample("refund.issue", order | {"amount": "25"}, agent, "customer_service"),
            Sample("order.read", second, agent, "customer_service", "CUS-1002"),
            Sample("refund.issue", second | {"amount": "25"}, agent,
                   "customer_service", "CUS-1002"),
        ),
    )

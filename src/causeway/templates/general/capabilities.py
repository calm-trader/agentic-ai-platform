"""What an agent can do: look at one order, and refund it once a person agrees.

A capability is narrow on purpose. There is no "call the shop's API" here, because
nobody can write a rule about that.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.human import ApprovalRequirement
from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.risk import RiskTier, Touches
from causeway.errors import NotExecuted
from causeway.registry.capability import (
    OPEN,
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
    OutputSpec,
)

from .facts import Shop

ORDER = ArgumentSpec("order_id", ArgumentType.STRING, "The order", pattern=r"ORD-\d{4}")
CUSTOMER = ArgumentSpec("customer_id", ArgumentType.STRING, "Who placed it", pattern=r"CUS-\d{4}")


def capabilities(shop: Shop) -> tuple[Capability, ...]:
    """Both capabilities, bound to one system of record."""

    def read_order(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        order = shop.order(intent.resource, intent.subject)
        if order is None:
            raise NotExecuted("this customer has no such order")
        return CapabilityResult(
            {"name": order.name, "email": order.email, "paid": order.paid},
            subject=order.customer,
        )

    def issue_refund(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        key, order_id, amount = intent.idempotency_key, intent.resource, intent.amount
        if key is None or order_id is None or amount is None:
            raise NotExecuted("part of the request is missing")
        if shop.order(order_id, intent.subject) is None:
            raise NotExecuted("this customer has no such order")
        if not shop.refund(key, order_id, amount):
            # NotExecuted is a promise that nothing happened. Any other error means
            # "it may have", and somebody has to look.
            raise NotExecuted("nothing was refunded: that is more than is left of the order")
        return confirmation(key)

    def confirmation(key: str) -> CapabilityResult:
        return CapabilityResult({"status": "refunded"}, external_ref=f"refund/{key}")

    def refund_landed(intent: ActionIntent, result: CapabilityResult) -> bool:
        done = shop.refunds.get(intent.idempotency_key or "")
        return done is not None and (done.order_id, done.amount) == (intent.resource, intent.amount)

    def did_it_land(intent: ActionIntent, key: str | None) -> CapabilityResult | bool | None:
        if key is None:
            return None
        return confirmation(key) if key in shop.refunds else False

    return (
        Capability(
            id="order.read",
            version="1",
            owner="Head of Customer Care",
            domain="customer_care",
            summary="Read one customer's order",
            touches=Touches.NOTHING,
            risk_tier=RiskTier.R1_INTERNAL_READ,
            arguments=(ORDER, CUSTOMER),
            bindings=ArgumentBindings(resource="order_id", subject="customer_id"),
            # Labelled values reach the agent as tokens. It can pass one on, not read it.
            outputs=(
                OutputSpec("name", "personal"),
                OutputSpec("email", "personal"),
                OutputSpec("paid", OPEN),
            ),
            labels=frozenset({"personal"}),
            handler=read_order,
        ),
        Capability(
            id="refund.issue",
            version="1",
            owner="Head of Customer Care",
            domain="customer_care",
            summary="Refund part or all of an order",
            touches=Touches.MONEY,
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
            arguments=(ORDER, CUSTOMER, ArgumentSpec("amount", ArgumentType.DECIMAL, "In dollars")),
            bindings=ArgumentBindings(
                resource="order_id", subject="customer_id", amount="amount", fixed_currency="USD"
            ),
            outputs=(OutputSpec("status", OPEN),),
            irreversible=True,
            max_amount=Decimal("100"),
            # Without this, ten small refunds would get past a limit on one large one.
            limits=(
                Limit(LimitScope.SUBJECT, timedelta(days=30), max_amount=Decimal("150")),
                Limit(LimitScope.RESOURCE, timedelta(days=365), max_amount=Decimal("100")),
            ),
            approval=ApprovalRequirement("refunds", authority=frozenset({"refund_approver"})),
            handler=issue_refund,
            verifier=refund_landed,
            reconciler=did_it_land,
        ),
    )

"""What an agent can do: look at one fee, and refund it once a person agrees.

A capability is narrow on purpose. There is no "call the core banking API" here, because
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

from .facts import Bank

FEE = ArgumentSpec("fee_id", ArgumentType.STRING, "The fee", pattern=r"FEE-\d{4}")
CUSTOMER = ArgumentSpec("customer_id", ArgumentType.STRING, "Who was charged", pattern=r"CUS-\d{4}")


def capabilities(bank: Bank) -> tuple[Capability, ...]:
    """Both capabilities, bound to one system of record."""

    def read_fee(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        fee = bank.fee(intent.resource, intent.subject)
        if fee is None:
            raise NotExecuted("this customer has no such fee")
        return CapabilityResult(
            {"name": fee.name, "email": fee.email, "paid": fee.paid},
            subject=fee.customer,
        )

    def refund_fee(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        key, fee_id, amount = intent.idempotency_key, intent.resource, intent.amount
        if key is None or fee_id is None or amount is None:
            raise NotExecuted("part of the request is missing")
        if bank.fee(fee_id, intent.subject) is None:
            raise NotExecuted("this customer has no such fee")
        if not bank.refund(key, fee_id, amount):
            # NotExecuted is a promise that nothing happened. Any other error means
            # "it may have", and somebody has to look.
            raise NotExecuted("nothing was refunded: that is more than is left of the fee")
        return confirmation(key)

    def confirmation(key: str) -> CapabilityResult:
        return CapabilityResult({"status": "refunded"}, external_ref=f"refund/{key}")

    def refund_landed(intent: ActionIntent, result: CapabilityResult) -> bool:
        done = bank.refunds.get(intent.idempotency_key or "")
        return done is not None and (done.fee_id, done.amount) == (intent.resource, intent.amount)

    def did_it_land(intent: ActionIntent, key: str | None) -> CapabilityResult | bool | None:
        if key is None:
            return None
        return confirmation(key) if key in bank.refunds else False

    return (
        Capability(
            id="fee.read",
            version="1",
            owner="Head of Client Service",
            domain="fee_service",
            summary="Read one fee on a customer's account",
            touches=Touches.NOTHING,
            risk_tier=RiskTier.R1_INTERNAL_READ,
            arguments=(FEE, CUSTOMER),
            bindings=ArgumentBindings(resource="fee_id", subject="customer_id"),
            # Labelled values reach the agent as tokens. It can pass one on, not read it.
            outputs=(
                OutputSpec("name", "npi"),
                OutputSpec("email", "npi"),
                OutputSpec("paid", OPEN),
            ),
            labels=frozenset({"npi"}),
            handler=read_fee,
        ),
        Capability(
            id="fee.refund",
            version="1",
            owner="Head of Client Service",
            domain="fee_service",
            summary="Refund part or all of a fee",
            touches=Touches.MONEY,
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
            arguments=(FEE, CUSTOMER, ArgumentSpec("amount", ArgumentType.DECIMAL, "In dollars")),
            bindings=ArgumentBindings(
                resource="fee_id", subject="customer_id", amount="amount", fixed_currency="USD"
            ),
            outputs=(OutputSpec("status", OPEN),),
            irreversible=True,
            max_amount=Decimal("100"),
            # Without this, ten small refunds would get past a limit on one large one.
            limits=(
                Limit(LimitScope.SUBJECT, timedelta(days=30), max_amount=Decimal("150")),
                Limit(LimitScope.RESOURCE, timedelta(days=365), max_amount=Decimal("100")),
            ),
            approval=ApprovalRequirement("fees", authority=frozenset({"fee_refund_approver"})),
            handler=refund_fee,
            verifier=refund_landed,
            reconciler=did_it_land,
        ),
    )

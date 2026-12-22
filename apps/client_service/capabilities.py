"""What the agent may ask for, as typed capabilities.

Every value policy bounds comes from an argument. Nothing here checks who may do
what: that is in ``policy.json`` and in the profile's guardrails.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import timedelta
from decimal import Decimal
from typing import Any, Final

from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.human import ApprovalRequirement
from causeway.contracts.identity import AuthStrength
from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.risk import RiskTier
from causeway.errors import NotExecuted, ValidationFailed
from causeway.registry.capability import (
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
    OutputSpec,
)

from .facts import Bank, BankDetails

DISPUTE: Final = "dispute.open"
CREDIT: Final = "dispute.provisional_credit"
PAYEE: Final = "payee.set_up"
WIRE: Final = "wire.release"
MESSAGE: Final = "message.send"
RESEARCH: Final = "research.lookup"
RESTRICTED: Final = "restricted.case_action"
"""Anything about the financial crime team's records. The name says no more than that,
because capability names appear in evidence many people can read."""

DAY: Final = timedelta(days=1)
MONTH: Final = timedelta(days=30)

CONTACT: Final = frozenset({"npi", "email", "us_phone"})

_REPORT_WORDS = re.compile(
    r"\bs\W?a\W?r\W?s?\b|suspicious\W+(?:activity|transaction)s?\W+(?:report|filing)|\bfin\W?cen\b"
    r"|money\W+laundering",
    re.IGNORECASE,
)


def refuse_report_talk(text: str) -> None:
    """Refuse a customer message that talks about suspicious activity reports.

    It looks only at the words. It never looks anything up, so the answer is the same
    for every customer and says nothing about whether a report exists.
    """
    if _REPORT_WORDS.search(text):
        raise ValidationFailed("the text covers a subject this channel does not carry")


def _clean_message(arguments: Mapping[str, Any]) -> None:
    refuse_report_talk(str(arguments["body"]))


def _positive(arguments: Mapping[str, Any]) -> None:
    amount: Decimal = arguments["amount"]
    if amount <= 0:
        raise ValidationFailed("an amount must be above zero")
    if amount != amount.quantize(Decimal("0.01")):
        raise ValidationFailed("an amount has at most two decimal places")


def _id(name: str, prefix: str, description: str) -> ArgumentSpec:
    return ArgumentSpec(
        name, ArgumentType.STRING, description, pattern=rf"{prefix}-[a-z0-9]{{3,12}}"
    )


CUSTOMER = _id("customer_id", "cust", "The customer")


def _never(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    raise NotExecuted("no code exists for this")


def ending(details: BankDetails) -> str:
    """An account number as a reviewer needs it: enough to compare, not to copy."""
    return f"ending {details.account_number[-4:]}"


def capabilities(bank: Bank) -> tuple[Capability, ...]:
    """Every capability of the app, over one bank."""

    def open_dispute(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        dispute = bank.open_dispute(
            str(intent.subject), str(intent.resource), intent.idempotency_key
        )
        return CapabilityResult(
            {
                "dispute_id": dispute.id,
                "regime": dispute.regime,
                "amount": str(dispute.amount),
                "first_deadline": dispute.first_deadline.isoformat(),
                "final_deadline": dispute.final_deadline.isoformat(),
                "in_time": dispute.in_time,
            },
            dispute.id,
        )

    def give_credit(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        ref = bank.credit(
            str(intent.resource), intent.amount or Decimal(0), intent.idempotency_key
        )
        return CapabilityResult({"credit_id": ref}, ref)

    def set_up_payee(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        given = intent.arguments
        ref, version = bank.set_payee(
            str(intent.subject),
            str(intent.resource),
            BankDetails(given["payee_name"], given["routing_number"], given["account_number"]),
            intent.idempotency_key,
        )
        return CapabilityResult({"payee_version": version}, ref)

    def release_wire(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        ref = bank.wire(
            str(intent.subject),
            str(intent.resource),
            intent.arguments["payee_version"],
            intent.amount or Decimal(0),
            intent.idempotency_key,
        )
        return CapabilityResult({"wire_id": ref}, ref)

    def send_message(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        ref = bank.message(
            str(intent.subject), intent.arguments["body"], intent.idempotency_key
        )
        return CapabilityResult({"message_id": ref}, ref)

    def look_up(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        issuer = bank.issuers.get(str(intent.resource))
        if issuer is None:
            return CapabilityResult({"rating": "not covered", "summary": ""})
        # Fetch only what was granted, so an unasked deal note never leaves the source.
        wanted = grant.fields or frozenset()
        found = {"rating": issuer.rating, "summary": issuer.summary}
        if "deal_note" in wanted:
            found["deal_note"] = issuer.deal_note or "none"
        return CapabilityResult({k: v for k, v in found.items() if k in wanted})

    def show_credit(intent: ActionIntent) -> dict[str, str]:
        dispute = bank.disputes[str(intent.resource)]
        return {
            "disputed amount": f"{dispute.amount} USD",
            "credit due by": dispute.first_deadline.isoformat(),
        }

    def show_payee(intent: ActionIntent) -> dict[str, str]:
        old = bank.payees.get(str(intent.resource))
        return {
            "bank details today": f"{old.details.name}, account {ending(old.details)}"
            if old
            else "none, this is a new payee",
        }

    def show_wire(intent: ActionIntent) -> dict[str, str]:
        payee = bank.payees[str(intent.resource)]
        return {
            "payee": payee.details.name,
            "account": ending(payee.details),
            "call-back": payee.callback_ref or "none",
        }

    def landed(operation: str) -> Any:
        def check(intent: ActionIntent, key: str | None) -> bool | None:
            return None if bank.down else bank.landed(operation, key)

        return check

    return (
        # causeway: allow CWL203 -- a customer's notice is recorded at once, not after a review
        # causeway: allow CWL206 -- the credit it makes possible needs a manager of its own
        Capability(
            id=DISPUTE,
            version="1",
            owner="dispute-operations",
            domain="servicing",
            summary="Open a dispute on a customer's transaction",
            risk_tier=RiskTier.R2_REVERSIBLE_WRITE,
            arguments=(
                CUSTOMER,
                _id("transaction_id", "txn", "The disputed transaction"),
                ArgumentSpec(
                    "reason",
                    ArgumentType.ENUM,
                    "What the customer says went wrong",
                    choices=("unauthorised", "wrong_amount", "duplicate", "not_received"),
                ),
                ArgumentSpec(
                    "statement",
                    ArgumentType.STRING,
                    "The customer's account of it, in their words",
                    max_length=2000,
                    accepts_labels=CONTACT,
                    free_text=True,
                ),
            ),
            bindings=ArgumentBindings(subject="customer_id", resource="transaction_id"),
            outputs=(
                OutputSpec("dispute_id"),
                OutputSpec("regime"),
                OutputSpec("amount", label="npi"),
                OutputSpec("first_deadline"),
                OutputSpec("final_deadline"),
                OutputSpec("in_time"),
            ),
            labels=frozenset({"npi"}),
            handler=open_dispute,
            verifier=lambda intent, result: result.external_ref in bank.disputes,
            reconciler=landed("dispute"),
            irreversible=True,  # The notice starts a legal clock. Nothing un-receives it.
            required_auth_strength=AuthStrength.MULTI_FACTOR,
        ),
        Capability(
            id=CREDIT,
            version="1",
            owner="dispute-operations",
            domain="servicing",
            summary="Give a customer provisional credit while a dispute is investigated",
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
            arguments=(
                CUSTOMER,
                _id("dispute_id", "dsp", "The open dispute"),
                ArgumentSpec(
                    "amount",
                    ArgumentType.DECIMAL,
                    "Credit in US dollars",
                    accepts_labels=frozenset({"npi"}),
                ),
            ),
            bindings=ArgumentBindings(
                subject="customer_id", resource="dispute_id", amount="amount", fixed_currency="USD"
            ),
            outputs=(OutputSpec("credit_id"),),
            labels=frozenset({"npi"}),
            handler=give_credit,
            verifier=lambda intent, result: result.external_ref in bank.credits,
            reconciler=landed("credit"),
            preview=show_credit,
            semantic_validators=(_positive,),
            irreversible=True,  # Taking it back needs a finding and a notice to the customer.
            max_amount=Decimal(500),
            currencies=frozenset({"USD"}),
            limits=(
                Limit(LimitScope.RESOURCE, timedelta(days=365), max_count=1),
                Limit(LimitScope.SUBJECT, MONTH, max_amount=Decimal(1000)),
                Limit(LimitScope.PRINCIPAL, DAY, max_amount=Decimal(5000)),
            ),
            required_auth_strength=AuthStrength.MULTI_FACTOR,
            approval=ApprovalRequirement("dispute-review", frozenset({"dispute-manager"})),
        ),
        # causeway: allow CWL206 -- it reads the customer's request and never writes one
        # causeway: allow CWL209 -- names have spaces, and must equal the customer's signed request
        Capability(
            id=PAYEE,
            version="1",
            owner="payment-operations",
            domain="payments",
            summary="Set up or change a payee's bank details",
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
            arguments=(
                CUSTOMER,
                _id("payee_id", "pye", "The payee"),
                ArgumentSpec(
                    "payee_name",
                    ArgumentType.STRING,
                    "Name on the account",
                    pattern=r"[A-Za-z0-9 .,&'-]{2,80}",
                    accepts_labels=frozenset({"npi"}),
                ),
                ArgumentSpec(
                    "routing_number",
                    ArgumentType.STRING,
                    "Bank routing number",
                    pattern=r"\d{9}",
                    accepts_labels=frozenset({"aba_routing"}),
                ),
                ArgumentSpec(
                    "account_number",
                    ArgumentType.STRING,
                    "Account number",
                    pattern=r"\d{6,17}",
                    accepts_labels=frozenset({"account_number"}),
                ),
            ),
            bindings=ArgumentBindings(subject="customer_id", resource="payee_id"),
            outputs=(OutputSpec("payee_version"),),
            labels=frozenset({"npi", "account_number"}),
            handler=set_up_payee,
            verifier=lambda intent, result: intent.resource in bank.payees,
            reconciler=landed("payee"),
            preview=show_payee,
            irreversible=True,
            required_auth_strength=AuthStrength.MULTI_FACTOR,
            approval=ApprovalRequirement("payee-review", frozenset({"payee-approver"})),
            conflicts_with=frozenset({WIRE}),
            writes_facts=frozenset({"payee_on_file", "payee_callback_done"}),
        ),
        Capability(
            id=WIRE,
            version="1",
            owner="payment-operations",
            domain="payments",
            summary="Send a wire from a customer's account to a payee",
            risk_tier=RiskTier.R4_HIGH_CONSEQUENCE,
            arguments=(
                CUSTOMER,
                _id("payee_id", "pye", "The payee"),
                ArgumentSpec(
                    "payee_version",
                    ArgumentType.INTEGER,
                    "Version of the payee's bank details that is being paid",
                ),
                ArgumentSpec("amount", ArgumentType.DECIMAL, "Payment in US dollars"),
            ),
            bindings=ArgumentBindings(
                subject="customer_id", resource="payee_id", amount="amount", fixed_currency="USD"
            ),
            outputs=(OutputSpec("wire_id"),),
            labels=frozenset({"npi"}),
            handler=release_wire,
            verifier=lambda intent, result: result.external_ref in bank.wires,
            reconciler=landed("wire"),
            preview=show_wire,
            semantic_validators=(_positive,),
            irreversible=True,
            max_amount=Decimal(50000),
            currencies=frozenset({"USD"}),
            limits=(
                Limit(LimitScope.RESOURCE, DAY, max_amount=Decimal(50000)),
                Limit(LimitScope.SUBJECT, DAY, max_amount=Decimal(75000)),
            ),
            required_auth_strength=AuthStrength.STEP_UP,
            approval=ApprovalRequirement("wire-review", frozenset({"wire-approver"}), quorum=2),
            conflicts_with=frozenset({PAYEE}),
        ),
        # causeway: allow CWL202 -- the principal reads the full text in the packet
        Capability(
            id=MESSAGE,
            version="1",
            owner="client-communications",
            domain="communications",
            summary="Send a customer a written message",
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
            arguments=(
                CUSTOMER,
                _id("piece_id", "pce", "The communication this is a copy of"),
                ArgumentSpec(
                    "channel",
                    ArgumentType.ENUM,
                    "Where it is delivered",
                    choices=("secure_inbox",),
                ),
                ArgumentSpec(
                    "body",
                    ArgumentType.STRING,
                    "The full text the customer will read",
                    max_length=4000,
                    accepts_labels=frozenset({"npi"}),
                    free_text=True,
                ),
            ),
            bindings=ArgumentBindings(
                subject="customer_id", resource="piece_id", destination="channel"
            ),
            outputs=(OutputSpec("message_id"),),
            labels=frozenset({"npi"}),
            handler=send_message,
            verifier=lambda intent, result: result.external_ref in bank.messages,
            reconciler=landed("message"),
            semantic_validators=(_clean_message,),
            irreversible=True,
            destinations=frozenset({"secure_inbox"}),
            # Above 25 recipients in 30 days it is a retail communication, which has
            # content and filing rules this capability does not cover.
            limits=(Limit(LimitScope.RESOURCE, MONTH, max_count=25),),
            required_auth_strength=AuthStrength.MULTI_FACTOR,
            approval=ApprovalRequirement(
                "communications-review", frozenset({"registered-principal"})
            ),
        ),
        Capability(
            id=RESEARCH,
            version="1",
            owner="research",
            domain="research",
            summary="Look up what the firm holds on an issuer",
            risk_tier=RiskTier.R1_INTERNAL_READ,
            arguments=(
                _id("issuer_id", "iss", "The issuer"),
                ArgumentSpec(
                    "fields",
                    ArgumentType.STRING_LIST,
                    "Which parts to return",
                    choices=("rating", "summary", "deal_note"),
                ),
            ),
            bindings=ArgumentBindings(resource="issuer_id", fields="fields"),
            outputs=(
                OutputSpec("rating"),
                OutputSpec("summary"),
                OutputSpec("deal_note", label="mnpi"),
            ),
            handler=look_up,
            required_auth_strength=AuthStrength.MULTI_FACTOR,
        ),
        Capability(
            id=RESTRICTED,
            version="1",
            owner="financial-crime",
            domain="restricted",
            summary="Read, file or mention a record of the financial crime team",
            risk_tier=RiskTier.R5_PROHIBITED,
            arguments=(CUSTOMER,),
            bindings=ArgumentBindings(subject="customer_id"),
            handler=_never,
        ),
    )

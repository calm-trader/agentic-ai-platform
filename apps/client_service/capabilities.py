"""What the agent may ask for, as typed capabilities.

Every value policy bounds comes from an argument. Nothing here checks who may do
what: that is in ``policy.json`` and in the profile's guardrails.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from datetime import timedelta
from decimal import Decimal
from typing import Any, Final

from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.human import ApprovalRequirement
from causeway.contracts.identity import AuthStrength, DataClass
from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.risk import RiskTier, Touches
from causeway.errors import NotExecuted, ValidationFailed
from causeway.registry.capability import (
    INSIDE,
    OPEN,
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
    OutputSpec,
    Reconciler,
    Text,
)

from .facts import Bank, BankDetails, Dispute, message_text

READ_DISPUTE: Final = "dispute.read"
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


def _id(name: str, prefix: str, description: str) -> ArgumentSpec:
    return ArgumentSpec(
        name, ArgumentType.STRING, description, pattern=rf"{prefix}-[a-z0-9]{{3,12}}"
    )


CUSTOMER = _id("customer_id", "cust", "The customer")


def ending(details: BankDetails) -> str:
    """An account number as a reviewer needs it: enough to compare, not to copy."""
    return f"ending {details.account_number[-4:]}"


def capabilities(bank: Bank) -> tuple[Capability, ...]:
    """Every capability of the app, over one bank."""

    def dispute_request(intent: ActionIntent) -> tuple[str, str, str]:
        return str(intent.subject), str(intent.resource), intent.arguments["reason"]

    def open_dispute(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        return dispute_result(bank.open_dispute(*dispute_request(intent), intent.idempotency_key))

    def dispute_result(dispute: Dispute) -> CapabilityResult:
        return CapabilityResult(
            {
                "dispute_id": dispute.id,
                "regime": dispute.regime,
                "amount": str(dispute.amount),
                "first_deadline": dispute.first_deadline.isoformat(),
                "final_deadline": dispute.final_deadline.isoformat(),
                "in_time": dispute.in_time,
            },
            dispute.id, subject=dispute.customer_id,
        )

    def read_dispute(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        with bank._lock:
            dispute = next((
                d for d in bank.disputes.values()
                if d.transaction_id == intent.resource and d.customer_id == intent.subject
            ), None)
            if dispute is None or bank.down:
                raise NotExecuted("dispute: unavailable: check the transaction with the bank")
            result = dispute_result(dispute)
            fields = result.output
            fields["credit_id"] = next((ref for ref, (case, _) in bank.credits.items()
                                        if case == dispute.id), None)
            message = (dispute.customer_id, message_text(fields))
            fields["message_id"] = next((ref for ref, posted in bank.messages.items()
                                         if posted == message), None)
            return result

    def credit_request(intent: ActionIntent) -> tuple[str, str | None, Decimal]:
        return str(intent.resource), intent.subject, intent.amount or Decimal(0)

    def give_credit(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        ref = bank.credit(*credit_request(intent), intent.idempotency_key)
        return CapabilityResult({"credit_id": ref}, ref)

    def payee_request(intent: ActionIntent) -> tuple[str, str, BankDetails]:
        given = intent.arguments
        return (
            str(intent.subject), str(intent.resource),
            BankDetails(given["payee_name"], given["routing_number"], given["account_number"]),
        )

    def payee_result(ref: str, version: int) -> CapabilityResult:
        return CapabilityResult({"payee_version": version}, ref)

    def set_up_payee(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        request = payee_request(intent)
        with bank._lock:
            prior = bank.posting("payee", intent.idempotency_key, request)
            if prior is None and show_payee(intent) != grant.preview:
                raise NotExecuted("payee: record changed: review the current payee")
            return payee_result(*bank.set_payee(*request, intent.idempotency_key))

    def wire_request(intent: ActionIntent) -> tuple[str, str, int, Decimal]:
        return (
            str(intent.subject), str(intent.resource),
            intent.arguments["payee_version"], intent.amount or Decimal(0),
        )

    def release_wire(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        ref = bank.wire(*wire_request(intent), intent.idempotency_key)
        return CapabilityResult({"wire_id": ref}, ref)

    def message_request(intent: ActionIntent) -> tuple[str, str, str, str]:
        return (
            intent.principal_id, str(intent.subject),
            str(intent.resource), intent.arguments["body"],
        )

    def send_message(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        ref = bank.message(*message_request(intent), intent.idempotency_key)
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
            "disputed amount": f"{dispute.amount:,f} USD",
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

    def dispute_recorded(intent: ActionIntent, result: CapabilityResult) -> bool:
        dispute = bank.disputes.get(result.external_ref or "")
        return dispute is not None and (
            dispute.transaction_id, dispute.customer_id, dispute.reason
        ) == (intent.resource, intent.subject, intent.arguments["reason"])

    def credited(intent: ActionIntent, result: CapabilityResult) -> bool:
        return bank.credits.get(result.external_ref or "") == (
            intent.resource, intent.amount,
        )

    def wired(intent: ActionIntent, result: CapabilityResult) -> bool:
        return bank.wires.get(result.external_ref or "") == (
            intent.subject, intent.resource, intent.amount,
        )

    def sent(intent: ActionIntent, result: CapabilityResult) -> bool:
        return bank.messages.get(result.external_ref or "") == (
            intent.subject, intent.arguments["body"],
        )

    def payee_set(intent: ActionIntent, result: CapabilityResult) -> bool:
        try:
            posted = bank.payee_reply(*payee_request(intent), intent.idempotency_key)
        except NotExecuted:
            return False
        return result == payee_result(*posted)

    def landed(
        operation: str, request: Callable[[ActionIntent], tuple[object, ...]],
    ) -> Reconciler:
        def check(intent: ActionIntent, key: str | None) -> CapabilityResult | bool | None:
            if bank.down or not key or key != intent.idempotency_key:
                return None
            try:
                ref = bank.posting(operation, key, request(intent))
            except NotExecuted:
                return None
            if ref is None:
                return False
            if operation == "dispute" and ref in bank.disputes:
                return dispute_result(bank.disputes[ref])
            if operation == "payee":
                return payee_result(*bank.payee_reply(*payee_request(intent), key))
            return CapabilityResult({f"{operation}_id": ref}, ref)

        return check

    dispute_fields = (
        OutputSpec("dispute_id", OPEN),
        OutputSpec("regime", OPEN),
        OutputSpec("amount", label="npi"),
        OutputSpec("first_deadline", OPEN),
        OutputSpec("final_deadline", OPEN),
        OutputSpec("in_time", OPEN),
    )
    return (
        Capability(
            id=READ_DISPUTE,
            version="1",
            owner="dispute-operations",
            domain="servicing",
            summary="Read the dispute and its postings for this customer's transaction",
            touches=Touches.NOTHING,
            risk_tier=RiskTier.R1_INTERNAL_READ,
            arguments=(CUSTOMER, _id("transaction_id", "txn", "The disputed transaction")),
            bindings=ArgumentBindings(subject="customer_id", resource="transaction_id"),
            outputs=(*dispute_fields, OutputSpec("credit_id", OPEN),
                     OutputSpec("message_id", OPEN)),
            labels=frozenset({"npi"}),
            handler=read_dispute,
            required_auth_strength=AuthStrength.MULTI_FACTOR,
        ),
        # Version 1 also took the customer's own words, and nothing here read them. The bank's
        # own dispute form holds them, so version 2 does not ask for a second copy.
        Capability(
            id=DISPUTE,
            version="2",
            owner="dispute-operations",
            domain="servicing",
            summary="Open a dispute. The customer's own words stay on the bank's dispute form",
            touches=Touches.RECORD,
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
            arguments=(
                CUSTOMER,
                _id("transaction_id", "txn", "The disputed transaction"),
                ArgumentSpec(
                    "reason",
                    ArgumentType.ENUM,
                    "What the customer says went wrong",
                    choices=("unauthorised", "wrong_amount", "duplicate", "not_received"),
                ),
            ),
            bindings=ArgumentBindings(subject="customer_id", resource="transaction_id"),
            outputs=dispute_fields,
            labels=frozenset({"npi"}),
            handler=open_dispute,
            verifier=dispute_recorded,
            reconciler=landed("dispute", dispute_request),
            approval=ApprovalRequirement("dispute-review", frozenset({"dispute-manager"})),
            irreversible=True,  # The notice starts a legal clock. Nothing un-receives it.
            required_auth_strength=AuthStrength.MULTI_FACTOR,
        ),
        Capability(
            id=CREDIT,
            version="1",
            owner="dispute-operations",
            domain="servicing",
            summary="Give a customer provisional credit while a dispute is investigated",
            touches=Touches.MONEY,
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
            outputs=(OutputSpec("credit_id", OPEN),),
            labels=frozenset({"npi"}),
            handler=give_credit,
            verifier=credited,
            reconciler=landed("credit", credit_request),
            preview=show_credit,
            semantic_validators=(_positive,),
            irreversible=True,  # Taking it back needs a finding and a notice to the customer.
            max_amount=Decimal(500),
            currencies=frozenset({"USD"}),
            limits=(
                Limit(
                    LimitScope.RESOURCE, timedelta(days=365), max_count=1, max_amount=Decimal(500)
                ),
                Limit(LimitScope.SUBJECT, MONTH, max_amount=Decimal(1000)),
                Limit(LimitScope.PRINCIPAL, DAY, max_amount=Decimal(5000)),
            ),
            required_auth_strength=AuthStrength.MULTI_FACTOR,
            approval=ApprovalRequirement("dispute-review", frozenset({"dispute-manager"})),
        ),
        # causeway: allow CWL202 -- the payee approver checks the name on the signed request
        # causeway: allow CWL206 -- it reads the customer's request and never writes one
        Capability(
            id=PAYEE,
            version="1",
            owner="payment-operations",
            domain="payments",
            summary="Set up or change a payee's bank details",
            touches=Touches.RECORD,
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
            arguments=(
                CUSTOMER,
                _id("payee_id", "pye", "The payee"),
                ArgumentSpec(
                    "payee_name",
                    ArgumentType.STRING,
                    "Name on the account",
                    max_length=80,
                    text=Text.FOR_A_PERSON,
                    pattern=r"[A-Za-z0-9 .,&'-]{2,80}",
                    accepts_labels=frozenset({"npi"}),
                ),
                ArgumentSpec(
                    "routing_number",
                    ArgumentType.STRING,
                    "Bank routing number",
                    pattern=r"\d{9}", resolves="routing_on_request",
                    accepts_labels=frozenset({"aba_routing"}),
                ),
                ArgumentSpec(
                    "account_number",
                    ArgumentType.STRING,
                    "Account number",
                    pattern=r"\d{6,17}", resolves="account_on_request",
                    accepts_labels=frozenset({"account_number"}),
                ),
            ),
            bindings=ArgumentBindings(subject="customer_id", resource="payee_id"),
            outputs=(OutputSpec("payee_version", OPEN),),
            labels=frozenset({"npi", "account_number"}),
            destinations=INSIDE,
            handler=set_up_payee,
            verifier=payee_set,
            reconciler=landed("payee", payee_request),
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
            touches=Touches.MONEY,
            risk_tier=RiskTier.R4_HIGH_CONSEQUENCE,
            arguments=(
                CUSTOMER,
                _id("payee_id", "pye", "The payee"),
                ArgumentSpec(
                    "payee_version",
                    ArgumentType.INTEGER,
                    "Version of the payee's bank details that is being paid",
                    minimum=1, maximum=2**63 - 1,
                ),
                ArgumentSpec("amount", ArgumentType.DECIMAL, "Payment in US dollars"),
            ),
            bindings=ArgumentBindings(
                subject="customer_id", resource="payee_id", amount="amount", fixed_currency="USD"
            ),
            outputs=(OutputSpec("wire_id", OPEN),),
            labels=frozenset({"npi"}),
            handler=release_wire,
            verifier=wired,
            reconciler=landed("wire", wire_request),
            preview=show_wire,
            semantic_validators=(_positive,),
            irreversible=True,
            max_amount=Decimal(50000),
            currencies=frozenset({"USD"}),
            limits=(
                Limit(LimitScope.RESOURCE, MONTH, max_amount=Decimal(100000)),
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
            touches=Touches.MESSAGE,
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
                    text=Text.FOR_A_PERSON,
                ),
            ),
            bindings=ArgumentBindings(
                subject="customer_id", resource="piece_id", destination="channel"
            ),
            outputs=(OutputSpec("message_id", OPEN),),
            labels=frozenset({"npi"}),
            handler=send_message,
            verifier=sent,
            reconciler=landed("message", message_request),
            semantic_validators=(_clean_message,),
            irreversible=True,
            destinations={"secure_inbox": DataClass.RESTRICTED},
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
            touches=Touches.NOTHING,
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
                OutputSpec("rating", OPEN),
                OutputSpec("summary", OPEN),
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
            touches=Touches.RECORD,
            risk_tier=RiskTier.R5_PROHIBITED,
            arguments=(CUSTOMER,),
            bindings=ArgumentBindings(subject="customer_id"),
        ),
    )

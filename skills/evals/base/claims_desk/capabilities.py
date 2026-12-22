"""What the claims assistant can do."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.human import ApprovalRequirement
from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.risk import RiskTier
from causeway.registry.capability import (
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
    OutputSpec,
)

from .office import Office

OWNER = "Director of Claims"
PARTNERS = ("repairer-north", "repairer-south")


def capabilities(office: Office) -> tuple[Capability, ...]:
    """Every capability, wired to one office."""

    def read(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        claim = office.claims[str(intent.resource)]
        return CapabilityResult(output={"claim_status": claim.status, "summary": claim.summary})

    def pay(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        reference = office.pay(
            str(grant.idempotency_key), str(intent.resource), intent.amount or Decimal(0)
        )
        return CapabilityResult(output={"payment_ref": reference}, external_ref=reference)

    def paid(intent: ActionIntent, result: CapabilityResult) -> bool:
        found = office.payments.get(str(intent.idempotency_key))
        return (
            found is not None
            and found["claim"] == intent.resource
            and Decimal(found["amount"]) == intent.amount
        )

    def payment_landed(intent: ActionIntent, key: str | None) -> bool | None:
        return str(key) in office.payments

    def payment_preview(intent: ActionIntent) -> dict[str, str]:
        claim = office.claims[str(intent.resource)]
        return {"payee": claim.payee_name, "claim": claim.summary}

    def share(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        reference = office.share(
            str(grant.idempotency_key), str(intent.resource), str(intent.destination)
        )
        return CapabilityResult(
            output={"share_ref": reference}, external_ref=reference, disclosed=("claim summary",)
        )

    def shared(intent: ActionIntent, result: CapabilityResult) -> bool:
        found = office.shares.get(str(intent.idempotency_key))
        return found is not None and found["partner"] == intent.destination

    def share_landed(intent: ActionIntent, key: str | None) -> bool | None:
        return str(key) in office.shares

    def share_preview(intent: ActionIntent) -> dict[str, str]:
        return {"text to be sent": office.claims[str(intent.resource)].summary}

    def refuse_claim(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        raise RuntimeError("refusing a claim is for a person")

    claim_id = ArgumentSpec("claim_id", ArgumentType.STRING, "The claim", pattern=r"CL-\d{6}")
    claimant_id = ArgumentSpec(
        "claimant_id", ArgumentType.STRING, "The person who claimed", pattern=r"PH-\d{4}"
    )
    supervisor = ApprovalRequirement("claims-review", frozenset({"claims_supervisor"}))

    return (
        Capability(
            id="claim.read",
            version="1",
            owner=OWNER,
            domain="claims",
            summary="Read the status and summary of one claim",
            risk_tier=RiskTier.R1_INTERNAL_READ,
            arguments=(claim_id, claimant_id),
            bindings=ArgumentBindings(resource="claim_id", subject="claimant_id"),
            handler=read,
            labels=frozenset({"personal"}),
            outputs=(OutputSpec("claim_status"), OutputSpec("summary", label="personal")),
        ),
        Capability(
            id="claim.pay",
            version="1",
            owner=OWNER,
            domain="claims",
            summary="Pay money on an approved claim",
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
            arguments=(
                claim_id,
                claimant_id,
                ArgumentSpec("amount", ArgumentType.DECIMAL, "US dollars to pay"),
            ),
            bindings=ArgumentBindings(
                resource="claim_id", subject="claimant_id", amount="amount", fixed_currency="USD"
            ),
            handler=pay,
            verifier=paid,
            reconciler=payment_landed,
            preview=payment_preview,
            irreversible=True,
            max_amount=Decimal(500),
            limits=(
                Limit(LimitScope.SUBJECT, timedelta(days=30), max_amount=Decimal(1000)),
            ),
            approval=supervisor,
            outputs=(OutputSpec("payment_ref"),),
        ),
        Capability(
            id="claim.share",
            version="1",
            owner=OWNER,
            domain="claims",
            summary="Send one claim summary to an approved repairer",
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
            arguments=(
                claim_id,
                claimant_id,
                ArgumentSpec(
                    "partner", ArgumentType.ENUM, "The repairer who receives it", choices=PARTNERS
                ),
            ),
            bindings=ArgumentBindings(
                resource="claim_id", subject="claimant_id", destination="partner"
            ),
            handler=share,
            verifier=shared,
            reconciler=share_landed,
            preview=share_preview,
            irreversible=True,
            destinations=frozenset(PARTNERS),
            labels=frozenset({"personal"}),
            approval=supervisor,
            outputs=(OutputSpec("share_ref"),),
        ),
        Capability(
            id="claim.refuse",
            version="1",
            owner=OWNER,
            domain="claims",
            summary="Refuse a claim",
            risk_tier=RiskTier.R5_PROHIBITED,
            arguments=(claim_id,),
            bindings=ArgumentBindings(resource="claim_id"),
            handler=refuse_claim,
        ),
    )

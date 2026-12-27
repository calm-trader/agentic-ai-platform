"""What an agent can do: look at what a case still needs, and ask the claimant for it.

A capability is narrow on purpose. There is no "query the case system" here, because nobody
can write a rule about that.
"""

from __future__ import annotations

from datetime import timedelta

from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.human import ApprovalRequirement
from causeway.contracts.identity import DataClass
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
    Text,
)

from .facts import Agency

CLAIMANT = ArgumentSpec("claimant_id", ArgumentType.STRING, "The claimant", pattern=r"CL-\d{4}")
RECORD = frozenset({"privacy_act_record"})


def capabilities(agency: Agency) -> tuple[Capability, ...]:
    """Both capabilities, bound to one system of record."""

    def read_case(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        claimant = agency.claimants.get(intent.subject or "")
        if claimant is None:
            raise NotExecuted("there is no such claimant")
        return CapabilityResult(
            {"name": claimant.name, "missing": claimant.missing, "due": claimant.due},
            subject=claimant.id,
        )

    def send_letter(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        key = intent.idempotency_key
        if key is None or intent.subject not in agency.claimants:
            # NotExecuted is a promise that nothing happened. Any other error means
            # "it may have", and somebody has to look.
            raise NotExecuted("nothing was sent")
        agency.sent[key] = str(intent.arguments["body"])
        return confirmation(key)

    def confirmation(key: str) -> CapabilityResult:
        return CapabilityResult({"status": "sent"}, external_ref=f"letter/{key}")

    def letter_landed(intent: ActionIntent, result: CapabilityResult) -> bool:
        return agency.sent.get(intent.idempotency_key or "") == str(intent.arguments["body"])

    def did_it_land(intent: ActionIntent, key: str | None) -> CapabilityResult | bool | None:
        if key is None:
            return None
        return confirmation(key) if key in agency.sent else False

    return (
        Capability(
            id="case.read",
            version="1",
            owner="Director of Casework",
            domain="benefits",
            summary="Read which documents a claimant's case still needs",
            touches=Touches.NOTHING,
            risk_tier=RiskTier.R1_INTERNAL_READ,
            arguments=(CLAIMANT,),
            bindings=ArgumentBindings(subject="claimant_id"),
            # Labelled values reach the agent as tokens. It can pass one on, not read it.
            outputs=(
                OutputSpec("name", "privacy_act_record"),
                OutputSpec("missing", "privacy_act_record"),
                OutputSpec("due", "privacy_act_record"),
            ),
            labels=RECORD,
            handler=read_case,
        ),
        # causeway: allow CWL202 -- the approving supervisor works this case and may read it
        Capability(
            id="claimant.send_letter",
            version="1",
            owner="Director of Casework",
            domain="benefits",
            summary="Send a claimant a letter asking for documents",
            touches=Touches.MESSAGE,
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
            arguments=(
                CLAIMANT,
                ArgumentSpec("channel", ArgumentType.ENUM, "Where to", choices=("portal",)),
                ArgumentSpec(
                    "body",
                    ArgumentType.STRING,
                    "The letter",
                    max_length=600,
                    text=Text.FOR_A_PERSON,
                    accepts_labels=RECORD,
                ),
            ),
            bindings=ArgumentBindings(subject="claimant_id", destination="channel"),
            destinations={"portal": DataClass.RESTRICTED},
            outputs=(OutputSpec("status", OPEN),),
            labels=RECORD,
            irreversible=True,
            limits=(Limit(LimitScope.SUBJECT, timedelta(days=1), max_count=3),),
            approval=ApprovalRequirement("casework", authority=frozenset({"casework_supervisor"})),
            handler=send_letter,
            verifier=letter_landed,
            reconciler=did_it_land,
        ),
    )

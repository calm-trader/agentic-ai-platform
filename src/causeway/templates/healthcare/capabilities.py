"""What an agent can do: look at a patient's next visit, and write to them about it.

A capability is narrow on purpose. There is no "query the chart" here, because nobody
can write a rule about that.
"""

from __future__ import annotations

from datetime import timedelta

from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.human import ApprovalRequirement
from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.risk import RiskTier
from causeway.errors import NotExecuted
from causeway.registry.capability import (
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
    OutputSpec,
)

from .facts import Clinic

PATIENT = ArgumentSpec("patient_id", ArgumentType.STRING, "The patient", pattern=r"PT-\d{4}")
PHI = frozenset({"phi"})


def capabilities(clinic: Clinic) -> tuple[Capability, ...]:
    """Both capabilities, bound to one system of record."""

    def read_visit(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        patient = clinic.patients.get(intent.subject or "")
        if patient is None:
            raise NotExecuted("there is no such patient")
        return CapabilityResult(
            {"name": patient.name, "next_visit": patient.next_visit, "prepare": patient.prepare}
        )

    def send_message(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        key = intent.idempotency_key
        if key is None or intent.subject not in clinic.patients:
            # NotExecuted is a promise that nothing happened. Any other error means
            # "it may have", and somebody has to look.
            raise NotExecuted("nothing was sent")
        clinic.sent[key] = str(intent.arguments["body"])
        return CapabilityResult({"status": "sent"}, external_ref=f"message/{key}")

    def message_landed(intent: ActionIntent, result: CapabilityResult) -> bool:
        return clinic.sent.get(intent.idempotency_key or "") == str(intent.arguments["body"])

    def did_it_land(intent: ActionIntent, key: str | None) -> bool | None:
        return (key or "") in clinic.sent

    return (
        Capability(
            id="visit.read",
            version="1",
            owner="Director of Patient Access",
            domain="patient_access",
            summary="Read when a patient's next visit is and how to prepare",
            risk_tier=RiskTier.R1_INTERNAL_READ,
            arguments=(PATIENT,),
            bindings=ArgumentBindings(subject="patient_id"),
            # Labelled values reach the agent as tokens. It can pass one on, not read it.
            outputs=(
                OutputSpec("name", "phi"),
                OutputSpec("next_visit", "phi"),
                OutputSpec("prepare", "phi"),
            ),
            labels=PHI,
            # No read waits for a person. This says who reviews one made in an emergency.
            approval=ApprovalRequirement("care-team", authority=frozenset({"charge_nurse"})),
            handler=read_visit,
        ),
        # causeway: allow CWL202 -- the approving charge nurse works this case and may read it
        Capability(
            id="patient.send_message",
            version="1",
            owner="Director of Patient Access",
            domain="patient_access",
            summary="Send a patient a message about their visit",
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
            arguments=(
                PATIENT,
                ArgumentSpec("channel", ArgumentType.ENUM, "Where to", choices=("portal",)),
                ArgumentSpec(
                    "body",
                    ArgumentType.STRING,
                    "The message",
                    max_length=600,
                    free_text=True,
                    accepts_labels=PHI,
                ),
            ),
            bindings=ArgumentBindings(subject="patient_id", destination="channel"),
            destinations=frozenset({"portal"}),
            outputs=(OutputSpec("status"),),
            labels=PHI,
            irreversible=True,
            limits=(Limit(LimitScope.SUBJECT, timedelta(days=1), max_count=3),),
            approval=ApprovalRequirement("care-team", authority=frozenset({"charge_nurse"})),
            handler=send_message,
            verifier=message_landed,
            reconciler=did_it_land,
        ),
    )

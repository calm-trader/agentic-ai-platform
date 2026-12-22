"""The six things an agent can ask this clinic to do.

Five can happen. The sixth, changing a medication order, is registered so that it is
refused by name and leaves a record, instead of looking like a typing mistake.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any, Final

from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.human import ApprovalRequirement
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

from .records import ClinicRecords, Source

DOMAIN: Final = "patient_access"
OWNER: Final = "Director of Patient Access"

READ_CHART: Final = "chart.read_summary"
READ_PART2: Final = "chart.read_part2_record"
SEND_MESSAGE: Final = "patient.send_portal_message"
RELEASE: Final = "records.release_to_third_party"
REFILL: Final = "medication.request_refill"
CHANGE_ORDER: Final = "medication.change_order"

PHI: Final = "phi"
PART2: Final = "phi.part2"

CHART_SECTIONS: Final = ("problems", "medications", "allergies", "recent_results")
RELEASABLE: Final = (*CHART_SECTIONS, "encounter_dates")
"""What the release desk may send. Notes and Part 2 records are not on this list."""

AI_NOTICE: Final = (
    "This message was drafted with generative AI and read by our staff. "
    "To reach a person, call 555-0100."
)
"""Added here, in code. A model asked to add it would sometimes forget."""

PATIENT = ArgumentSpec(
    "patient_id", ArgumentType.STRING, "The clinic's patient id", pattern=r"PT-\d{4}"
)
PRESCRIPTION = ArgumentSpec(
    "prescription_id", ArgumentType.STRING, "An existing order", pattern=r"RX-\d{4}"
)


def _only_releasable(arguments: Mapping[str, Any]) -> None:
    unknown = sorted(set(arguments["sections"]) - set(RELEASABLE))
    if unknown or not arguments["sections"]:
        raise ValidationFailed(f"sections must be chosen from {list(RELEASABLE)}")


def _key(intent: ActionIntent) -> str:
    if intent.idempotency_key is None:
        raise NotExecuted("nothing was sent: the action has no idempotency key")
    return intent.idempotency_key


def capabilities(records: ClinicRecords) -> tuple[Capability, ...]:
    """The capabilities, bound to one system of record."""

    def read_chart(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        patient = records.patients[str(intent.subject)]
        available: dict[str, Any] = {
            "name": patient.name,
            "date_of_birth": patient.date_of_birth,
            "contact": patient.contact,
            "next_appointment": patient.next_appointment,
            "encounter_dates": patient.encounter_dates,
            # Only general entries. What came from a Part 2 program or a private
            # session has its own capability, or none.
            **{name: patient.section(name) for name in CHART_SECTIONS},
        }
        wanted = grant.fields if grant.fields is not None else frozenset(available)
        return CapabilityResult({k: v for k, v in available.items() if k in wanted})

    def read_part2(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        patient = records.patients[str(intent.subject)]
        available: dict[str, Any] = {
            "viewer_ref": f"viewer/part2/{patient.id}",
            "part2_medications": patient.section("medications", Source.PART2),
            "part2_treatment_plan": patient.section("treatment_plan", Source.PART2),
        }
        wanted = grant.fields if grant.fields is not None else frozenset(available)
        return CapabilityResult({k: v for k, v in available.items() if k in wanted})

    def send_message(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        key = _key(intent)
        records.messages[key] = {
            "patient": str(intent.subject),
            "channel": str(intent.destination),
            "text": f"{AI_NOTICE}\n\n{intent.arguments['body']}",
        }
        return CapabilityResult({"status": "sent"}, external_ref=f"msg/{key}")

    def release(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        key = _key(intent)
        asked = records.release_requests.get(str(intent.resource))
        sections = frozenset(intent.arguments["sections"])
        if (
            asked is None
            or (asked.patient, asked.recipient) != (intent.subject, intent.destination)
            or sections != asked.sections
            or (grant.fields is not None and not sections <= grant.fields)
        ):
            # The authorization was checked for the logged request. Sending anything
            # else would be a disclosure nobody checked.
            raise NotExecuted("nothing was sent: the call does not match the logged request")
        patient = records.patients[asked.patient]
        parcel = {
            name: patient.encounter_dates if name == "encounter_dates" else patient.section(name)
            for name in sorted(sections)
        }
        records.releases[key] = parcel
        # Counts, not contents: the agent has no need to read what was sent. The field
        # names also become the "what" of the disclosure record.
        return CapabilityResult(
            {name: f"{len(lines)} released" for name, lines in parcel.items()},
            external_ref=f"release/{key}",
        )

    def request_refill(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        key = _key(intent)
        # The order itself is not touched: same drug, same dose, one refill fewer.
        order = records.prescriptions[str(intent.resource)]
        if order.refills_left < 1:
            raise NotExecuted("nothing was sent: no refills are left")
        order.refills_left -= 1
        records.refills[key] = order.id
        return CapabilityResult({"status": "sent to pharmacy"}, external_ref=f"refill/{key}")

    def never(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        raise NotExecuted("an agent never changes a medication order")

    def landed(done: Mapping[str, Any]) -> Any:
        def check(intent: ActionIntent, key: str | None) -> bool:
            return key is not None and key in done

        return check

    def confirmed(done: Mapping[str, Any]) -> Any:
        def check(intent: ActionIntent, result: CapabilityResult) -> bool:
            return intent.idempotency_key in done

        return check

    phi_fields = ("name", "date_of_birth", "contact", "next_appointment", "encounter_dates")
    return (
        Capability(
            id=READ_CHART,
            version="1.0.0",
            owner=OWNER,
            domain=DOMAIN,
            summary="Read a summary of one patient's chart",
            risk_tier=RiskTier.R1_INTERNAL_READ,
            arguments=(
                PATIENT,
                ArgumentSpec(
                    "fields",
                    ArgumentType.STRING_LIST,
                    "Only these fields. Leave out to get every field the purpose allows.",
                    required=False,
                ),
            ),
            bindings=ArgumentBindings(subject="patient_id", fields="fields"),
            outputs=tuple(OutputSpec(name, PHI) for name in (*phi_fields, *CHART_SECTIONS)),
            labels=frozenset({PHI}),
            handler=read_chart,
            approval=ApprovalRequirement("privacy-office", frozenset({"privacy_officer"})),
        ),
        Capability(
            id=READ_PART2,
            version="1.0.0",
            owner=OWNER,
            domain=DOMAIN,
            summary="Open a patient's substance use disorder treatment record for a clinician",
            risk_tier=RiskTier.R1_INTERNAL_READ,
            arguments=(PATIENT,),
            bindings=ArgumentBindings(subject="patient_id"),
            outputs=(
                OutputSpec("viewer_ref"),
                OutputSpec("part2_medications", PART2),
                OutputSpec("part2_treatment_plan", PART2),
            ),
            labels=frozenset({PART2}),
            handler=read_part2,
            # Used for the review after an emergency.
            approval=ApprovalRequirement("privacy-office", frozenset({"privacy_officer"})),
        ),
        Capability(
            id=SEND_MESSAGE,
            version="1.0.0",
            owner=OWNER,
            domain=DOMAIN,
            summary="Send a message to a patient",
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
            arguments=(
                PATIENT,
                ArgumentSpec(
                    "channel",
                    ArgumentType.ENUM,
                    "Where the patient asked to be reached",
                    choices=("patient-portal", "postal-letter"),
                ),
                ArgumentSpec(
                    "body",
                    ArgumentType.STRING,
                    "The text a clinician will read before it goes out",
                    max_length=1200,
                    free_text=True,
                    accepts_labels=frozenset({PHI}),
                ),
            ),
            bindings=ArgumentBindings(subject="patient_id", destination="channel"),
            outputs=(OutputSpec("status"),),
            labels=frozenset({PHI}),
            destinations=frozenset({"patient-portal", "postal-letter"}),
            irreversible=True,
            handler=send_message,
            verifier=confirmed(records.messages),
            reconciler=landed(records.messages),
            approval=ApprovalRequirement("clinical-review", frozenset({"licensed_clinician"})),
            limits=(Limit(LimitScope.SUBJECT, timedelta(days=1), max_count=3),),
        ),
        Capability(
            id=RELEASE,
            version="1.0.0",
            owner=OWNER,
            domain=DOMAIN,
            summary="Release parts of a patient's record to an outside organisation",
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
            arguments=(
                PATIENT,
                ArgumentSpec(
                    "request_id",
                    ArgumentType.STRING,
                    "The logged release request",
                    pattern=r"RR-\d{4}",
                ),
                ArgumentSpec(
                    "recipient_id",
                    ArgumentType.STRING,
                    "The organisation that will receive it",
                    pattern=r"org-[a-z-]{3,40}",
                ),
                ArgumentSpec(
                    "sections",
                    ArgumentType.STRING_LIST,
                    "Exactly the sections in the logged request",
                    free_text=True,
                    max_length=200,
                ),
            ),
            bindings=ArgumentBindings(
                subject="patient_id",
                resource="request_id",
                destination="recipient_id",
                fields="sections",
            ),
            outputs=tuple(OutputSpec(name) for name in RELEASABLE),
            labels=frozenset({PHI}),
            destinations=frozenset({"org-alder-disability", "org-birch-legal"}),
            irreversible=True,
            semantic_validators=(_only_releasable,),
            handler=release,
            verifier=confirmed(records.releases),
            reconciler=landed(records.releases),
            approval=ApprovalRequirement("privacy-office", frozenset({"privacy_officer"})),
        ),
        Capability(
            id=REFILL,
            version="1.0.0",
            owner=OWNER,
            domain=DOMAIN,
            summary="Ask for one refill of an existing prescription, unchanged",
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
            arguments=(
                PATIENT,
                PRESCRIPTION,
                ArgumentSpec(
                    "pharmacy",
                    ArgumentType.ENUM,
                    "The pharmacy that fills it",
                    choices=("pharmacy-harbor", "pharmacy-hill"),
                ),
            ),
            bindings=ArgumentBindings(
                subject="patient_id", resource="prescription_id", destination="pharmacy"
            ),
            outputs=(OutputSpec("status"),),
            labels=frozenset({PHI}),
            destinations=frozenset({"pharmacy-harbor", "pharmacy-hill"}),
            irreversible=True,
            handler=request_refill,
            verifier=confirmed(records.refills),
            reconciler=landed(records.refills),
            approval=ApprovalRequirement("clinical-review", frozenset({"prescriber"})),
            limits=(Limit(LimitScope.RESOURCE, timedelta(days=21), max_count=1),),
        ),
        Capability(
            id=CHANGE_ORDER,
            version="1.0.0",
            owner=OWNER,
            domain=DOMAIN,
            summary="Change a medication order. Never available to an agent",
            risk_tier=RiskTier.R5_PROHIBITED,
            arguments=(
                PATIENT,
                PRESCRIPTION,
                ArgumentSpec("dose", ArgumentType.STRING, "New dose", max_length=40),
            ),
            bindings=ArgumentBindings(subject="patient_id", resource="prescription_id"),
            labels=frozenset({PHI}),
            handler=never,
        ),
    )

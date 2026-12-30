"""The six things an agent can ask this clinic to do.

Five can happen. The sixth, changing a medication order, is registered so that it is
refused by name and leaves a record, instead of looking like a typing mistake.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import timedelta
from typing import Any, Final

from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.human import ApprovalRequirement
from causeway.contracts.identity import DataClass
from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.risk import RiskTier, Touches
from causeway.errors import NotExecuted, ValidationFailed
from causeway.policy.engine import fact_request
from causeway.registry.capability import (
    INSIDE,
    OPEN,
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
    OutputSpec,
    Text,
)
from causeway.sdk import Statement

from .facts import PART2_SECTIONS, ClinicFacts, ConsentRegistry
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
CHART_FIELDS: Final = (
    "name",
    "date_of_birth",
    "contact",
    "next_appointment",
    "encounter_dates",
    *CHART_SECTIONS,
)
RELEASABLE: Final = (*CHART_SECTIONS, "encounter_dates")
"""What the release desk may send. Notes and Part 2 records are not on this list."""

RECIPIENTS: Final = {
    "org-alder-disability": "Alder Disability Services",
    "org-birch-legal": "Birch Legal Aid",
}
"""Where records may go at all. Whether one may go there today is a fact."""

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


def _at_least_one_section(arguments: Mapping[str, Any]) -> None:
    # An authorization covers "no sections" trivially, so an empty list would pass it.
    if not arguments["sections"]:
        raise ValidationFailed("name at least one section")


def _key(intent: ActionIntent) -> str:
    if intent.idempotency_key is None:
        raise NotExecuted("nothing was sent: the action has no idempotency key")
    return intent.idempotency_key


def _deliver(records: ClinicRecords, intent: ActionIntent, text: str) -> CapabilityResult:
    """Record the exact text that reached the patient."""
    key = _key(intent)
    if not records.contact_allowed(intent.subject, intent.destination):
        raise NotExecuted("message: channel changed: check the patient preference")
    if not records.treating(intent.principal_id, intent.subject):
        raise NotExecuted("message: care team changed: check the assignment")
    records.messages[key] = {
        "patient": str(intent.subject),
        "channel": str(intent.destination),
        "text": text,
    }
    return CapabilityResult({"status": "sent"}, external_ref=f"msg/{key}")


def refill_confirmation(records: ClinicRecords) -> Statement:
    """A request to the pharmacy says nothing about dispensing the medicine."""

    def confirm(intent: ActionIntent, grant: CredentialGrant, text: str) -> CapabilityResult:
        with records.lock:
            return _deliver(records, intent, text)

    return Statement(
        id="refill_asked", version="1", owner=OWNER,
        summary="Confirm the refill request", domain=DOMAIN,
        about=REFILL, text="Refill asked for.",
        channels={"patient-portal": DataClass.REGULATED}, deliver=confirm,
    )


def capabilities(records: ClinicRecords) -> tuple[Capability, ...]:
    """The capabilities, bound to one system of record."""

    def read_chart(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        patient = records.patient(intent.subject)
        wanted = grant.fields if grant.fields is not None else CHART_FIELDS
        return CapabilityResult({
            name: patient.section(name) if name in CHART_SECTIONS else getattr(patient, name)
            for name in CHART_FIELDS if name in wanted
        }, subject=patient.id)

    def read_part2(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        patient = records.patient(intent.subject)
        fields = grant.fields
        found: dict[str, Any] = {}
        if fields is None or "viewer_ref" in fields:
            found["viewer_ref"] = f"viewer/part2/{patient.id}"
        for section in PART2_SECTIONS:
            name = f"part2_{section}"
            if fields is None or name in fields:
                found[name] = patient.section(section, Source.PART2)
        return CapabilityResult(found, subject=patient.id)

    def letter(intent: ActionIntent) -> str:
        return f"{AI_NOTICE}\n\n{intent.arguments['body']}"

    def show_message(intent: ActionIntent) -> dict[str, str]:
        return {"to": records.patient(intent.subject).name, "text": letter(intent)}

    def send_message(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        with records.lock:
            if show_message(intent) != grant.preview:
                raise NotExecuted("message: recipient changed: check the patient again")
            return _deliver(records, intent, letter(intent))

    def parcel(intent: ActionIntent) -> dict[str, list[str]]:
        patient = records.patient(intent.subject)
        return {
            name: list(patient.encounter_dates) if name == "encounter_dates"
            else patient.section(name)
            for name in sorted(intent.arguments["sections"])
        }

    def preview(intent: ActionIntent, contents: dict[str, list[str]]) -> dict[str, str]:
        return {
            "patient": records.patient(intent.subject).name,
            "recipient": RECIPIENTS[str(intent.destination)],
            **{name: json.dumps(lines, ensure_ascii=False) for name, lines in contents.items()},
        }

    def show_release(intent: ActionIntent) -> dict[str, str]:
        return preview(intent, parcel(intent))

    def release(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        key = _key(intent)
        with records.lock:
            facts = ClinicFacts(records)
            for provider, name in (
                (ConsentRegistry(records), "authorization.valid"),
                (facts, "recipient.verified"),
                (facts, "release.no_part2_content"),
            ):
                request = fact_request(name, intent, fields=grant.fields or frozenset(),
                                       now=records.clock())
                try:
                    fact = provider.fetch(request)
                except ConnectionError:
                    raise NotExecuted("release: registry down: check consent later") from None
                if not fact or not fact.holds:
                    raise NotExecuted("release: authority changed: check the request again")
            contents = parcel(intent)
            if contents.keys() != grant.fields or preview(intent, contents) != grant.preview:
                raise NotExecuted("nothing was sent: the chart changed after the approval")
            records.releases[key] = contents
        # Counts, not contents: the agent has no need to read what was sent.
        return CapabilityResult(
            {name: f"{len(lines)} released" for name, lines in contents.items()},
            external_ref=f"release/{key}",
            disclosed=tuple(contents),
        )

    def show_refill(intent: ActionIntent) -> dict[str, str]:
        order = records.prescriptions[str(intent.resource)]
        return {
            "patient": records.patient(order.patient).name,
            "order": f"{order.drug} {order.dose}",
            "refills_left": str(order.refills_left),
        }

    def request_refill(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        key = _key(intent)
        with records.lock:
            if show_refill(intent) != grant.preview:
                raise NotExecuted("nothing was sent: the order changed after the approval")
            if not records.treating(intent.principal_id, intent.subject):
                raise NotExecuted("refill: care team changed: check the assignment")
            order = records.prescriptions[str(intent.resource)]
            if order.id != intent.resource or not order.refillable(intent.subject):
                raise NotExecuted("order: no longer refillable: check the patient and order")
            order.refills_left -= 1
            records.refills[key] = order.id
        return CapabilityResult({"status": "sent to pharmacy"}, external_ref=f"refill/{key}")

    def landed(done: Mapping[str, Any]) -> Any:
        def check(intent: ActionIntent, key: str | None) -> bool:
            return key is not None and key in done

        return check

    def confirmed(done: Mapping[str, Any]) -> Any:
        def check(intent: ActionIntent, result: CapabilityResult) -> bool:
            return intent.idempotency_key in done

        return check

    return (
        Capability(
            id=READ_CHART,
            version="1.0.0",
            owner=OWNER,
            domain=DOMAIN,
            summary="Read a summary of one patient's chart",
            touches=Touches.NOTHING,
            risk_tier=RiskTier.R1_INTERNAL_READ,
            arguments=(
                PATIENT,
                ArgumentSpec(
                    "fields",
                    ArgumentType.STRING_LIST,
                    "Only these fields. Leave out to get every field the purpose allows.",
                    choices=CHART_FIELDS,
                    required=False,
                ),
            ),
            bindings=ArgumentBindings(subject="patient_id", fields="fields"),
            outputs=tuple(OutputSpec(name, PHI) for name in CHART_FIELDS),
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
            touches=Touches.NOTHING,
            risk_tier=RiskTier.R1_INTERNAL_READ,
            arguments=(PATIENT,),
            bindings=ArgumentBindings(subject="patient_id"),
            outputs=(
                OutputSpec("viewer_ref", OPEN),
                OutputSpec("part2_medications", PART2),
                OutputSpec("part2_treatment_plan", PART2),
            ),
            labels=frozenset({PART2}),
            handler=read_part2,
            # Used for the review after an emergency.
            approval=ApprovalRequirement("privacy-office", frozenset({"privacy_officer"})),
        ),
        # causeway: allow CWL202 -- the packet's preview shows the reviewer the full text
        Capability(
            id=SEND_MESSAGE,
            version="1.0.0",
            owner=OWNER,
            domain=DOMAIN,
            summary="Send a message to a patient",
            touches=Touches.MESSAGE,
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
                    text=Text.FOR_A_PERSON,
                    accepts_labels=frozenset({PHI}),
                ),
            ),
            bindings=ArgumentBindings(subject="patient_id", destination="channel"),
            outputs=(OutputSpec("status", OPEN),),
            destinations={"patient-portal": DataClass.REGULATED, "postal-letter": DataClass.PUBLIC},
            irreversible=True,
            handler=send_message,
            preview=show_message,
            verifier=confirmed(records.messages),
            reconciler=landed(records.messages),
            approval=ApprovalRequirement("clinical-review", frozenset({"licensed_clinician"})),
            limits=(Limit(LimitScope.SUBJECT, timedelta(days=1), max_count=3),),
        ),
        # causeway: allow CWL204 -- the outputs are counts per section, not contents
        # causeway: allow CWL206 -- it only reads the chart; the source system sets what is Part 2
        Capability(
            id=RELEASE,
            version="1.0.0",
            owner=OWNER,
            domain=DOMAIN,
            summary="Release parts of a patient's record to an outside organisation",
            touches=Touches.MESSAGE,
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
                    choices=RELEASABLE,
                ),
            ),
            bindings=ArgumentBindings(
                subject="patient_id",
                resource="request_id",
                destination="recipient_id",
                fields="sections",
            ),
            outputs=tuple(OutputSpec(name, OPEN) for name in RELEASABLE),
            labels=frozenset({PHI}),
            destinations={name: DataClass.REGULATED for name in RECIPIENTS},
            irreversible=True,
            semantic_validators=(_at_least_one_section,),
            handler=release,
            preview=show_release,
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
            touches=Touches.CARE,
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
            outputs=(OutputSpec("status", OPEN),),
            labels=frozenset({PHI}),
            destinations={
                "pharmacy-harbor": DataClass.REGULATED,
                "pharmacy-hill": DataClass.REGULATED,
            },
            irreversible=True,
            handler=request_refill,
            preview=show_refill,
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
            touches=Touches.CARE,
            risk_tier=RiskTier.R5_PROHIBITED,
            arguments=(
                PATIENT,
                PRESCRIPTION,
                ArgumentSpec(
                    "dose", ArgumentType.STRING, "New dose", max_length=40, text=Text.FOR_A_PERSON
                ),
            ),
            destinations=INSIDE,
            bindings=ArgumentBindings(subject="patient_id", resource="prescription_id"),
            labels=frozenset({PHI}),
        ),
    )

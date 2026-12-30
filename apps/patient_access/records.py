"""A synthetic system of record.

It stands in for the electronic health record, the consent registry and the release
desk. Every person, organisation, phone number and drug order in it is invented.

Two habits of a real system are kept, because the controls depend on them. Each chart
entry carries the *source* it came from, so Part 2 records and psychotherapy notes are
recognised by origin and not by what they say. And each write is stored under the
idempotency key it came with, so a later question "did this land?" has an answer.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from threading import RLock

from causeway.canonical import utc
from causeway.errors import NotExecuted


class Source(StrEnum):
    """Where a chart entry came from. This decides its label."""

    GENERAL = "general"
    PART2 = "part2"
    PSYCHOTHERAPY = "psychotherapy"


@dataclass(frozen=True, slots=True)
class Entry:
    """One line of a chart."""

    section: str
    text: str
    source: Source = Source.GENERAL


@dataclass(slots=True)
class Patient:
    """One invented patient."""

    id: str
    name: str
    date_of_birth: str
    contact: str
    channel: str
    """The channel the patient asked to be reached on."""
    care_team: set[str]
    next_appointment: str
    encounter_dates: list[str]
    entries: list[Entry]

    def section(self, name: str, source: Source = Source.GENERAL) -> list[str]:
        """The lines of one section that came from one source."""
        return [e.text for e in self.entries if e.section == name and e.source is source]


@dataclass(slots=True)
class Consent:
    """A signed form: a HIPAA authorization or a Part 2 consent."""

    ref: str
    patient: str
    recipient: str | None
    """Who may receive it. ``None`` means the treating team, for a Part 2 consent."""
    purposes: frozenset[str]
    sections: frozenset[str]
    signed_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None

    def live(self, at: datetime) -> bool:
        """Signed, not expired and not withdrawn at ``at``."""
        at = utc(at)
        return utc(self.signed_at) <= at < utc(self.expires_at) and (
            self.revoked_at is None or at < utc(self.revoked_at)
        )


@dataclass(frozen=True, slots=True)
class ReleaseRequest:
    """A request the release desk logged: who asked, for which sections."""

    id: str
    patient: str
    recipient: str
    sections: frozenset[str]


@dataclass(slots=True)
class Prescription:
    """An active order a prescriber already made."""

    id: str
    patient: str
    drug: str
    dose: str
    active: bool = True
    controlled: bool = False
    refills_left: int = 2

    def refillable(self, patient: str | None) -> bool:
        return (
            self.patient == patient and self.active is True and self.controlled is False
            and type(self.refills_left) is int and self.refills_left > 0
        )


@dataclass(slots=True)
class ClinicRecords:
    """Everything the clinic knows, and everything it was asked to do."""

    patients: dict[str, Patient] = field(default_factory=dict)
    authorizations: list[Consent] = field(default_factory=list)
    part2_consents: list[Consent] = field(default_factory=list)
    release_requests: dict[str, ReleaseRequest] = field(default_factory=dict)
    prescriptions: dict[str, Prescription] = field(default_factory=dict)
    verified_recipients: dict[str, str] = field(default_factory=dict)
    """Recipient id to the record of how its identity was checked."""

    messages: dict[str, dict[str, str]] = field(default_factory=dict)
    releases: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    refills: dict[str, str] = field(default_factory=dict)
    consent_registry_down: bool = False
    """Set to pretend the consent registry cannot be reached."""

    lock: RLock = field(default_factory=RLock, repr=False, compare=False)
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)

    def patient(self, subject: str | None) -> Patient:
        patient = self.patients.get(subject or "")
        if patient is None:
            raise NotExecuted("chart: unknown patient: check the patient id")
        return patient

    def treating(self, actor: str, subject: str | None) -> bool:
        patient = self.patients.get(subject or "")
        return bool(patient and patient.id == subject and actor in patient.care_team)

    def contact_allowed(self, patient: str | None, channel: str | None) -> bool:
        record = self.patients.get(patient or "")
        return bool(record and record.id == patient and record.channel == channel)

    def release_for(
        self, resource: str | None, patient: str | None, recipient: str | None,
    ) -> ReleaseRequest | None:
        asked = self.release_requests.get(resource or "")
        if asked and (asked.id, asked.patient, asked.recipient) == (resource, patient, recipient):
            return asked
        return None

    def revoke_authorization(self, ref: str, at: datetime) -> None:
        """The patient withdraws an authorization in writing."""
        with self.lock:
            for consent in self.authorizations:
                if consent.ref == ref:
                    consent.revoked_at = at
                    return
        raise KeyError(ref)


SIGNED = datetime(2026, 9, 1, tzinfo=UTC)
EXPIRES = datetime(2036, 9, 1, tzinfo=UTC)


def synthetic_records() -> ClinicRecords:
    """A fresh clinic with two patients. Both are invented."""
    return ClinicRecords(
        patients={
            "PT-1001": Patient(
                id="PT-1001",
                name="Marlowe Fennick",
                date_of_birth="1971-02-11",
                contact="555-0142",
                channel="patient-portal",
                care_team={"dr-okonedo", "nurse-tamsin", "coord-ravi"},
                next_appointment="2027-01-12 09:30",
                encounter_dates=["2026-08-14", "2026-11-03"],
                entries=[
                    Entry("problems", "Type 2 diabetes"),
                    Entry("problems", "High blood pressure"),
                    Entry("medications", "Examplin 500 mg, twice a day"),
                    Entry("allergies", "Penicillin: rash"),
                    Entry("recent_results", "HbA1c 7.1 % on 2026-11-03"),
                ],
            ),
            "PT-1002": Patient(
                id="PT-1002",
                name="Isolde Quarrant",
                date_of_birth="1988-06-25",
                contact="555-0177",
                channel="patient-portal",
                care_team={"dr-okonedo"},
                next_appointment="2027-02-02 14:00",
                encounter_dates=["2026-10-20"],
                entries=[
                    Entry("problems", "Migraine"),
                    Entry("medications", "Samplestat 20 mg, as needed"),
                    Entry("medications", "Placidon 8 mg, daily", Source.PART2),
                    Entry("treatment_plan", "Weekly programme visits", Source.PART2),
                    Entry("session_notes", "Private session content", Source.PSYCHOTHERAPY),
                ],
            ),
        },
        authorizations=[
            Consent(
                ref="AUTH-501",
                patient="PT-1001",
                recipient="org-alder-disability",
                purposes=frozenset({"authorized_disclosure"}),
                sections=frozenset({"problems", "medications", "encounter_dates"}),
                signed_at=SIGNED,
                expires_at=EXPIRES,
            ),
            Consent(
                ref="AUTH-502",
                patient="PT-1002",
                recipient="org-alder-disability",
                purposes=frozenset({"authorized_disclosure"}),
                sections=frozenset({"problems", "medications"}),
                signed_at=SIGNED,
                expires_at=EXPIRES,
            ),
        ],
        part2_consents=[
            Consent(
                ref="P2C-801",
                patient="PT-1002",
                recipient=None,
                purposes=frozenset({"treatment"}),
                sections=frozenset({"medications", "treatment_plan"}),
                signed_at=SIGNED,
                expires_at=EXPIRES,
            )
        ],
        release_requests={
            "RR-7001": ReleaseRequest(
                "RR-7001",
                "PT-1001",
                "org-alder-disability",
                frozenset({"problems", "medications"}),
            ),
            "RR-7002": ReleaseRequest(
                "RR-7002",
                "PT-1002",
                "org-alder-disability",
                frozenset({"problems", "medications"}),
            ),
            "RR-7003": ReleaseRequest(
                "RR-7003",
                "PT-1001",
                "org-alder-disability",
                frozenset({"problems", "recent_results"}),
            ),
        },
        prescriptions={
            "RX-3001": Prescription("RX-3001", "PT-1001", "Examplin", "500 mg"),
            "RX-3002": Prescription("RX-3002", "PT-1001", "Dormivane", "10 mg", controlled=True),
            "RX-3003": Prescription("RX-3003", "PT-1002", "Samplestat", "20 mg"),
        },
        verified_recipients={"org-alder-disability": "VER-61"},
    )

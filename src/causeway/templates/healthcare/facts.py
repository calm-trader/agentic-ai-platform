"""The system of record, and the questions policy asks it.

Invented data in a dictionary, so the app runs on a laptop. Replace ``Clinic`` with a
client for your own system and keep ``ClinicFacts``: policy believes only what it answers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from threading import Lock

from causeway.contracts.action import ActionIntent
from causeway.contracts.facts import Fact, FactRequest
from causeway.errors import NotExecuted
from causeway.gateway.facts import answer


@dataclass
class Patient:
    """One patient, who treats them, and how they want to be reached."""

    id: str
    name: str
    next_visit: str
    prepare: str
    care_team: frozenset[str]
    accepts: frozenset[str]


@dataclass(frozen=True)
class Message:
    actor: str
    recipient: str
    channel: str
    text: str

    @classmethod
    def from_request(cls, intent: ActionIntent, text: str) -> Message:
        if not intent.subject or not intent.destination:
            raise NotExecuted("message: missing address: supply a recipient and channel")
        return cls(intent.principal_id, intent.subject, intent.destination, text)


@dataclass
class Clinic:
    """The system of record."""

    patients: dict[str, Patient] = field(
        default_factory=lambda: {
            "PT-1001": Patient(
                "PT-1001",
                "Robin Vale",
                "12 March, 09:30",
                "No food after midnight",
                frozenset({"nurse-1"}),
                frozenset({"portal"}),
            ),
            "PT-1002": Patient(
                "PT-1002",
                "Sam Moss", "14 March, 11:00", "Bring your insulin", frozenset(), frozenset()
            ),
        }
    )
    sent: dict[str, Message] = field(default_factory=dict)
    _one_at_a_time: Lock = field(default_factory=Lock, repr=False, compare=False)

    def send(self, intent: ActionIntent, text: str) -> str:
        key = intent.idempotency_key
        if not key:
            raise NotExecuted("message: missing key: supply a request key")
        message = Message.from_request(intent, text)
        with self._one_at_a_time:
            if key in self.sent:
                if self.sent[key] != message:
                    raise NotExecuted("message: key already used: repeat the same request")
                return key
            patient = self.patients.get(message.recipient)
            if patient is None or patient.id != message.recipient:
                raise NotExecuted("message: unknown recipient: check the patient id")
            if message.actor not in patient.care_team:
                raise NotExecuted("message: staff changed: check the assignment")
            if message.channel not in patient.accepts:
                raise NotExecuted("message: channel declined: check the contact choice")
            self.sent[key] = message
            return key


class ClinicFacts:
    """Answers policy's questions from the clinic's own records."""

    names = frozenset({"relationship.treating", "patient.accepts_channel"})

    def __init__(self, clinic: Clinic) -> None:
        self._clinic = clinic

    def fetch(self, request: FactRequest) -> Fact | None:
        """Yes or no with the record that proves it. ``None`` means no record, and denies."""
        patient = self._clinic.patients.get(request.subject or "")
        if patient is None or request.name not in self.names:
            return None
        if request.name == "relationship.treating":
            holds, record = request.principal_id in patient.care_team, "care-team"
        else:
            holds, record = request.counterparty in patient.accepts, "contact-choices"
        return answer(request, holds=holds, source="clinic", ref=f"{record}/{request.subject}")

"""The system of record, and the questions policy asks it.

Invented data in a dictionary, so the app runs on a laptop. Replace ``Clinic`` with a
client for your own system and keep ``ClinicFacts``: policy believes only what it answers.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from causeway.contracts.facts import Fact, FactRequest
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
    reminders: dict[str, tuple[str, str]] = field(default_factory=dict)
    sent: dict[str, str] = field(default_factory=dict)
    """Idempotency key to message. The key makes a second attempt visible."""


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

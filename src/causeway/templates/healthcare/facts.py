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
                "Robin Vale",
                "12 March, 09:30",
                "No food after midnight",
                frozenset({"nurse-1"}),
                frozenset({"portal"}),
            ),
            "PT-1002": Patient(
                "Sam Moss", "14 March, 11:00", "Bring your insulin", frozenset(), frozenset()
            ),
        }
    )
    sent: dict[str, str] = field(default_factory=dict)
    """Idempotency key to message. The key makes a second attempt visible."""


class ClinicFacts:
    """Answers policy's questions from the clinic's own records."""

    connected = frozenset({"relationship.treating", "patient.accepts_channel"})
    not_connected = frozenset(
        {
            "authorization.psychotherapy_notes",
            "authorization.valid",
            "consent.part2",
            "consent.part2_counseling_notes",
            "recipient.verified",
        }
    )
    """The profile asks these when such data or purposes come up. Nothing answers them
    yet, so an action that needs one is refused."""
    names = connected | not_connected

    def __init__(self, clinic: Clinic) -> None:
        self._clinic = clinic

    def fetch(self, request: FactRequest) -> Fact | None:
        """Yes or no with the record that proves it. ``None`` means no record, and denies."""
        patient = self._clinic.patients.get(request.subject or "")
        if patient is None or request.name in self.not_connected:
            return None
        if request.name == "relationship.treating":
            holds, record = request.principal_id in patient.care_team, "care-team"
        else:
            holds, record = request.counterparty in patient.accepts, "contact-choices"
        return answer(request, holds=holds, source="clinic", ref=f"{record}/{request.subject}")

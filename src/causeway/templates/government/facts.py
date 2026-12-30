"""The system of record, and the questions policy asks it.

Invented data in a dictionary, so the app runs on a laptop. Replace ``Agency`` with a
client for your own system and keep ``AgencyFacts``: policy believes only what it answers.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from threading import Lock

from causeway.contracts.action import ActionIntent
from causeway.contracts.facts import Fact, FactRequest
from causeway.errors import NotExecuted
from causeway.gateway.facts import answer


@dataclass
class Claimant:
    """One claimant, who works their case, and how they want to be reached."""

    id: str
    name: str
    missing: str
    due: str
    assigned: frozenset[str]
    accepts: frozenset[str]


@dataclass
class AiUse:
    """One line of the agency's AI use inventory."""

    approved_until: date
    """The last day on which the approval counts."""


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
class Agency:
    """The system of record."""

    claimants: dict[str, Claimant] = field(
        default_factory=lambda: {
            "CL-1001": Claimant(
                "CL-1001",
                "Robin Vale",
                "Proof of income",
                "12 March",
                frozenset({"caseworker-1"}),
                frozenset({"portal"}),
            ),
            "CL-1002": Claimant(
                "CL-1002",
                "Sam Moss", "Proof of address", "14 March", frozenset(), frozenset()
            ),
        }
    )
    ai_uses: dict[str, AiUse] = field(
        default_factory=lambda: {
            "AI-001": AiUse(approved_until=datetime.now(UTC).date() + timedelta(days=90))
        }
    )
    """Invented: nobody has approved this use. It ends soon, so that you notice. Read your
    agency's own inventory here before the app touches a real case."""
    sent: dict[str, Message] = field(default_factory=dict)
    _one_at_a_time: Lock = field(default_factory=Lock, repr=False, compare=False)
    today: Callable[[], date] = lambda: datetime.now(UTC).date()

    def approved(self, day: date) -> bool | None:
        use = self.ai_uses.get("AI-001")
        return None if use is None else day <= use.approved_until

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
            claimant = self.claimants.get(message.recipient)
            if claimant is None or claimant.id != message.recipient:
                raise NotExecuted("message: unknown recipient: check the claimant id")
            if message.actor not in claimant.assigned:
                raise NotExecuted("message: staff changed: check the assignment")
            if message.channel not in claimant.accepts:
                raise NotExecuted("message: channel declined: check the contact choice")
            if self.approved(self.today()) is not True:
                raise NotExecuted("letter: no current approval: check the AI use inventory")
            self.sent[key] = message
            return key


class AgencyFacts:
    """Answers policy's questions from the agency's own records."""

    names = frozenset({"ai_use_authorized", "case.assigned", "claimant.accepts_channel"})

    def __init__(self, agency: Agency) -> None:
        self._agency = agency

    def fetch(self, request: FactRequest) -> Fact | None:
        """Yes or no with the record that proves it. ``None`` means no record, and denies."""
        claimant = self._agency.claimants.get(request.subject or "")
        if claimant is None or request.name not in self.names:
            return None
        if request.name == "ai_use_authorized":
            approved = self._agency.approved(request.at.astimezone(UTC).date())
            if approved is None:
                return None
            return answer(request, holds=approved, source="ai-inventory", ref="AI-001")
        if request.name == "case.assigned":
            holds, record = request.principal_id in claimant.assigned, "assignment"
        else:
            holds, record = request.counterparty in claimant.accepts, "contact-choices"
        return answer(request, holds=holds, source="case-system", ref=f"{record}/{request.subject}")

"""The system of record, and the questions policy asks it.

Invented data in a dictionary, so the app runs on a laptop. Replace ``Agency`` with a
client for your own system and keep ``AgencyFacts``: policy believes only what it answers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from causeway.contracts.facts import Fact, FactRequest
from causeway.gateway.facts import answer


@dataclass
class Claimant:
    """One claimant, who works their case, and how they want to be reached."""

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


@dataclass
class Agency:
    """The system of record."""

    claimants: dict[str, Claimant] = field(
        default_factory=lambda: {
            "CL-1001": Claimant(
                "Robin Vale",
                "Proof of income",
                "12 March",
                frozenset({"caseworker-1"}),
                frozenset({"portal"}),
            ),
            "CL-1002": Claimant(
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
    sent: dict[str, str] = field(default_factory=dict)
    """Idempotency key to letter. The key makes a second attempt visible."""


class AgencyFacts:
    """Answers policy's questions from the agency's own records."""

    connected = frozenset({"ai_use_authorized", "case.assigned", "claimant.accepts_channel"})
    not_connected = frozenset(
        {
            "match_contest_period_closed",
            "match_independently_verified",
            "notice_states_appeal_rights",
            "notice_states_reasons",
            "privacy_act_condition_met",
            "recipient_address_on_file",
            "tax_authority_on_file",
        }
    )
    """The profile asks these when such data or purposes come up. Nothing answers them
    yet, so an action that needs one is refused."""
    names = connected | not_connected

    def __init__(self, agency: Agency) -> None:
        self._agency = agency

    def fetch(self, request: FactRequest) -> Fact | None:
        """Yes or no with the record that proves it. ``None`` means no record, and denies."""
        claimant = self._agency.claimants.get(request.subject or "")
        if claimant is None or request.name in self.not_connected:
            return None
        if request.name == "ai_use_authorized":
            use = self._agency.ai_uses.get("AI-001")  # the id in app.py and intake.toml
            if use is None:
                return None
            approved = request.at.date() <= use.approved_until
            return answer(request, holds=approved, source="ai-inventory", ref="AI-001")
        if request.name == "case.assigned":
            holds, record = request.principal_id in claimant.assigned, "assignment"
        else:
            holds, record = request.counterparty in claimant.accepts, "contact-choices"
        return answer(request, holds=holds, source="case-system", ref=f"{record}/{request.subject}")

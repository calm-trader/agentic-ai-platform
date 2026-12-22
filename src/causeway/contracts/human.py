"""Human decision items.

Human approval is a scarce control. It is not the catch-all for ambiguous
agent behaviour: at enterprise scale even a very small review rate produces
alert fatigue and rubber-stamping, which converts a control into a formality.

Two rules keep it meaningful:

* **Authorization first.** A human cannot approve an action the caller was not
  authorized to request. Missing authority is a deny, not a review.
* **Digest binding.** An approval names one action digest. It cannot be
  replayed onto a different payload, and it cannot be granted against a
  natural-language plan that may mutate before execution.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from ..canonical import digest
from .risk import RiskTier


class DecisionOutcome(StrEnum):
    """What a reviewer decided."""

    APPROVED = "approved"
    DENIED = "denied"
    EXPIRED = "expired"
    """The response window lapsed. Expiry denies; it never times out into allow."""


@dataclass(frozen=True, slots=True)
class ApprovalRequirement:
    """Who has to say yes. Comes from the capability and policy, never the caller."""

    queue: str
    """A domain queue, such as payments or privacy. Never a generic "AI review"."""
    authority: frozenset[str] = frozenset()
    """The approver must hold one of these. Empty is refused at registration for R4."""
    quorum: int = 1


@dataclass(frozen=True, slots=True)
class EvidencePacket:
    """What a reviewer sees.

    Everything above ``agent_note`` is rendered by the guard from the action that
    will run. In 0.1 the caller wrote the summary, and a 950,000 wire could be put
    in front of an approver as "Routine $50 goodwill refund".
    """

    title: str
    """The capability's registered summary."""
    capability: str
    risk_tier: RiskTier
    arguments: Mapping[str, Any]
    """The real arguments, for a reviewer cleared to see them."""
    purpose: str
    requested_by: str
    policy_rationale: str
    resource: str | None = None
    subject: str | None = None
    destination: str | None = None
    amount_display: str | None = None
    facts: tuple[str, ...] = ()
    signals: tuple[str, ...] = ()
    rollback: str | None = None
    preview: Mapping[str, str] = field(default_factory=dict)
    """The thing being approved, read from its own system: the text of a letter, the
    name behind an account number. If it reads differently when the action is about to
    run, the approval is stale."""
    agent_note: str = ""
    """Written by the agent. Shown separately and marked as unverified."""

    @property
    def digest(self) -> str:
        """Identity of what was shown, so a vote can prove what it was about."""
        return digest(self)


@dataclass(frozen=True, slots=True)
class ApprovalItem:
    """One pending decision, bound to exactly one action."""

    approval_id: str
    action_id: str
    action_digest: str
    packet_digest: str
    run_id: str
    tenant: str
    requester_id: str
    requirement: ApprovalRequirement
    requested_at: datetime
    expires_at: datetime
    packet: EvidencePacket
    excluded: frozenset[str] = frozenset()
    """People who did a conflicting step, such as setting up the payee. They may not
    decide this one, or two people could each do both halves."""
    after_the_fact: bool = False
    """True for a break-glass review: the action already ran and must be examined."""


@dataclass(frozen=True, slots=True)
class Vote:
    """One reviewer's signed decision on one item."""

    approval_id: str
    action_digest: str
    packet_digest: str
    outcome: DecisionOutcome
    approver_id: str
    approver_authority: frozenset[str]
    decided_at: datetime
    expires_at: datetime
    rationale: str = ""
    signature: str = ""
    key_id: str = ""

    def signed_body(self) -> dict[str, Any]:
        """The part the signature covers: everything except the signature."""
        return {
            "approval_id": self.approval_id,
            "action_digest": self.action_digest,
            "packet_digest": self.packet_digest,
            "outcome": self.outcome,
            "approver_id": self.approver_id,
            "approver_authority": self.approver_authority,
            "decided_at": self.decided_at,
            "expires_at": self.expires_at,
            "rationale": self.rationale,
        }

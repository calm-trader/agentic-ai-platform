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

import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from .. import strict
from ..canonical import digest
from ..canonical import utc as utc
from ..errors import ConfigurationError, ContractViolation
from .policy import BoardAdvice
from .risk import RiskTier


def _salt() -> str:
    return secrets.token_hex(16)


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
    max_per_hour: int = 60
    """How often one person may say yes in an hour, over all queues. Somebody who says yes
    every few seconds is not reading. A no is never limited."""
    named_may_decide: bool = False
    """Whether a person whose id the action names may decide it. Only for ids that are the
    same by accident, such as customer 1001 and employee 1001."""
    decider_arguments: frozenset[str] = frozenset()
    """Arguments that name who should decide, such as ``manager_id``. Whom the action is
    about still cannot decide it, also when both arguments hold the same id."""

    window: timedelta = timedelta(hours=4)
    """How long the question stays open, independently of sign-in freshness."""

    def __post_init__(self) -> None:
        try:
            window = strict.duration(self.window, "approval.window", maximum=timedelta(days=14))
            object.__setattr__(self, "window", window)
            for key, help_text in (("quorum", "give at least one person"),
                                   ("max_per_hour", "write 1 or more")):
                try:
                    count = strict.integer(1)(getattr(self, key), key)
                except ConfigurationError:
                    raise ContractViolation(f"{key}: invalid count: {help_text}") from None
                object.__setattr__(self, key, count)
            strict.boolean(self.named_may_decide, "named_may_decide")
            object.__setattr__(self, "queue", strict.text(self.queue, "queue"))
            strict.members(self.authority, "authority", strict.text, kind=frozenset, empty=True)
            strict.members(self.decider_arguments, "decider_arguments", strict.name,
                           kind=frozenset, empty=True)
        except ConfigurationError as exc:
            raise ContractViolation(str(exc)) from exc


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
    arguments: Mapping[str, Any] = field(repr=False)
    """The real arguments, for a reviewer cleared to see them."""
    purpose: str
    requested_by: str
    policy_rationale: str
    resource: str | None = field(default=None, repr=False)
    subject: str | None = field(default=None, repr=False)
    destination: str | None = field(default=None, repr=False)
    amount_display: str | None = field(default=None, repr=False)
    facts: tuple[str, ...] = field(default=(), repr=False)
    waived_facts: tuple[str, ...] = ()
    """Facts the rules ask for and nobody looked up, because of the emergency."""
    emergency: str | None = field(default=None, repr=False)
    """Why the requester declared an emergency, in their words. ``None`` if they did not."""
    signals: tuple[str, ...] = ()
    board: BoardAdvice | None = field(default=None, kw_only=True)
    releases: tuple[str, ...] = ()
    """The fields this gives out if it is approved. All of them, when the caller named none."""
    rollback: str | None = None
    preview: Mapping[str, str] = field(default_factory=dict, repr=False)
    """The thing being approved, read from its own system: the text of a letter, the
    name behind an account number. If it reads differently when the action is about to
    run, the approval is stale."""
    agent_note: str = field(default="", repr=False)
    """Written by the agent. Shown separately and marked as unverified."""
    salt: str = field(default_factory=_salt)
    """Random. The digest outlives the packet, and must not be guessable from it."""
    links: tuple[str, ...] = field(default=(), repr=False)
    read_before: tuple[str, ...] = field(
        default=(), repr=False, metadata={"omit_empty_map": True}
    )
    """The pages and records that the run had read, from the platform's own record. The
    agent's note says why. This says where its words can come from."""
    bounds: Mapping[str, str] = field(default_factory=dict, metadata={"omit_empty_map": True})
    """Numeric limits by argument. Empty limits add nothing to the form 11 digest."""
    party_arguments: frozenset[str] = field(
        default_factory=frozenset, metadata={"omit_empty_map": True}
    )
    """Which packet arguments name other parties, as declared when it was issued."""
    respond_by: datetime | None = None
    """The question deadline, independent of the age of the sign-in."""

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
    packet: EvidencePacket = field(repr=False)
    excluded: frozenset[str] = frozenset()
    """People who did a conflicting step, such as setting up the payee. They may not
    decide this one, or two people could each do both halves."""
    after_the_fact: bool = False
    """True for a break-glass review: the action already ran and must be examined."""
    address_changes: tuple[str, ...] = ()
    """Ids of the address changes shown to the people deciding this action."""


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
    rationale_salt: str = field(default_factory=_salt)
    rationale_digest: str = ""
    """Set only when the rationale itself was disposed of, with its salt."""

    def __post_init__(self) -> None:
        who = strict.identifier(self.approver_id, "vote.approver")
        object.__setattr__(self, "approver_id", who)
        if not any(self.outcome is choice for choice in (DecisionOutcome.APPROVED,
                                                         DecisionOutcome.DENIED)):
            raise ContractViolation("vote outcome: no decision: use APPROVED or DENIED")
        # Otherwise text could be put beside a digest that belongs to other text.
        if bool(self.rationale_salt) == bool(self.rationale_digest) or (
            self.rationale and not self.rationale_salt
        ):
            raise ContractViolation("a vote has its rationale or the digest of it, not both")

    def live_yes(self, now: datetime) -> bool:
        from ..life.approval import live_yes
        return live_yes(self, now)

    def stands(self, item: ApprovalItem, now: datetime) -> bool:
        from ..life.approval import stands
        return stands(self, item, now)

    def bars(self, outcome: DecisionOutcome, item: ApprovalItem, now: datetime) -> bool:
        from ..life.approval import bars
        return bars(self, outcome, item, now)

    def signed_body(self) -> dict[str, Any]:
        """The part the signature covers.

        It covers a salted digest of the rationale, not the text, so the text can be
        disposed of when its period ends and the vote still verifies.
        """
        return {
            "approval_id": self.approval_id,
            "action_digest": self.action_digest,
            "packet_digest": self.packet_digest,
            "outcome": self.outcome,
            "approver_id": self.approver_id,
            "approver_authority": self.approver_authority,
            "decided_at": self.decided_at,
            "expires_at": self.expires_at,
            "rationale_digest": self.rationale_digest
            or digest({"salt": self.rationale_salt, "rationale": self.rationale}),
        }

"""A question is a packet and signed votes. Only spending it needs a stored bit."""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from ..contracts.human import (
    ApprovalItem,
    ApprovalRequirement,
    DecisionOutcome,
    EvidencePacket,
    Vote,
    utc,
)
from ..contracts.identity import person_key
from ..errors import (
    ApprovalRequired,
    ContractViolation,
    DigestMismatch,
    PolicyDenied,
    PublicCode,
    ReplayDetected,
)
from . import Row, checked

if TYPE_CHECKING:
    from ..contracts.action import ActionIntent
    from ..contracts.store import ActionRecord


class Standing(StrEnum):
    """Where an approval item stands right now."""

    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    SPENT = "spent"
    EXPIRED = "expired"
    CLOSED = "closed"
    """The action was called off before anybody's answer could count, such as with its run."""


@dataclass(frozen=True, slots=True)
class Tally:
    """Standing and deciders. Opening the packet requires separate authority."""

    standing: Standing
    quorum: int
    deciders: tuple[str, ...]

    @property
    def expired_yes(self) -> tuple[str, ...]:
        """A closed question retains who said yes even after the clock rolls back."""
        return self.deciders if self.standing is Standing.EXPIRED else ()


@dataclass(frozen=True, slots=True)
class Count:
    standing: Standing
    item: ApprovalItem
    votes: tuple[Vote, ...]


TABLE = (
    Row("empty", "request", "pending", "packet", "Open one question.", {}),
    Row("pending", "quorum", "approved", "people", "Enough different people still say yes.", {}),
    Row("pending approved", "no", "denied", "vote", "A no defeats every yes.", {}),
    Row("pending approved", "close", "closed", "action", "The action was called off.", {}),
    Row("pending approved", "expire", "expired", "ordinary", "The response window ended.", {}),
    Row("approved", "spend", "spent", "ordinary", "Spend once with the start.", {}),
)
_INDEX = checked(TABLE, {"empty", *Standing}, {"packet", "people", "vote", "action", "ordinary"})


def apply(state: Standing | None, event: str, item: ApprovalItem) -> Standing:
    row = _INDEX.get(("empty" if state is None else state, event))
    if not row or (row.requires == "ordinary" and item.after_the_fact):
        raise ContractViolation(f"approval: cannot {event} here: read the current tally")
    return Standing(row.target)

def live_yes(vote: Vote, now: datetime) -> bool:
    return (vote.outcome is DecisionOutcome.APPROVED
            and utc(vote.decided_at) <= utc(now) < utc(vote.expires_at))

def stands(vote: Vote, item: ApprovalItem, now: datetime) -> bool:
    return denied(vote) or item.after_the_fact or live_yes(vote, now)

def bars(vote: Vote, outcome: DecisionOutcome, item: ApprovalItem, now: datetime) -> bool:
    if outcome is DecisionOutcome.DENIED and vote.outcome is DecisionOutcome.APPROVED:
        return False
    return stands(vote, item, max(utc(now), utc(vote.decided_at)))

def derive(item: ApprovalItem, votes: Sequence[Vote], spent: bool, now: datetime,
           *, end: Literal["vote", "review", "close", "expire"] | None = None) -> Count:
    """Read all votes at one instant. A spent approval keeps the voters at the start."""
    state = apply(None, "request", item)
    noes = vetoes(votes)
    if noes:
        return Count(apply(state, "no", item), item, noes)
    if spent:
        return Count(apply(Standing.APPROVED, "spend", item), item, tuple(votes))
    expired = not item.after_the_fact and (end == "expire" or late(item, now))
    live = {person_key(v.approver_id): v for v in votes if stands(v, item, now)}
    if end == "close":
        state = apply(state, "close", item)
    elif expired:
        state = apply(state, "expire", item)
    elif len(live) >= item.requirement.quorum:
        state = apply(state, "quorum", item)
    return Count(state, item, tuple(votes if expired else live.values()))

def tally(count: Count, action: ActionRecord) -> Tally:
    people = action.approvers if count.standing is Standing.SPENT else names(count)
    return Tally(count.standing, count.item.requirement.quorum, people)

def names(count: Count) -> tuple[str, ...]:
    return tuple(sorted({person_key(v.approver_id): v.approver_id for v in count.votes}.values()))

def answered(count: Count) -> bool:
    return count.standing in (Standing.APPROVED, Standing.DENIED)

def pending(item: ApprovalItem, votes: Sequence[Vote], spent: bool, now: datetime) -> bool:
    return derive(item, votes, spent, now).standing is Standing.PENDING

def expired_reason(item: ApprovalItem, votes: Sequence[Vote], spent: bool,
                   now: datetime) -> str | None:
    if late(item, now):
        return {Standing.DENIED: "approval_denied", Standing.EXPIRED: "approval_expired"}.get(
            derive(item, votes, spent, now).standing)
    return None

def late(item: ApprovalItem, now: datetime) -> bool:
    return utc(now) >= utc(item.expires_at)

def reviews(items: Iterable[ApprovalItem], *, due_by: datetime | None = None
            ) -> Iterator[ApprovalItem]:
    return (item for item in items if item.after_the_fact and (
        due_by is None or late(item, due_by)))

def review(item: ApprovalItem) -> bool:
    return item.after_the_fact

def deadline(item: ApprovalItem) -> datetime:
    return item.expires_at

def denied(vote: Vote) -> bool:
    return vote.outcome is DecisionOutcome.DENIED

def vetoes(votes: Sequence[Vote]) -> tuple[Vote, ...]:
    return tuple(filter(denied, votes))

def cast_at(vote: Vote) -> datetime:
    return vote.decided_at

def check_open(item: ApprovalItem, work: str, erased: bool) -> None:
    if erased:
        raise ContractViolation("what this item was about has been disposed of")
    if work == "close" or (not item.after_the_fact and work != "vote"):
        raise ContractViolation(f"approval {item.approval_id} closed with its action")

def request(key: str, intent: ActionIntent, packet: EvidencePacket, terms: ApprovalRequirement,
            now: datetime, until: datetime, excluded: frozenset[str], review: bool,
            changes: tuple[str, ...]) -> ApprovalItem:
    return ApprovalItem(key, intent.action_id, intent.digest, packet.digest, intent.run_id,
                        intent.tenant, intent.principal_id, terms, now, until, packet,
                        excluded, review, changes)

def ballot(item: ApprovalItem, person: str, held: frozenset[str], choice: DecisionOutcome,
           now: datetime, reason: str) -> Vote:
    return Vote(item.approval_id, item.action_digest, item.packet_digest, choice, person,
                held, now, deadline(item), reason)

def check_window(snapshot: tuple[ApprovalItem, tuple[Vote, ...], bool], now: datetime,
                 outcome: DecisionOutcome) -> tuple[bool, bool]:
    if type(outcome) is not DecisionOutcome or outcome is DecisionOutcome.EXPIRED:
        raise ContractViolation("a reviewer approves or denies; only time expires an item")
    item, _, spent = snapshot
    overdue = late(item, now)
    if spent or (overdue and not item.after_the_fact):
        raise ContractViolation(f"approval {item.approval_id} is closed")
    return item.after_the_fact, overdue

def check_again(item: ApprovalItem, earlier: Sequence[Vote], person: str,
                outcome: DecisionOutcome, now: datetime, *, desk: bool = False) -> None:
    if item.after_the_fact and not pending(item, earlier, False, now):
        raise ContractViolation(f"review {item.approval_id} is already answered")
    who = person_key(person)
    if any(person_key(v.approver_id) == who and bars(v, outcome, item, now) for v in earlier):
        if desk:
            raise ReplayDetected(f"{person} has already decided {item.approval_id}")
        raise ContractViolation("this person has already voted on this item")

def votes_by(votes: Sequence[Vote], person: str) -> int:
    """A packet opening belongs to the exact identity that read it."""
    return sum(vote.approver_id == person for vote in votes)

def check_vote_again(item: ApprovalItem, earlier: Sequence[Vote], vote: Vote,
                     *, cast_before: int | None) -> Literal["limit", "record", "close"]:
    if cast_before is not None and votes_by(earlier, vote.approver_id) != cast_before:
        raise ReplayDetected("this person has voted on this item in the meantime")
    check_again(item, earlier, vote.approver_id, vote.outcome, vote.decided_at)
    if not denied(vote):
        return "limit"
    return "record" if item.after_the_fact else "close"

def check_unspent(item: ApprovalItem, spent: bool) -> None:
    if spent:
        raise ReplayDetected(f"approval {item.approval_id} was already spent")

def check_approval(record: ActionRecord, item: ApprovalItem | None, spent: bool,
                   waiting: bool) -> None:
    if item is None:
        if waiting or record.approval_id is not None:
            raise ContractViolation("this action waits for an approval and none was given")
        return
    check_unspent(item, spent)
    if item.after_the_fact:
        raise ContractViolation("a review after the fact cannot authorise an action")
    if record.approval_id not in (None, item.approval_id):
        raise DigestMismatch("this action waits for a different approval")
    if item.action_id != record.intent.action_id or item.action_digest != record.intent.digest:
        raise DigestMismatch(f"approval {item.approval_id} is for a different action")


def require(count: Count, behind: frozenset[str]) -> tuple[str, ...]:
    item = count.item
    if count.standing is Standing.PENDING:
        raise ApprovalRequired(PublicCode.NEEDS_APPROVAL.value, run_id=item.run_id,
                               action_id=item.action_id, approval_id=item.approval_id)
    if count.standing is not Standing.APPROVED:
        reason = count.standing.value
        raise PolicyDenied(f"approval {reason}", reason_code=f"approval_{reason}")
    apply(count.standing, "spend", item)
    who = names(count)
    if set(map(person_key, behind)).intersection(map(person_key, who)):
        raise PolicyDenied(
            "an approver has since done a conflicting step", reason_code="separation_of_duties"
        )
    return who

def check_people(record: ActionRecord, item: ApprovalItem | None, votes: Sequence[Vote],
                 *, behind: frozenset[str], now: datetime) -> tuple[str, ...]:
    if person_key(record.intent.principal_id) in set(map(person_key, behind)):
        raise PolicyDenied(
            "the same person did a conflicting step", reason_code="separation_of_duties"
        )
    return require(derive(item, votes, False, now), behind) if item else ()

def valid(vote: Vote) -> bool:
    return (isinstance(vote.decided_at, datetime) and isinstance(vote.expires_at, datetime)
            and isinstance(vote.approver_authority, frozenset))

def outcome(vote: Vote) -> str:
    return vote.outcome.value

def consistent(item: ApprovalItem, spent: bool, action: ActionRecord,
               votes: Sequence[Vote]) -> bool:
    if spent != (not item.after_the_fact and bool(action.start_sequence)):
        return False
    if not spent:
        return True
    if action.started_at is None:
        return False
    count = derive(item, votes, False, action.started_at)
    return count.standing is Standing.APPROVED and names(count) == action.approvers

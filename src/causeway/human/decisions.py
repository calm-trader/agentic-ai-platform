"""The human decision service.

Human approval is the most expensive control here and the easiest to ruin. Six
rules keep it real:

* **Not the requester.** In 0.1 the person who asked could approve themselves.
* **The right authority, freshly proven.** An approver is an authenticated person,
  signed in with more than a password and not long ago, who holds an authority the
  capability named.
* **Bound to what was shown.** A vote covers the action digest and the digest of the
  packet, so it cannot be moved to another action or another description of it.
* **The guard writes the packet.** Text from the agent sits apart, marked as such.
* **Silence denies.** A window that lapses is a no. A review after the fact is different:
  the action already ran, so a late answer still counts and is marked as late.
* **Reading is on file.** ``pending``, ``look`` and ``tally`` take somebody who signed in,
  answer only for that person's tenant, and record who read. Nobody votes on a packet they
  did not open. Which roles of a tenant may read is for the screen to decide: auditors and
  operators need these calls, and hold no right to approve.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any

from ..authority.signer import Signer
from ..contracts.action import ActionIntent
from ..contracts.evidence import EventDomain
from ..contracts.human import (
    ApprovalItem,
    ApprovalRequirement,
    DecisionOutcome,
    EvidencePacket,
    Vote,
)
from ..contracts.identity import (
    AuthStrength,
    Principal,
    PrincipalKind,
    check_principal,
    check_reader,
)
from ..contracts.policy import PolicyDecision, PublicCode
from ..contracts.risk import RiskTier
from ..contracts.store import EventDraft, Store
from ..errors import ContractViolation, ReplayDetected, SignatureInvalid
from ..evidence import events
from ..ids import new_approval_id
from ..registry.capability import Capability
from ..stores._rules import NEVER_RAN, VOTABLE, is_answered

DEFAULT_WINDOW = timedelta(hours=4)
"""How long reviewers have before the item lapses into a denial."""

DEFAULT_VALIDITY = timedelta(minutes=30)
"""How long one vote may be used. Short, because the world the reviewer saw moves on. Once
it is over, the same person may open the packet again and renew their yes."""

DEFAULT_SIGN_IN_WINDOW = timedelta(minutes=5)
"""How old a sign-in may be when someone votes. After that it proves who sat down at the
screen, and not who is there now."""

FALLBACK_REQUIREMENT = ApprovalRequirement(
    queue="platform-review", authority=frozenset({"platform-approver"})
)
"""Used when policy sends an action to a person and the capability named nobody."""


class Standing(StrEnum):
    """Where an approval item stands right now."""

    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    EXPIRED = "expired"
    CLOSED = "closed"
    """The action was called off before anybody's answer could count, such as with its run."""


@dataclass(frozen=True, slots=True)
class Tally:
    """An item's standing, and who brought it there. Nothing of the packet and nothing the
    voters wrote: that takes ``look``, which also asks for a reason."""

    standing: Standing
    quorum: int
    deciders: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Count:
    """What the guard counts from: the item with its packet, and the votes that decided it."""

    standing: Standing
    item: ApprovalItem
    votes: tuple[Vote, ...]


@dataclass(frozen=True, slots=True)
class QueueEntry:
    """One line on a queue screen. It holds nothing about the person or the arguments,
    because listing a queue asks for no reason. Open an item with ``look``."""

    approval_id: str
    action_id: str
    run_id: str
    tenant: str
    queue: str
    title: str
    capability: str
    risk_tier: RiskTier
    requester_id: str
    authority: frozenset[str]
    """Whoever holds one of these roles may decide."""
    quorum: int
    requested_at: datetime
    expires_at: datetime
    after_the_fact: bool

    @staticmethod
    def of(item: ApprovalItem) -> QueueEntry:
        """The line for one item."""
        return QueueEntry(
            approval_id=item.approval_id,
            action_id=item.action_id,
            run_id=item.run_id,
            tenant=item.tenant,
            queue=item.requirement.queue,
            title=item.packet.title,
            capability=item.packet.capability,
            risk_tier=item.packet.risk_tier,
            requester_id=item.requester_id,
            authority=item.requirement.authority,
            quorum=item.requirement.quorum,
            requested_at=item.requested_at,
            expires_at=item.expires_at,
            after_the_fact=item.after_the_fact,
        )


def count_votes(store: Store, signer: Signer, approval_id: str, *, now: datetime) -> Count:
    """Count the votes that are signed, unspent and still in date. For the guard, which
    also has to compare the packet.

    It returns the packet and records nothing, so it is no method of the service that an
    application holds. A person asks ``tally``, or ``look`` for the packet.

    One denial decides it. A reviewer who saw a problem is not outvoted. A person who
    renewed their yes counts once. The answer to a review does not lapse.
    """
    item, votes, spent = store.approval(approval_id)
    for vote in votes:
        if not signer.verify("vote", vote.signed_body(), vote.signature, vote.key_id):
            raise SignatureInvalid(f"a vote on {approval_id} failed verification")
        if (vote.action_digest, vote.packet_digest) != (item.action_digest, item.packet_digest):
            raise SignatureInvalid(f"a vote on {approval_id} is for something else")
    if any(vote.outcome is DecisionOutcome.DENIED for vote in votes):
        return Count(Standing.DENIED, item, votes)
    if spent or (now >= item.expires_at and not item.after_the_fact):
        return Count(Standing.EXPIRED, item, votes)
    live = tuple(v for v in votes if v.stands(item, now))
    if len({v.approver_id for v in live}) >= item.requirement.quorum:
        return Count(Standing.APPROVED, item, live)
    return Count(Standing.PENDING, item, live)


def _is_answered(store: Store, signer: Signer, review: ApprovalItem) -> bool:
    """An answer to a review does not lapse, so the time does not matter here. With a
    vote that does not verify, the review stays in the queue for somebody to look at."""
    try:
        count = count_votes(store, signer, review.approval_id, now=review.requested_at)
    except SignatureInvalid:
        return False
    return count.standing is not Standing.PENDING


def overdue_reviews(
    store: Store, signer: Signer, person: Principal, *, now: datetime
) -> tuple[QueueEntry, ...]:
    """Reviews of this person's emergencies that are past their date and not answered, for
    ``Platform.begin``. Without what they are about, because no read is recorded here.

    Without those whose action still waits: nobody can answer them yet. And without those
    whose action was called off: nothing ran, so there is nothing to review.
    """
    return tuple(
        QueueEntry.of(item)
        for item in store.approvals()
        if item.after_the_fact
        and (item.requester_id, item.tenant) == (person.id, person.tenant)
        and now >= item.expires_at
        and store.action(item.action_id).status not in VOTABLE
        and not _is_answered(store, signer, item)
    )


def _money(amount: Decimal) -> str:
    """An amount as people write it: ``40.00`` for 40, and never rounded."""
    whole, _, rest = f"{amount:f}".partition(".")
    return f"{whole}.{rest.ljust(2, '0')}"


class HumanDecisionService:
    """Opens review items, takes votes, and counts them."""

    def __init__(
        self,
        *,
        store: Store,
        signer: Signer,
        window: timedelta = DEFAULT_WINDOW,
        validity: timedelta = DEFAULT_VALIDITY,
        sign_in_window: timedelta = DEFAULT_SIGN_IN_WINDOW,
    ) -> None:
        """``sign_in_window`` is how old a reviewer's sign-in may be. A platform passes the
        step-up window of its policy."""
        self._store = store
        self._signer = signer
        self._window = window
        self._validity = validity
        self._sign_in_window = sign_in_window

    def open(
        self,
        *,
        intent: ActionIntent,
        capability: Capability,
        decision: PolicyDecision,
        quorum: int,
        agent_note: str,
        now: datetime,
        preview: Mapping[str, str] | None = None,
        releases: frozenset[str] = frozenset(),
        excluded: frozenset[str] = frozenset(),
        after_the_fact: bool = False,
        expires_at: datetime | None = None,
        approval_id: str | None = None,
        emergency: str | None = None,
    ) -> ApprovalItem:
        """Open one item for one action. The packet is rendered here, from the action.
        ``emergency`` is the reason given for one, if the run was opened in an emergency.

        With an ``approval_id``, a second item under the same id is refused.
        """
        requirement = capability.approval or FALLBACK_REQUIREMENT
        packet = EvidencePacket(
            title=capability.summary,
            capability=f"{capability.id}@{capability.version}",
            risk_tier=capability.risk_tier,
            arguments=dict(intent.arguments),
            purpose=intent.purpose,
            requested_by=intent.principal_id,
            policy_rationale=decision.explanation,
            resource=intent.resource,
            subject=intent.subject,
            destination=intent.destination,
            amount_display=(
                f"{_money(intent.amount)} {intent.currency}" if intent.amount is not None else None
            ),
            facts=tuple(f"{f.name}: {f.holds} ({f.source} {f.ref})" for f in decision.facts),
            waived_facts=tuple(sorted(decision.waived_facts)),
            emergency=emergency,
            signals=tuple(f"{k}={v:.2f}" for k, v in sorted(decision.signals.items())),
            preview=dict(preview or {}),
            releases=tuple(sorted(releases)),
            rollback=capability.compensation_capability,
            agent_note=agent_note,
        )
        item = ApprovalItem(
            approval_id=approval_id or new_approval_id(),
            action_id=intent.action_id,
            action_digest=intent.digest,
            packet_digest=packet.digest,
            run_id=intent.run_id,
            tenant=intent.tenant,
            requester_id=intent.principal_id,
            requirement=replace(requirement, quorum=max(quorum, requirement.quorum)),
            requested_at=now,
            expires_at=expires_at or now + self._window,
            packet=packet,
            excluded=excluded,
            after_the_fact=after_the_fact,
        )
        self._store.save_approval(item)
        return item

    def look(self, approval_id: str, *, reader: Principal, reason: str) -> ApprovalItem:
        """Open one item for a person, with everything the packet holds in clear.

        ``reader`` is the person who signed in. Somebody of another tenant is refused, and
        that they tried is recorded. Which roles may read is for the screen to check.

        The look is recorded before anything is returned, under the reader's own id and
        with the reference of the person the action is about, so that ``history_for``
        can name who read it. ``store.approval`` returns the same and records nothing: it
        is there for the guard.
        """
        check_reader(reader)
        if not reason.strip():
            raise ContractViolation("opening a packet needs a reader and a reason")
        item, _, _ = self._store.approval(approval_id)
        self._check_reader(item, reader)
        subject = item.packet.subject
        self._store.append(
            EventDraft(
                domain=EventDomain.HUMAN,
                event_type=events.PACKET_OPENED,
                run_id=item.run_id,
                tenant=item.tenant,
                actor=reader.id,
                action_id=item.action_id,
                payload={"approval_id": approval_id, "packet_digest": item.packet_digest},
                protected={"reason": reason},
                subject_ref=(
                    events.subject_ref(self._signer, tenant=item.tenant, subject=subject)
                    if subject
                    else None
                ),
            )
        )
        return item

    def _check_reader(self, item: ApprovalItem, reader: Principal) -> None:
        check_reader(reader)
        if reader.tenant == item.tenant:
            return
        self._store.append(
            EventDraft(
                domain=EventDomain.HUMAN,
                event_type=events.POLICY_DENIED,
                run_id=item.run_id,
                tenant=item.tenant,
                actor=reader.id,
                payload={"public_code": PublicCode.NOT_PERMITTED.value, "retryable": False},
                # Without the action's id in the open: ``why`` answers why that was refused.
                protected={
                    "reason_code": "reader_of_another_tenant",
                    "approval_id": item.approval_id,
                    "reader_tenant": reader.tenant,
                },
            )
        )
        raise ContractViolation("this approval belongs to another tenant")

    def _has_opened(self, item: ApprovalItem, person: str) -> bool:
        """Whether this person opened this packet, and did so since their last vote on it."""
        opened = {"approval_id": item.approval_id, "packet_digest": item.packet_digest}
        found = False
        for event in self._store.events(run_id=item.run_id):
            if event.actor != person or event.payload.get("approval_id") != item.approval_id:
                continue
            if event.event_type == events.VOTE_CAST:
                found = False
            elif event.event_type == events.PACKET_OPENED and dict(event.payload) == opened:
                found = True
        return found

    def _check_reviewer(self, item: ApprovalItem, person: str) -> None:
        """A review after the fact is for someone who did not approve the action, and for
        an action that is no longer waiting. Else a person could review first and approve
        second. Looked up now, because the review can be opened before the last yes."""
        action = self._store.action(item.action_id)
        if action.status in VOTABLE:
            raise ContractViolation("the action has not run yet, so there is nothing to review")
        if action.approval_id is not None:
            _, votes, _ = self._store.approval(action.approval_id)
            if any(vote.approver_id == person for vote in votes):
                raise ContractViolation("whoever decided on the action cannot review it")

    def vote(
        self,
        *,
        approval_id: str,
        approver: Principal,
        outcome: DecisionOutcome,
        packet_digest: str,
        now: datetime,
        rationale: str = "",
    ) -> Vote:
        """Record one reviewer's decision.

        ``packet_digest`` comes from the screen the reviewer looked at. If it is not
        the packet on file, they were shown something else and the vote is refused. So it
        is when ``look`` has no record that this person opened this packet. A review
        after the fact can be answered late, and its event then says so.

        A yes can be taken back with a no while the action still waits, and renewed once it
        has lapsed, each after another ``look``. Every vote stays on file and a person counts
        once. A no is final. A review closes
        with its answer: one no, or as many yes as it needs. Nobody can add to it after that.
        """
        check_principal(approver)
        item, votes, spent = self._store.approval(approval_id)
        if outcome is DecisionOutcome.EXPIRED:
            raise ContractViolation("a reviewer approves or denies; only time expires an item")
        late = now >= item.expires_at
        if spent or (late and not item.after_the_fact):
            raise ContractViolation(f"approval {approval_id} is closed")
        if packet_digest != item.packet_digest:
            raise ContractViolation("the reviewer was shown a different packet")
        if approver.tenant != item.tenant or approver.kind is not PrincipalKind.HUMAN:
            raise ContractViolation("only a person in the same tenant can decide this")
        if approver.id == item.requester_id:
            raise ContractViolation("the requester cannot decide their own action")
        if approver.id in item.excluded:
            raise ContractViolation("whoever did a conflicting step cannot decide this one")
        if approver.auth_strength < AuthStrength.MULTI_FACTOR:
            raise ContractViolation("approving needs multi-factor authentication")
        proven = approver.authenticated_at
        if proven is None or not timedelta(0) <= now - proven <= self._sign_in_window:
            raise ContractViolation("the reviewer has to sign in again before deciding")
        held = approver.roles & item.requirement.authority
        if not held:
            raise ContractViolation("the approver does not hold a required authority")
        if item.after_the_fact and is_answered(item, votes):
            raise ContractViolation(f"review {approval_id} is already answered")
        mine = [prior for prior in votes if prior.approver_id == approver.id]
        if any(prior.bars(outcome, item, now) for prior in mine):
            raise ReplayDetected(f"{approver.id} has already decided {approval_id}")
        if item.after_the_fact:
            self._check_reviewer(item, approver.id)
        if not self._has_opened(item, approver.id):
            raise ContractViolation("the reviewer has not opened this packet; call look first")

        vote = Vote(
            approval_id=approval_id,
            action_digest=item.action_digest,
            packet_digest=item.packet_digest,
            outcome=outcome,
            approver_id=approver.id,
            approver_authority=held,
            decided_at=now,
            expires_at=(
                now + self._validity
                if item.after_the_fact
                else min(now + self._validity, item.expires_at)
            ),
            rationale=rationale,
        )
        signature, key_id = self._signer.sign("vote", vote.signed_body())
        vote = replace(vote, signature=signature, key_id=key_id)
        self._store.add_vote(
            vote,
            cast_before=len(mine),
            event=EventDraft(
                domain=EventDomain.HUMAN,
                event_type=events.VOTE_CAST,
                run_id=item.run_id,
                tenant=item.tenant,
                actor=approver.id,
                action_id=item.action_id,
                payload={"approval_id": approval_id, "outcome": outcome.value, "late": late},
                protected={"rationale": rationale, "authority": sorted(held)},
            ),
        )
        return vote

    def tally(self, approval_id: str, *, reader: Principal, now: datetime) -> Tally:
        """Where an item stands, for somebody of the same tenant. Closed, when the action was
        called off with its run or for another reason that is not an answer. For what is in it use
        ``look``. The answer names who decided, so who asked is recorded."""
        check_reader(reader)
        count = count_votes(self._store, self._signer, approval_id, now=now)
        self._check_reader(count.item, reader)
        self._note_queue_read(reader, {"approval_id": approval_id})
        action = self._store.action(count.item.action_id)
        standing = count.standing
        if (
            action.status in NEVER_RAN
            and standing is not Standing.DENIED
            and action.reason_code != "approval_expired"
        ):
            standing = Standing.CLOSED
        return Tally(
            standing=standing,
            quorum=count.item.requirement.quorum,
            deciders=tuple(sorted({vote.approver_id for vote in count.votes})),
        )

    def pending(self, *, reader: Principal, queue: str | None = None) -> tuple[QueueEntry, ...]:
        """Open items of the reader's own tenant, without what is in them. A review after the
        fact leaves the queue once it is answered, and only then.

        Each call is one event with who read and how many there were. A screen that asks
        every second fills the chain, so ask when a person does.
        """
        check_reader(reader)
        entries = tuple(
            QueueEntry.of(item)
            for item in self._store.approvals(queue=queue)
            if item.tenant == reader.tenant
            and not (item.after_the_fact and _is_answered(self._store, self._signer, item))
        )
        self._note_queue_read(reader, {"returned": len(entries)})
        return entries

    def _note_queue_read(self, reader: Principal, payload: Mapping[str, Any]) -> None:
        self._store.append(
            EventDraft(
                domain=EventDomain.HUMAN,
                event_type=events.QUEUE_READ,
                run_id=events.PLATFORM,
                tenant=reader.tenant,
                actor=reader.id,
                payload=payload,
            )
        )

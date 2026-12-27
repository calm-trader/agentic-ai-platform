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
* **Silence closes the request.** Only a vote counts as a no. For a review after the fact,
  the action already ran, so a late answer still counts and is marked as late.
* **Reading is on file.** ``pending``, ``look`` and ``tally`` take somebody who signed in,
  answer only for that person's tenant, and record who read. Nobody votes on a packet they
  did not open. Which roles of a tenant may read is for the screen to decide: auditors and
  operators need these calls, and hold no right to approve.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from ..authority.signer import Signer
from ..contracts.action import ActionIntent, ExecutionReceipt, ResultClass, named_ids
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
    party_key,
    person_key,
)
from ..contracts.policy import PolicyDecision
from ..contracts.risk import RiskTier, Touches
from ..contracts.store import (
    OPEN_OUTCOMES,
    ActionRecord,
    ActionStatus,
    EventDraft,
    Store,
)
from ..errors import ContractViolation, PolicyDenied, ReplayDetected, SignatureInvalid
from ..evidence import events
from ..ids import new_approval_id
from ..policy.pack import _enough_reason
from ..protect.detect import format_problem, joiners, links_in, review_reason
from ..registry.capability import Capability
from ..registry.currency import display_amount
from ..stores._rules import NEVER_RAN, VOTABLE, earlier_noes, is_answered, rejected_result, votes_by

DEFAULT_WINDOW = timedelta(hours=4)
"""How long reviewers have before an approval request expires."""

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


_STALE = "This request is out of date and nothing was started. Please ask for a new request."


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
    stale: bool = False

    @staticmethod
    def of(item: ApprovalItem, *, stale: bool = False) -> QueueEntry:
        """The line for one item."""
        return QueueEntry(
            approval_id=item.approval_id,
            action_id=item.action_id,
            run_id=item.run_id,
            tenant=item.tenant,
            queue=item.requirement.queue,
            title=_STALE if stale else item.packet.title,
            stale=stale,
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
    if len({person_key(v.approver_id) for v in live}) >= item.requirement.quorum:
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


def _change_notice(change: ActionRecord, when: datetime, now: datetime) -> str:
    who = change.intent.principal_id
    minutes = int((now - when).total_seconds() // 60)
    age = "less than a minute" if minutes < 1 else (
        "1 minute" if minutes == 1 else f"{minutes} minutes"
    )
    uncertain = (
        change.status in OPEN_OUTCOMES or change.status is ActionStatus.PART_DONE
        or not change.receipt or change.receipt.verified is not True
    )
    if not change.writes_address or uncertain:
        return (f"{who} tried {age} ago and may have changed the address. "
                "The change is still in doubt. Check the address before approval.")
    return f"The address on file was changed {age} ago by {who}"


def _review_marks(value: Any, field: str) -> list[str]:
    """Cover the whole packet, including titles, ids and facts from records."""
    if isinstance(value, Mapping):
        return [mark for key, part in value.items() for item in (key, part)
                for mark in _review_marks(item, f"{field} {key}")]
    if isinstance(value, (tuple, list)):
        return [mark for part in value for mark in _review_marks(part, field)]
    if isinstance(value, str):
        if problem := format_problem(value):
            raise PolicyDenied(f"review packet: {problem}", reason_code="hidden_character")
        return list(joiners(value, field))
    return []


class HumanDecisionService:
    """Writes review items, takes votes, and counts them."""

    def __init__(
        self,
        *,
        store: Store,
        signer: Signer,
        build: str,
        window: timedelta = DEFAULT_WINDOW,
        validity: timedelta = DEFAULT_VALIDITY,
        sign_in_window: timedelta = DEFAULT_SIGN_IN_WINDOW,
        prove: Callable[[Principal], None] | None = None,
    ) -> None:
        """``sign_in_window`` is how old a reviewer's sign-in may be. A platform passes the
        step-up window of its policy."""
        self._store = store
        self._signer = signer
        self._build = build
        self._window = window
        self._validity = validity
        self._sign_in_window = sign_in_window
        self._prove = prove

    @staticmethod
    def _outcome(item: ActionRecord) -> str:
        name, action = item.intent.capability, item.intent.action_id
        if item.landed_unverified:
            what = "Paid out" if Touches.MONEY in (item.touches or ()) else "Landed"
            return f"{what}, not confirmed: {name} ({action})"
        return f"Open outcome: {name} {item.status.value} ({action})"

    def _doubts(self, intent: ActionIntent) -> tuple[str, ...]:
        if intent.subject is None:
            return ()
        return tuple(
            self._outcome(item)
            for status in sorted(OPEN_OUTCOMES)
            for item in self._store.actions(
                tenant=intent.tenant, status=status, subject=intent.subject,
            )
            if item.intent.action_id != intent.action_id
        )

    def prepare(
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
        address_changes: tuple[tuple[ActionRecord, datetime], ...] = (),
        read_before: tuple[str, ...] = (),
        after_the_fact: bool = False,
        expires_at: datetime | None = None,
        approval_id: str | None = None,
        emergency: str | None = None,
    ) -> ApprovalItem:
        """Write one item for one action. The packet is rendered here, from the action.
        ``emergency`` is the reason given for one, if the run was opened in an emergency.

        Nothing is stored yet. The guard hands the item to the store together with the move
        of its action and the event, so none of the three can be there without the others.
        """
        requirement = capability.approval or FALLBACK_REQUIREMENT
        shown = dict(preview or {})
        history = earlier_noes(intent, now, self._store.denials(intent))
        texts = [agent_note, *history]
        for value in intent.arguments.values():
            for part in value if isinstance(value, (list, tuple)) else (value,):
                if isinstance(part, str):
                    texts.append(part)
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
                f"{display_amount(intent.amount, intent.currency)} {intent.currency}"
                if intent.amount is not None else None
            ),
            facts=(
                *(_change_notice(change, at, now) for change, at in address_changes),
                *history,
                *(f"{f.name}: {f.holds} ({f.source} {f.ref})" for f in decision.facts),
                *self._doubts(intent),
            ),
            address_starts={w.intent.action_id: w.list_start for w, _ in address_changes
                            if w.item_tags},
            waived_facts=tuple(sorted(decision.waived_facts)),
            emergency=emergency,
            signals=tuple(f"{k}={v:.2f}" for k, v in sorted(decision.signals.items())),
            preview=shown,
            bounds={arg.name: arg.bounds for arg in capability.arguments if arg.bounds},
            links=links_in(shown, *texts),
            releases=tuple(sorted(releases)),
            rollback=capability.compensation_capability,
            agent_note=agent_note,
            read_before=read_before,
        )
        marks = tuple(mark for field in fields(packet)
                      for mark in _review_marks(getattr(packet, field.name), field.name))
        packet = replace(packet, facts=packet.facts + marks)
        return ApprovalItem(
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
            address_changes=tuple(w.intent.action_id for w, _ in address_changes),
            excluded=excluded.union(
                *(w.behind_address for w, _ in address_changes)
            ),
            after_the_fact=after_the_fact,
        )

    def look(self, approval_id: str, *, reader: Principal, reason: str) -> ApprovalItem:
        """Open one item for a person, with everything the packet holds in clear.

        ``reader`` is the person who signed in. Somebody of another tenant is refused, and
        that they tried is recorded. Which roles may read is for the screen to check.

        The look is recorded before anything is returned, under the reader's own id and
        with the reference of the person the action is about, so that ``history_for``
        can name who read it. ``store.approval`` returns the same and records nothing: it
        is there for the guard.
        """
        if self._prove is not None:
            self._prove(reader)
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
        if reader.tenant == item.tenant:
            return
        self._store.append(
            events.reader_refused(
                reader, run_id=item.run_id, tenant=item.tenant, approval_id=item.approval_id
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
            if any(person_key(vote.approver_id) == person_key(person) for vote in votes):
                raise ContractViolation("whoever decided on the action cannot review it")

    def _done_items(self, intent: ActionIntent) -> tuple[int, str]:
        history = self._store.events(run_id=intent.run_id)
        return events.item_progress(history).get(intent.action_id, (0, ""))

    def _authority(
        self, approver: Principal, now: datetime, tenant: str, requester: str,
        requirement: ApprovalRequirement, excluded: frozenset[str],
        named: frozenset[str] = frozenset(),
    ) -> frozenset[str]:
        if approver.tenant != tenant or approver.kind is not PrincipalKind.HUMAN:
            raise ContractViolation("only a person in the same tenant can decide this")
        who = person_key(approver.id)
        if who == person_key(requester):
            raise ContractViolation("the requester cannot decide their own action")
        if who in map(person_key, excluded):
            raise ContractViolation("whoever did a conflicting step cannot decide this one")
        # A named party is typed, so a leading zero can be the same person here.
        if not requirement.named_may_decide and (
            who in map(person_key, named) or party_key(approver.id) in map(party_key, named)
        ):
            raise ContractViolation("the action names this person, so somebody else has to decide")
        if approver.auth_strength < AuthStrength.MULTI_FACTOR:
            raise ContractViolation("approving needs multi-factor authentication")
        proven = approver.authenticated_at
        if proven is None or not timedelta(0) <= now - proven <= self._sign_in_window:
            raise ContractViolation("the reviewer has to sign in again before deciding")
        held = approver.roles & requirement.authority
        if not held:
            raise ContractViolation("the approver does not hold a required authority")
        return held

    def _terms(self, record: ActionRecord) -> tuple[ApprovalRequirement, frozenset[str]]:
        """Use the original authority and exclusions even after a change of policy."""
        requirement = record.requirement
        excluded: frozenset[str] = frozenset()
        if record.approval_id:
            item, _, _ = self._store.approval(record.approval_id)
            requirement, excluded = item.requirement, item.excluded
        if requirement is None:
            raise ContractViolation("settlement: missing original terms: restore the action record")
        return requirement, excluded

    def settle(
        self, *, action_id: str, person: Principal, happened: bool, reason: str, now: datetime,
    ) -> None:
        """Record what a person found. A yes never verifies the result."""
        if self._prove is not None:
            self._prove(person)
        check_principal(person)
        if type(happened) is not bool:
            raise ContractViolation("settlement: uncertain answer: write happened=True or False")
        if not isinstance(reason, str) or not _enough_reason(reason):
            raise ContractViolation("settlement: short reason: write at least four words")
        record = self._store.action(action_id)
        intent = record.intent
        if (record.status not in (ActionStatus.UNKNOWN, ActionStatus.UNVERIFIED)
                or record.settled_by_person):
            raise ContractViolation("settlement: no doubt: choose an unknown or unverified action")
        if record.tier is None:
            raise ContractViolation("settlement: missing original terms: restore the action record")
        requirement, excluded = self._terms(record)
        held = self._authority(
            person, now, intent.tenant, intent.principal_id, requirement, excluded,
            named_ids(intent, besides=requirement.decider_arguments),
        )
        index = count = None
        previous = ""
        if intent.items_argument:
            count = len(intent.arguments[intent.items_argument])
            index, previous = self._done_items(intent)
            if index >= count:
                raise ContractViolation("list: every item finished: call guard.reconcile")
        receipt = record.receipt or ExecutionReceipt(
            action_id=action_id, action_digest=intent.digest, build=intent.build,
            run_id=intent.run_id, capability=intent.capability, risk_tier=record.tier,
            result_class=ResultClass.UNVERIFIED, executed_at=record.updated_at,
            notes=("reply lost",),
            policy_version=record.policy_version, decision_id=record.decision_id,
            evidence_ref=f"action:{action_id}", idempotency_key=intent.idempotency_key,
            approval_id=record.approval_id, compensation_capability=record.compensation,
        )
        if rejected_result(record, previous):
            receipt = replace(receipt, verified=False)
        body = dict(action_id=action_id, digest=intent.digest, person=person.id, index=index,
                    happened=happened, reason=reason, authority=sorted(held), at=now)
        signature, key_id = self._signer.sign("vote", body)
        event = EventDraft(
            domain=EventDomain.HUMAN, event_type=events.SETTLEMENT, run_id=intent.run_id,
            tenant=intent.tenant, actor=person.id, action_id=action_id,
            payload={"happened": happened, "index": index},
            protected={**body, "signature": signature, "key_id": key_id},
            subject_ref=events.subject_ref(
                self._signer, tenant=intent.tenant, subject=intent.subject
            )
            if intent.subject else None,
        )
        self._store.settle_action(record, event, replace(receipt, items=count, items_done=index),
                                  requirement.quorum)

    def _stale(self, item: ApprovalItem, intent: ActionIntent | None = None) -> bool:
        # The build includes policy. Reviews after the fact concern work already done.
        if item.after_the_fact:
            return False
        return (intent or self._store.action(item.action_id).intent).build != self._build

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
        if self._prove is not None:
            self._prove(approver)
        check_principal(approver)
        item, votes, spent = self._store.approval(approval_id)
        if outcome is DecisionOutcome.EXPIRED:
            raise ContractViolation("a reviewer approves or denies; only time expires an item")
        late = now >= item.expires_at
        if spent or (late and not item.after_the_fact):
            raise ContractViolation(f"approval {approval_id} is closed")
        if packet_digest != item.packet_digest:
            raise ContractViolation("the reviewer was shown a different packet")
        intent = self._store.action(item.action_id).intent
        held = self._authority(
            approver, now, item.tenant, item.requester_id, item.requirement, item.excluded,
            named_ids(intent, vote=True, besides=item.requirement.decider_arguments),
        )
        if self._stale(item, intent):
            raise PolicyDenied(_STALE, reason_code="stale_code")
        if item.after_the_fact and is_answered(item, votes):
            raise ContractViolation(f"review {approval_id} is already answered")
        if any(
            person_key(prior.approver_id) == person_key(approver.id)
            and prior.bars(outcome, item, now) for prior in votes
        ):
            raise ReplayDetected(f"{approver.id} has already decided {approval_id}")
        if item.after_the_fact:
            self._check_reviewer(item, approver.id)
        if not self._has_opened(item, approver.id):
            raise ContractViolation("the reviewer has not opened this packet; call look first")

        if rationale:
            rationale = review_reason(rationale)
            if not rationale.strip():
                raise ContractViolation("reason: nothing readable: write a reason in visible text")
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
            cast_before=votes_by(votes, approver.id),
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
        if self._prove is not None:
            self._prove(reader)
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
        if self._prove is not None:
            self._prove(reader)
        check_reader(reader)
        entries = tuple(
            QueueEntry.of(item, stale=self._stale(item))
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

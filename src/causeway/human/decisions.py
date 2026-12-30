"""The human decision service.

The desk checks authority, packet access and signatures. The approval rule counts
votes at the supplied instant. The store repeats admission under the start lock.
"""

from __future__ import annotations

import warnings
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields, replace
from datetime import datetime, timedelta
from typing import Any

from .. import strict
from ..authority.signer import Signer
from ..canonical import digest, utc
from ..contracts.action import ActionIntent, PartyText, named_ids, record_parties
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
from ..contracts.risk import RiskTier
from ..contracts.store import (
    ActionRecord,
    EventDraft,
    Store,
)
from ..errors import (
    ConfigurationError,
    ContractViolation,
    PolicyDenied,
    SignatureInvalid,
)
from ..evidence import events
from ..ids import new_approval_id
from ..life import action as life
from ..life import approval as questions
from ..life.approval import Count, votes_by
from ..life.approval import Standing as Standing
from ..life.approval import Tally as Tally
from ..policy.pack import _enough_reason
from ..protect.detect import format_problem, joiners, links_in, review_reason
from ..registry.capability import Capability
from ..registry.currency import display_amount
from ..stores._rules import earlier_noes
from ..strict import duration, read, sync

DEFAULT_SIGN_IN_WINDOW = timedelta(minutes=5)
"""How old a sign-in may be when someone votes. After that it proves who sat down at the
screen, and not who is there now."""

FALLBACK_REQUIREMENT = ApprovalRequirement(
    queue="platform-review", authority=frozenset({"platform-approver"})
)
"""Used when policy sends an action to a person and the capability named nobody."""


@dataclass(frozen=True, slots=True)
class QueueEntry:
    """One queue line includes the requester id. Treat it as personal data.
    The subject and arguments require opening the packet with ``look``."""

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
            item.approval_id, item.action_id, item.run_id, item.tenant,
            queue=item.requirement.queue,
            title=life.STALE_QUESTION if stale else item.packet.title,
            stale=stale,
            capability=item.packet.capability,
            risk_tier=item.packet.risk_tier,
            requester_id=item.requester_id,
            authority=item.requirement.authority,
            quorum=item.requirement.quorum,
            requested_at=item.requested_at,
            expires_at=questions.deadline(item),
            after_the_fact=questions.review(item),
        )


def count_votes(store: Store, signer: Signer, approval_id: str, *, now: datetime) -> Count:
    return _count(signer, store.approval(approval_id), now)


def _count(signer: Signer, snapshot: tuple[ApprovalItem, tuple[Vote, ...], bool],
           now: datetime, *, action: ActionRecord | None = None) -> Count:
    item, votes, _ = snapshot
    _verify(signer, item, votes)
    end = life.review(action, tally=True) if action is not None else None
    return questions.derive(*snapshot, now, end=end)


def _verify(signer: Signer, item: ApprovalItem, votes: tuple[Vote, ...]) -> None:
    for vote in votes:
        if not signer.verify("vote", vote.signed_body(), vote.signature, vote.key_id):
            raise SignatureInvalid(
                f"vote on {item.approval_id}: failed verification: restore verifier {vote.key_id}"
            )
        if (vote.action_digest, vote.packet_digest) != (item.action_digest, item.packet_digest):
            raise SignatureInvalid(f"a vote on {item.approval_id} is for something else")


def reviewed(signer: Signer, item: ApprovalItem, votes: tuple[Vote, ...]) -> bool:
    """Use the votes read under the disposal lock. Hold on a missing verifier."""
    try:
        count = _count(signer, (item, votes, False), item.requested_at)
    except SignatureInvalid:
        return False
    return questions.answered(count)


def _is_answered(store: Store, signer: Signer, review: ApprovalItem) -> bool:
    return questions.answered(count_votes(
        store, signer, review.approval_id, now=review.requested_at))


def overdue_reviews(
    store: Store, signer: Signer, person: Principal, *, now: datetime
) -> tuple[QueueEntry, ...]:
    """Overdue, unanswered reviews for this requester, only after dispatch."""
    return tuple(
        QueueEntry.of(item)
        for item in questions.reviews(store.approvals(include_answered=True), due_by=now)
        if item.tenant == person.tenant and person_key(item.requester_id) == person_key(person.id)
        and life.review(store.action(item.action_id)) != "vote"
        and not _is_answered(store, signer, item)
    )


record_answer = life.record_answer


def packet_noes(
    intent: ActionIntent, now: datetime, denials: tuple[tuple[ActionRecord, Vote], ...],
    audience: str | None,
) -> tuple[str, ...]:
    """Keep all refusals for limits. Show only this app's reasons."""
    return earlier_noes(intent, now, [
        (row, vote) for row, vote in denials if record_answer(row, audience)
    ])


def address_reference(change: ActionRecord, audience: str | None, request: str) -> str:
    """Keep the warning checkable without naming another app's action."""
    if record_answer(change, audience):
        return change.intent.action_id
    return digest([request, change.intent.action_id])


def _change_notice(change: ActionRecord, when: datetime, now: datetime) -> str:
    who = change.intent.principal_id
    minutes = int((utc(now) - utc(when)).total_seconds() // 60)
    age = "less than a minute" if minutes < 1 else (
        "1 minute" if minutes == 1 else f"{minutes} minutes"
    )
    uncertain = not life.verified_effect(change)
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


def _doubt(record: ActionRecord) -> str:
    from ..contracts.risk import Touches
    status, landed = life.display(record, "doubt")
    name, key = record.intent.capability, record.intent.action_id
    if landed:
        what = "Paid out" if Touches.MONEY in (record.touches or ()) else "Landed"
        return f"{what}, not confirmed: {name} ({key})"
    return f"Open outcome: {name} {status} ({key})"


def _named(approver: Principal, named: frozenset[PartyText]) -> bool:
    who = person_key(approver.id)
    return who in map(person_key, named) or party_key(approver.id) in map(party_key, named)


class HumanDecisionService:
    """Writes review items, takes votes, and counts them."""

    def __init__(
        self,
        *,
        store: Store,
        signer: Signer,
        build: str,
        audience: str | None = None,
        sign_in_window: timedelta = DEFAULT_SIGN_IN_WINDOW,
        prove: Callable[[Principal], None] | None = None,
        can_read_packet: Callable[[Principal, str, str], bool] | None = None,
    ) -> None:
        """``sign_in_window`` is how old a reviewer's sign-in may be. A platform passes the
        step-up window of its policy."""
        self._store = store
        self._signer = signer
        self._build = build
        self._audience = audience
        self._sign_in_window = duration(sign_in_window, "approval.sign_in_window")
        self._can_read = None if can_read_packet is None else sync(can_read_packet, "packet reader")
        self._prove = prove

    def _here(self, run_id: str) -> bool:
        return self._audience is None or self._store.owns_run(run_id, self._audience)

    def check_reviews(self) -> None:
        """Do not retire a verification key while a review depends on it."""
        for item in questions.reviews(self._store.approvals(include_answered=True)):
            if self._here(item.run_id):
                try:
                    _is_answered(self._store, self._signer, item)
                except SignatureInvalid as exc:
                    raise ConfigurationError(str(exc)) from None

    def _doubts(self, intent: ActionIntent) -> tuple[str, ...]:
        if intent.subject is None:
            return ()
        return tuple(
            _doubt(item)
            for query in life.filters("open")
            for item in self._store.actions(tenant=intent.tenant, subject=intent.subject, **query)
            if item.intent.action_id != intent.action_id and record_answer(item, self._audience)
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
        now = utc(now)
        requirement = capability.approval or FALLBACK_REQUIREMENT
        shown = dict(preview or {})
        history = packet_noes(intent, now, self._store.denials(intent), self._audience)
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
            party_arguments=intent.party_arguments - requirement.decider_arguments,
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
                *(_change_notice(change, at, now) if record_answer(change, self._audience)
                  else "Check the address before approval. Another app reported a change."
                  for change, at in address_changes),
                *history,
                *(f"{f.name}: {f.holds} ({f.source} {f.ref})" for f in decision.facts),
                *self._doubts(intent),
            ),
            waived_facts=tuple(sorted(decision.waived_facts)),
            emergency=emergency,
            board=decision.board,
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
        until = utc(expires_at) if expires_at is not None else read(
            lambda value, _: value + requirement.window, now, "approval.window")
        packet = replace(packet, facts=packet.facts + marks, respond_by=until)
        return questions.request(
            approval_id or new_approval_id(), intent, packet,
            replace(requirement, quorum=max(quorum, requirement.quorum)), now, until,
            excluded.union(*(w.behind_address for w, _ in address_changes)), after_the_fact,
            tuple(address_reference(w, self._audience, intent.action_id)
                  for w, _ in address_changes),
        )

    def look(self, approval_id: str, *, reader: Principal, reason: str) -> ApprovalItem:
        """Open the packet for an authorised reader. Record both access and refused attempts.

        A subject reference lets history_for name the reader. The guard reads without
        recording a human opening, which never gives a reviewer permission to vote.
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
        # Voting checks the stored exclusions. A reader need not see other workers' ids.
        return replace(item, excluded=frozenset())

    def case_visible(self, record: ActionRecord, reader: Principal) -> bool:
        """A colleague sees an action id only through their right to read its packet."""
        if record_answer(record, self._audience, caller=(record.intent.run_id, reader)):
            return True
        try:
            check_reader(reader)
        except ContractViolation:
            return False
        return bool(record.approval_id and not life.erased(record)
                    and self._allowed(self._store.approval(record.approval_id)[0], reader))

    def _allowed(self, item: ApprovalItem, reader: Principal) -> bool:
        if reader.tenant != item.tenant or not self._here(item.run_id):
            return False
        if not item.requirement.named_may_decide:
            packet = item.packet
            if _named(reader, record_parties(packet.subject, packet.resource, packet.arguments,
                                             packet.party_arguments)):
                return False
        return (
            self._can_read is None
            or self._can_read(reader, item.requirement.queue, item.tenant) is True
        )

    def _check_reader(self, item: ApprovalItem, reader: Principal) -> None:
        if self._allowed(item, reader):
            return
        self._store.append(
            events.reader_refused(
                reader, run_id=item.run_id, tenant=item.tenant, approval_id=item.approval_id
            )
        )
        if reader.tenant != item.tenant:
            raise ContractViolation("this approval belongs to another tenant")
        raise ContractViolation(
            "approval: reader refused: ask the queue owner for access or choose another "
            "reader if the action names this person"
        )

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
        if life.review(action) == "vote":
            raise ContractViolation("the action has not run yet, so there is nothing to review")
        if action.approval_id is not None:
            _, votes, _ = self._store.approval(action.approval_id)
            if any(person_key(vote.approver_id) == person_key(person) for vote in votes):
                raise ContractViolation("whoever decided on the action cannot review it")

    def _authority(
        self, approver: Principal, now: datetime, tenant: str, requester: str | None,
        requirement: ApprovalRequirement, excluded: frozenset[str],
        named: frozenset[PartyText] = frozenset(),
    ) -> frozenset[str]:
        if approver.tenant != tenant or approver.kind is not PrincipalKind.HUMAN:
            raise ContractViolation("only a person in the same tenant can decide this")
        who = person_key(approver.id)
        if requester is not None and who == person_key(requester):
            raise ContractViolation("the requester cannot decide their own action")
        if who in map(person_key, excluded):
            raise ContractViolation("whoever did a conflicting step cannot decide this one")
        # A named party is typed, so a leading zero can be the same person here.
        if not requirement.named_may_decide and _named(approver, named):
            raise ContractViolation("the action names this person, so somebody else has to decide")
        if approver.auth_strength < AuthStrength.MULTI_FACTOR:
            raise ContractViolation("approving needs multi-factor authentication")
        proven = approver.authenticated_at
        if proven is None or not timedelta(0) <= utc(now) - utc(proven) <= self._sign_in_window:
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
        try:
            strict.boolean(happened, "settlement")
            reason = strict.text(reason, "settlement.reason")
            now = strict.moment(now, "settlement.now")
        except ConfigurationError as exc:
            raise ContractViolation(str(exc)) from None
        if not _enough_reason(reason):
            raise ContractViolation("settlement: short reason: write at least four words")
        record = self._store.action(action_id)
        intent = record.intent
        if not self._here(intent.run_id):
            raise ContractViolation("settlement: different app: use the original app")
        receipt, warning = life.settlement(record)
        requirement, excluded = self._terms(record)
        held = self._authority(
            person, now, intent.tenant, intent.principal_id, requirement, excluded,
            named_ids(intent, besides=requirement.decider_arguments),
        )
        body = dict(action_id=action_id, digest=intent.digest, person=person.id,
                    happened=happened, reason=reason, authority=sorted(held), at=now)
        signature, key_id = self._signer.sign("vote", body)
        event = EventDraft(
            domain=EventDomain.HUMAN, event_type=events.SETTLEMENT, run_id=intent.run_id,
            tenant=intent.tenant, actor=person.id, action_id=action_id,
            payload={"happened": happened},
            protected={**body, "signature": signature, "key_id": key_id},
            subject_ref=events.subject_ref(
                self._signer, tenant=intent.tenant, subject=intent.subject
            )
            if intent.subject else None,
        )
        if warning:
            warnings.warn(
                "settlement: a lookup never answered: check the source system now. "
                "A no allows a repeat.", stacklevel=2,
            )
        self._store.settle_action(record, event, receipt, requirement.quorum)

    def _stale(self, intent: ActionIntent) -> bool:
        # The build includes policy. Reviews after the fact concern work already done.
        return intent.build != self._build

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
        """Bind a signed vote to the packet this reviewer opened.

        A new look permits withdrawal or renewal of a lapsed yes. A no is final.
        Reviews can be late and close at their first decisive answer.
        """
        if self._prove is not None:
            self._prove(approver)
        check_principal(approver)
        try:
            now = strict.moment(now, "vote.now")
            rationale = strict.optional_text(rationale, "vote.rationale")
            packet_digest = strict.digest(packet_digest, "vote.packet")
        except ConfigurationError as exc:
            raise ContractViolation(f"vote: different packet: {exc}") from None
        snapshot = self._store.approval(approval_id)
        item, votes, _ = snapshot
        review, late = questions.check_window(snapshot, now, outcome)
        if packet_digest != item.packet_digest:
            raise ContractViolation("the reviewer was shown a different packet")
        if not self._here(item.run_id):
            raise ContractViolation("vote: different app: use the app that requested the vote")
        intent = self._store.action(item.action_id).intent
        held = self._authority(
            approver, now, item.tenant, item.requester_id, item.requirement, item.excluded,
            named_ids(intent, vote=True, besides=item.requirement.decider_arguments),
        )
        if not review and self._stale(intent):
            raise PolicyDenied(life.STALE_QUESTION, reason_code="stale_code")
        if review:
            _verify(self._signer, item, votes)
        questions.check_again(item, votes, approver.id, outcome, now, desk=True)
        if review:
            self._check_reviewer(item, approver.id)
        if not self._has_opened(item, approver.id):
            raise ContractViolation("the reviewer has not opened this packet; call look first")

        if rationale:
            rationale = review_reason(rationale)
            if not rationale.strip():
                raise ContractViolation("reason: nothing readable: write a reason in visible text")
        vote = questions.ballot(item, approver.id, held, outcome, now, rationale)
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
        """Record the read and show the standing and deciding people in one snapshot."""
        if self._prove is not None:
            self._prove(reader)
        check_reader(reader)
        before, action = self._store.approval_snapshot(approval_id)
        self._check_reader(before[0], reader)
        count = _count(self._signer, before, now, action=action)
        self._note_queue_read(reader, {"approval_id": approval_id})
        return questions.tally(count, action)

    def pending(self, *, reader: Principal, queue: str | None = None) -> tuple[QueueEntry, ...]:
        """List this reader's questions without exposing packets. Record one queue read."""
        if self._prove is not None:
            self._prove(reader)
        check_reader(reader)
        entries = []
        for item in self._store.approvals(queue=queue, include_answered=True):
            if not self._allowed(item, reader):
                continue
            review = questions.review(item)
            if review and _is_answered(self._store, self._signer, item):
                continue
            stale = not review and self._stale(self._store.action(item.action_id).intent)
            entries.append(QueueEntry.of(item, stale=stale))
        self._note_queue_read(reader, {"returned": len(entries)})
        return tuple(entries)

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

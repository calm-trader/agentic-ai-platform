"""The checks a store makes, as pure functions with no database in them."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, Decimal, localcontext
from typing import Any, Final
from urllib.parse import quote

from ..canonical import canonical_json, digest
from ..contracts.action import ActionIntent, ExecutionReceipt, ResultClass, resource_key
from ..contracts.human import ApprovalItem, DecisionOutcome, Vote
from ..contracts.identity import person_key
from ..contracts.limits import LimitCheck, LimitScope, limit_key
from ..contracts.risk import Touches
from ..contracts.store import (
    ENDED_RUNS,
    ONLY_WITH_ITS_CHANGE,
    TELLS_STATE,
    TOLD_BY,
    TRANSITIONS,
    ActionRecord,
    ActionStatus,
    EventDraft,
    delivered_items,
)
from ..errors import (
    ApprovalRequired,
    ContractViolation,
    CredentialUnavailable,
    DelegationExpired,
    DigestMismatch,
    FactUnavailable,
    LimitReached,
    PolicyDenied,
    PublicCode,
    ReplayDetected,
)
from ..evidence.events import MAX_OPEN_STRING, party_tag
from ..protect.detect import review_reason

MUTABLE: Final = frozenset(
    {
        "signals",
        "policy_version",
        "decision_id",
        "obligations",
        "receipt",
        "pending_fields",
        "created_tags",
        "reason_code",
        "retention_class",
        "released",
        "clear_labels",
    }
)
"""What a caller may change after creation. The intent, the delegation and the agent's note
may not: they are what policy judged and what the approver read. The approval may not
either, because the store sets it when it opens the item."""

VOTABLE: Final = frozenset({ActionStatus.PROPOSED, ActionStatus.WAITING})
"""While an action is here, a decision about it can still change something."""

NEVER_RAN: Final = frozenset({ActionStatus.DENIED, ActionStatus.STALE})
"""Closed before the start. Whatever was opened for it, an emergency's review too, is over."""

CAME_TO_NOTHING: Final = frozenset(
    {ActionStatus.DENIED, ActionStatus.STALE, ActionStatus.NOT_EXECUTED}
)
"""Nobody did anything here, so it does not stand in anyone's way."""

SCOPE_FIELD: Final[Mapping[LimitScope, str]] = {
    LimitScope.PRINCIPAL: "principal_id",
    LimitScope.SUBJECT: "subject",
    LimitScope.RESOURCE: "resource",
    LimitScope.TENANT: "tenant",
}

_SWITCH = re.compile(r"all|(domain|capability|model):\S+|tenant:.*\S.*", re.DOTALL)
"""A tenant's id comes from outside and may hold a space."""


def check_reference(record: ActionRecord, ref: object) -> None:
    if ref is not None and type(ref) not in (int, str):
        raise ContractViolation("reference: invalid type: use the original text or integer")
    if record.given_ref is not None and ref != record.given_ref:
        raise ContractViolation("reference: already known: keep the original reply id")


def moved(
    record: ActionRecord,
    *,
    expected: ActionStatus,
    to: ActionStatus,
    at: datetime,
    changes: Mapping[str, Any],
) -> ActionRecord:
    """The record after one legal move."""
    # A caller with no class to give says None, which must not erase one given before.
    if changes.get("retention_class", "") is None:
        changes = {k: v for k, v in changes.items() if k != "retention_class"}
    fixed = sorted(set(changes) - MUTABLE)
    if fixed:
        raise ContractViolation(f"{fixed} cannot change after an action is created")
    if to not in TRANSITIONS[expected]:
        raise ContractViolation(f"an action cannot move from {expected} to {to}")
    if record.status is not expected:
        raise ContractViolation(
            f"action {record.intent.action_id} is {record.status}, not {expected}"
        )
    updated = replace(record, status=to, updated_at=at, **changes)
    if expected is ActionStatus.UNVERIFIED and not record.verification_pending:
        # A later lookup can confirm delivery, but cannot reopen or pass a failed check.
        done = record.receipt.items_done if record.receipt else None
        receipt = updated.receipt
        if (to is ActionStatus.SUCCEEDED or updated.verification_pending
                or (receipt and (receipt.verified is True or receipt.items_done != done))):
            raise ContractViolation("action: verification failed: check the record")
    if record.landed_unverified and (
        not record.verification_pending or to is ActionStatus.NOT_EXECUTED
    ):
        raise ContractViolation("action: already recorded as landed: check the record")
    return updated


def rejected_result(record: ActionRecord, previous: str) -> bool:
    """A crash can leave the only record of a failed check on the item."""
    return previous == "unverified" or record.reason_code in {"wrong_record", "unverified"}


def settled_receipt(
    receipt: ExecutionReceipt, happened: bool,
) -> tuple[ActionStatus, ExecutionReceipt]:
    """The answer concerns one item. None of the later items was sent."""
    index = receipt.items_done
    if happened:
        notes = receipt.notes if "landed" in receipt.notes else (*receipt.notes, "landed")
        verified = False if receipt.verified is False else None
        receipt = replace(receipt, notes=notes, verified=verified)
        if receipt.items_done is None:
            return ActionStatus.UNVERIFIED, receipt
        # Delivery fixes the state. Only verification advances the count.
        if delivered_items(receipt.items_done, verified) == receipt.items:
            return ActionStatus.SUCCEEDED, receipt
    elif not receipt.items_done:
        return ActionStatus.NOT_EXECUTED, receipt
    else:
        # Only the prefix already verified by the guard remains.
        receipt = replace(receipt, verified=True, external_ref=None, output={}, notes=(),
                          result_class=ResultClass.PART_DONE)
    if index is not None and receipt.items is not None and receipt.items > index + 1:
        receipt = replace(receipt, notes=(*receipt.notes, f"{receipt.items - index - 1} not sent"))
    return ActionStatus.PART_DONE, receipt


def counted(record: ActionRecord, event: EventDraft) -> EventDraft:
    """A lookup gets its count from the receipt. It cannot stand in for a person."""
    if {"items_done", "items", "settled_by_person"}.intersection(event.payload):
        raise ContractViolation(
            "list: a count alone cannot confirm delivery: use settle_action for a settlement"
        )
    if not record.item_tags:
        return event
    total = len(record.item_tags)
    receipt = record.receipt
    done = receipt.items_done if receipt else None
    if record.status is ActionStatus.NOT_EXECUTED:
        done = 0
    if done is None or (receipt and receipt.items != total):
        raise ContractViolation("list: missing counts: supply a matching receipt")
    return replace(event, payload={**event.payload, "items": total, "items_done": done})


def settlement_outcome(status: ActionStatus, receipt: ExecutionReceipt) -> dict[str, Any]:
    landed = status is not ActionStatus.NOT_EXECUTED
    answer: dict[str, Any] = {"landed": "part_done" if status is ActionStatus.PART_DONE else landed}
    if landed:
        answer["verified"] = receipt.verified
    if receipt.items_done is not None:
        answer.update(items_done=receipt.items_done, items=receipt.items, settled_by_person=True)
    return answer


def check_told(
    intent: ActionIntent, told_by: str, events: Sequence[EventDraft], *, to: ActionStatus
) -> None:
    """Refuse a change of state unless exactly its own event comes with it.

    Everything that comes along must be about the same action. Another run or tenant would
    find it in their history, and this one would miss it.
    """
    telling = [event for event in events if event.event_type in TELLS_STATE]
    if [event.event_type for event in telling] != [told_by]:
        raise ContractViolation(f"becoming {to} needs its one event {told_by}")
    if any(event.event_type in ONLY_WITH_ITS_CHANGE - TELLS_STATE for event in events):
        raise ContractViolation("a vote or a review does not come with a change of state")
    for event in events:
        check_about(intent.action_id, intent.run_id, intent.tenant, event)
    if told_by == TOLD_BY[ActionStatus.UNKNOWN, ActionStatus.SUCCEEDED]:
        # Neither a yes nor a no tells a reader that only some items landed.
        payload = telling[0].payload
        landed = payload.get("landed")
        verified = payload.get("verified", True)
        if "items_done" in payload:
            _check_counts(intent, payload, to)
        if verified is not True and not payload.get("settled_by_person"):
            # A verifier may answer no without a reconciler to say if the call landed.
            unknown = "landed" in payload and landed is None
            agrees = (verified is False or verified is None) and (
                landed is True or unknown
            ) and to is ActionStatus.UNVERIFIED
        elif to is ActionStatus.UNVERIFIED:
            agrees = False
        elif to is ActionStatus.PART_DONE:
            agrees = landed == "part_done"
        else:
            agrees = landed is (to is ActionStatus.SUCCEEDED)
        if not agrees:
            raise ContractViolation(f"the event does not say that the action is {to}")


def _check_counts(intent: ActionIntent, payload: Mapping[str, Any], to: ActionStatus) -> None:
    binding = intent.items_argument
    total = len(intent.arguments[binding]) if binding else 0
    done = payload["items_done"]
    if type(done) is not int or not 0 <= done <= total or payload["items"] != total:
        raise ContractViolation("list: invalid counts: supply a matching receipt")
    if payload.get("settled_by_person") and payload["landed"] is not False:
        # A person can confirm one more delivery than the verifier.
        done = delivered_items(done, payload.get("verified"))
    if not (
        (done == total and to is ActionStatus.SUCCEEDED)
        or (0 < done < total and to is ActionStatus.PART_DONE)
        or (done == 0 and to is ActionStatus.NOT_EXECUTED)
        or (done < total and to is ActionStatus.UNVERIFIED)
    ):
        raise ContractViolation("list: inconsistent counts: check the receipt")


def check_about(action_id: str, run_id: str, tenant: str, event: EventDraft) -> None:
    """Refuse an event that belongs to another action, run or tenant."""
    if (event.action_id, event.run_id, event.tenant) != (action_id, run_id, tenant):
        raise ContractViolation(f"{event.event_type} is about another action, run or tenant")


def check_item_event(item: ApprovalItem, event: EventDraft, told_by: str, **says: Any) -> None:
    """Refuse an event that does not tell just this about ``item``."""
    if event.event_type != told_by:
        raise ContractViolation(f"this change is told by {told_by}")
    check_about(item.action_id, item.run_id, item.tenant, event)
    for name, value in {"approval_id": item.approval_id, **says}.items():
        if event.payload.get(name) != value:
            raise ContractViolation(f"the event does not say the same {name}")


def check_question(
    to: ActionStatus, item: ApprovalItem | None, events: Sequence[EventDraft]
) -> None:
    """An action waits for a question, and a question is only opened by an action that waits."""
    if (item is None) is (to is ActionStatus.WAITING):
        raise ContractViolation("an action waits with an approval item, and only then")
    if item is None:
        return
    if item.after_the_fact:
        raise ContractViolation("nobody waits for a review after the fact")
    told_by = TOLD_BY[ActionStatus.PROPOSED, ActionStatus.WAITING]
    (event,) = (event for event in events if event.event_type == told_by)
    check_item_event(item, event, told_by)


def scope_in_the_open(scope: str) -> str:
    """A switch's scope without spaces, so that two scopes never look the same.

    Everything but plain ASCII is written as in a web address, and so is ``%`` itself:
    ``unquote`` gives the scope back. A space that is no space, or an accent apart from its
    letter, shows. One too long for an open field is a digest, which no scope looks like.
    """
    plain = quote(scope, safe="!\"#$&'()*+,/:;<=>?@[\\]^`{|}")
    return plain if len(plain) <= MAX_OPEN_STRING else digest(scope)


def denied_by_person(action_id: str) -> PolicyDenied:
    refusal = PolicyDenied(PublicCode.DENIED.value, reason_code=PublicCode.DENIED.value)
    refusal.action_id = action_id
    refusal.public_code = PublicCode.DENIED
    return refusal


def review_scope(
    record: ActionRecord, tag: Callable[[str, str], str] | None,
) -> str | None:
    """Use the proposal's subject. A refusal has no start event."""
    intent = record.intent
    subject = record.party_tag
    if not subject and intent.party and tag:
        subject = party_tag(tag, intent.tenant, intent.party)
    if subject or record.resource_tag:
        return digest([intent.tenant, subject, record.resource_tag])
    if tag is None:
        return None
    return tag("subject", canonical_json([
        "review", intent.tenant, intent.principal_id, intent.arguments,
    ]))


def refused_request(
    intent: ActionIntent, tag: str, denials: Sequence[tuple[ActionRecord, Vote]],
    former: Mapping[str, tuple[str | None, str]] | None = None,
) -> ActionRecord | None:
    """Compare requests as written. A token must never confirm a typed guess."""
    for record, _ in denials:
        old = record.intent
        if record.status is not ActionStatus.DENIED or old.run_id != intent.run_id:
            continue
        key, asked = (former or {}).get(old.capability, (intent.idempotency_key, tag))
        if key and key == old.idempotency_key:
            return record
        if asked and record.request_tag == asked:
            return record
    return None


def earlier_noes(
    intent: ActionIntent, now: datetime, denials: Sequence[tuple[ActionRecord, Vote]],
) -> tuple[str, ...]:
    """Only the packet shows the reason. Name changed fields without copying old text."""
    lines = []
    for record, vote in denials:
        if vote.decided_at <= now - timedelta(days=30):
            continue
        if record.redacted:
            lines.append(f"{vote.decided_at.isoformat()}, details disposed of")
            continue
        old = record.intent
        changed = sorted(
            name for name in old.arguments.keys() | intent.arguments.keys()
            if old.arguments.get(name) != intent.arguments.get(name)
        )
        difference = "changed " + ", ".join(changed) if changed else "same arguments"
        if old.amount is not None and old.amount != intent.amount:
            difference += f" (was {old.amount:,f} {old.currency})"
        reason = review_reason(vote.rationale, hidden="[hidden character]") or "no reason given"
        lines.append(f"{vote.decided_at.isoformat()}, {difference}. Reason given: {reason}")
    if not lines:
        return ()
    count = "1 earlier no" if len(lines) == 1 else f"{len(lines)} earlier noes"
    return (f"{count} in the last 30 days", *lines)


def check_payment(intent: ActionIntent, open_actions: Iterable[ActionRecord]) -> None:
    """Compare open payments the same way before a vote and in the start transaction."""
    for record in open_actions:
        other = record.intent
        if record.landed_unverified or other.currency != intent.currency or other.amount is None:
            continue
        if record.touches is not None and Touches.MONEY not in record.touches:
            continue
        if intent.resource is not None and other.resource is not None:
            same = resource_key(intent.resource) == resource_key(other.resource)
        else:
            same = intent.amount == other.amount and intent.party == other.party
        if same:
            raise PolicyDenied(
                "payment: outcome still open: reconcile the earlier payment before retrying",
                reason_code="outcome_open",
            )


def check_new(record: ActionRecord) -> None:
    """A stored action starts at the beginning, or the state machine means nothing."""
    if record.status is not ActionStatus.PROPOSED or record.receipt is not None:
        raise ContractViolation("a new action must be proposed and have no receipt")
    if not record.delegation.body.nonce:
        raise ContractViolation("a delegation without a nonce can be replayed")


def check_approval(record: ActionRecord, item: ApprovalItem | None, *, spent: bool) -> None:
    """Whether ``item`` may be spent on ``record``. ``None`` means no approval offered.

    Whether enough valid votes stand behind the item is the guard's question. This
    asks only what a race or a mix-up could get wrong.
    """
    if item is None:
        if record.approval_id is not None or record.status is ActionStatus.WAITING:
            raise ContractViolation("this action waits for an approval and none was given")
        return
    if spent:
        raise ReplayDetected(f"approval {item.approval_id} was already spent")
    if item.after_the_fact:
        raise ContractViolation("a review after the fact cannot authorise an action")
    if record.approval_id not in (None, item.approval_id):
        raise DigestMismatch("this action waits for a different approval")
    if item.action_id != record.intent.action_id or item.action_digest != record.intent.digest:
        raise DigestMismatch(f"approval {item.approval_id} is for a different action")


def check_not_stopped(*, run_status: str | None, switched_off: str | None) -> None:
    """Refuse when somebody ended the run or pulled a switch."""
    if run_status in ENDED_RUNS:
        raise PolicyDenied("run: has ended: begin a new run", reason_code="run_ended")
    if switched_off is not None:
        raise PolicyDenied(f"{switched_off} is switched off", reason_code="kill_switch")


def good_yes(votes: Sequence[Vote], now: datetime) -> tuple[str, ...]:
    """Everyone whose yes is good at ``now``, sorted."""
    yes = DecisionOutcome.APPROVED
    return tuple(sorted({v.approver_id for v in votes if v.outcome is yes and now < v.expires_at}))


def check_people(
    record: ActionRecord,
    item: ApprovalItem | None,
    votes: Sequence[Vote],
    *,
    behind: frozenset[str],
    now: datetime,
) -> None:
    """Refuse unless enough of the right people say yes at this moment, and nobody no.

    ``behind`` did a conflicting step on the same resource. The guard checked the
    signatures when it counted.
    """
    others = frozenset(map(person_key, behind))
    if person_key(record.intent.principal_id) in others:
        raise PolicyDenied(
            "the same person did a conflicting step", reason_code="separation_of_duties"
        )
    if item is None:
        return
    if any(vote.outcome is DecisionOutcome.DENIED for vote in votes):
        raise PolicyDenied("approval denied", reason_code="approval_denied")
    if now >= item.expires_at:
        raise PolicyDenied("approval expired", reason_code="approval_expired")
    approvers = good_yes(votes, now)
    if others.intersection(map(person_key, approvers)):
        raise PolicyDenied(
            "an approver has since done a conflicting step", reason_code="separation_of_duties"
        )
    if len(set(map(person_key, approvers))) < item.requirement.quorum:
        raise ApprovalRequired(
            PublicCode.NEEDS_APPROVAL.value,
            run_id=record.intent.run_id,
            action_id=record.intent.action_id,
            approval_id=item.approval_id,
        )


def check_fresh(
    record: ActionRecord,
    *,
    envelope: bool,
    build: str,
    waiver: datetime | None,
    grant: datetime | None,
    facts: datetime | None,
    now: datetime,
) -> None:
    """Refuse when something the decision rests on has run out since.

    With ``envelope`` the delegation must still be live. An approval carries it forward.
    """
    if not build or record.intent.build != build:
        raise PolicyDenied(
            "action: a different build proposed it: ask again under this build",
            reason_code="stale_code",
        )
    if waiver is not None and now >= waiver:
        raise PolicyDenied(
            "action: the waiver ended: ask again so a person can decide",
            reason_code="waiver_ended",
        )
    if envelope and now >= record.delegation.body.expires_at:
        raise DelegationExpired("the envelope ran out before the action could start")
    if facts is not None and now >= facts:
        raise FactUnavailable("a fact ran out before the action could start")
    if grant is not None and now >= grant:
        raise CredentialUnavailable("the credential ran out before the action could start")


@dataclass(frozen=True, slots=True)
class Release:
    """The release of an app that decides now."""

    rules: str
    old_until: datetime | None
    """Until when workers of an older release may act. ``None``: from this start on, never."""
    names: frozenset[str]
    gone: frozenset[str]
    """Names that this release replaced or retired."""
    known: frozenset[tuple[str, str]]
    """The rules and version of every release that has decided, or stood in for one."""

    def allows(self, rules: str, now: datetime) -> bool:
        return rules == self.rules or (self.old_until is not None and now < self.old_until)


def next_release(now: Release | None, start: Mapping[str, Any]) -> Release:
    """Which release decides after this start.

    A worker of an earlier release that starts again does not take over: a crash or a
    nightly job would bring the old limits back. Going back is a new version of the app.
    """
    rules = start.get("release") or start.get("registry_digest", "")
    this = rules, start.get("agent_version", "")
    known = (now.known if now else frozenset()) | {this}
    if now is not None and (rules == now.rules or this in now.known):
        return replace(now, known=known)
    until = start.get("old_workers_until")
    return Release(
        rules, datetime.fromisoformat(until) if until else None,
        frozenset(start.get("capability_ids", ())),
        frozenset([*start.get("formerly", ()), *start.get("retired", ())]), known,
    )


def check_tag_key(tag: str | None, earlier: Sequence[Mapping[str, Any]]) -> None:
    if any(payload.get("tag_key_check", tag) != tag for payload in earlier):
        raise ContractViolation(
            "this store was filled with another tag key, so it would not recognise a repeat; "
            "use the signer's old tag_key"
        )


def check_start(
    event: EventDraft, earlier: Sequence[Mapping[str, Any]],
    used: Callable[[str], bool] = lambda name: True,
) -> None:
    """Refuse a start that would make what is stored here mean something else.

    Every decision names its pack by label. If one label could mean two sets of rules,
    nobody could say later which of them was in force. And every idempotency key is a tag:
    with another tag key no repeat would be recognised.
    """
    today = event.payload
    if today.get("store_durable") and "capability_ids" in today:
        seen = {
            name for start in earlier if start.get("app") == today["app"]
            for name in start.get("capability_ids", ())
        }
        missing = seen.difference(today["capability_ids"], today["formerly"], today["retired"])
        was = {
            old: new for start in earlier if start.get("app") == today["app"]
            for old, new in zip(
                start.get("formerly", ()), start.get("successors", ()), strict=False
            )
        }
        if any(
            all(start.get(name) == today[name]
                for name in ("app", "registry_digest", "formerly", "retired"))
            for start in earlier
        ):
            # Going back. Only what was done under a successor's name would be lost.
            heirs = {new for old, new in was.items() if old in today["capability_ids"]}
            missing = {name for name in missing if name in heirs and used(name)}
        if missing:
            raise ContractViolation(
                f"missing capabilities {sorted(missing)}: name each successor with "
                "formerly=('old.id',) or list the id in AppSpec.retired"
            )
        heir = dict(zip(today["formerly"], today.get("successors", ()), strict=False))
        lost = sorted(
            old for old in today["retired"] if old in was and old not in heir
            and heir.get(was[old], was[old]) in today["capability_ids"]
        )
        if lost:
            raise ContractViolation(
                f"{lost} have a successor that is still here: keep formerly= on it, or its "
                "limits start again at zero"
            )
        for start in earlier:
            if start.get("app") != today["app"]:
                continue
            families: dict[str, set[str]] = {}
            for old, new in zip(
                start.get("formerly", ()), start.get("successors", ()), strict=False
            ):
                families.setdefault(new, {new}).add(old)
            for family in families.values():
                # Names that were one capability may not be two today: the history would move.
                owners = {heir.get(name, name) for name in family}
                if len(owners.intersection(today["capability_ids"])) > 1:
                    raise ContractViolation(
                        f"{sorted(family)} were one capability: keep formerly= on its "
                        "successor and give the new capability another id"
                    )
    tag = event.payload.get("tag_key_check")
    check_tag_key(tag, earlier)
    known = {
        label: found
        for payload in earlier
        for label, _, found in (entry.rpartition("=") for entry in payload.get("policy_packs", ()))
    }
    for entry in event.payload.get("policy_packs", ()):
        label, _, given = entry.rpartition("=")
        if known.get(label, given) != given:
            raise ContractViolation(
                f"policy pack {label} was changed; a changed pack needs a new version"
            )


def check_votable(item: ApprovalItem, record: ActionRecord) -> None:
    """Refuse to open or decide an item whose action is over.

    A review after the fact is about something that already happened, so it stays open. It
    is opened just before the start, so when the start fails there is nothing to review.
    """
    over = record.status in NEVER_RAN if item.after_the_fact else record.status not in VOTABLE
    if over:
        raise ContractViolation(f"approval {item.approval_id} closed with its action")


def is_answered(review: ApprovalItem, votes: Sequence[Vote]) -> bool:
    """Whether a review after the fact is over: one no, or a yes from as many people as it
    needs. Answers to a review do not lapse."""
    if any(vote.outcome is DecisionOutcome.DENIED for vote in votes):
        return True
    return len({person_key(vote.approver_id) for vote in votes}) >= review.requirement.quorum


def votes_by(votes: Sequence[Vote], person: str) -> int:
    """Only this signer's votes belong to their packet opening."""
    return sum(vote.approver_id == person for vote in votes)


def check_vote_again(
    item: ApprovalItem, earlier: Sequence[Vote], vote: Vote, *, cast_before: int | None
) -> None:
    """Refuse a second vote of one person, unless it renews a yes that lapsed or takes a yes back.
    And any vote on a review that is answered: the record would say something else later.
    And one whose person has voted since the caller looked: it opened the packet once."""
    who = person_key(vote.approver_id)
    if cast_before is not None and votes_by(earlier, vote.approver_id) != cast_before:
        raise ReplayDetected("this person has voted on this item in the meantime")
    if item.after_the_fact and is_answered(item, earlier):
        raise ContractViolation(f"review {item.approval_id} is already answered")
    if any(
        person_key(prior.approver_id) == who
        and prior.bars(vote.outcome, item, vote.decided_at)
        for prior in earlier
    ):
        raise ContractViolation("this person has already voted on this item")


def check_limit_matches(check: LimitCheck, intent: ActionIntent) -> None:
    """Refuse a check that does not describe this action.

    0.1 bounded one number while the handler used another. Here the number checked
    and the number later added up must be the same one.
    """
    if check.action_id is not None and check.action_id != intent.action_id:
        raise ContractViolation("limit: wrong proposal: use this action's id")
    unit = check.limit.of
    if unit and type(intent.arguments.get(unit)) is not int:
        raise ContractViolation(f"limit: missing {unit}: supply the integer to add up")
    scope = check.limit.scope
    wanted = (
        intent.tenant,
        intent.capability if check.capability is not None else None,
        {
            LimitScope.SUBJECT: intent.party,
            LimitScope.RESOURCE: limit_key(scope, intent.resource) if intent.resource else None,
            LimitScope.PRINCIPAL: limit_key(scope, intent.principal_id),
            LimitScope.TENANT: limit_key(scope, intent.tenant),
        }[scope],
        Decimal(intent.arguments[unit]) if unit else intent.amount,
        None if unit else intent.currency,
    )
    given = (check.tenant, check.capability, check.comparison_key, check.amount, check.currency)
    if wanted != given:
        raise ContractViolation(f"a {check.limit.scope} limit does not match the action")
    if check.limit.max_amount is not None and check.amount is None:
        raise ContractViolation("an amount limit applies but the action has no amount")
    if check.amount is not None and check.amount < 0:
        raise ContractViolation("a negative amount would create headroom")


def total(amounts: Iterable[Decimal]) -> Decimal:
    """Add amounts, rounding up if ever, and ignoring negatives.

    A negative amount recorded before a limit existed must not create headroom now.
    """
    with localcontext() as context:
        context.prec = 60
        context.rounding = ROUND_CEILING
        return sum((amount for amount in amounts if amount > 0), Decimal(0))


def _window(window: timedelta) -> str:
    if window.seconds or window.microseconds:
        return str(window)
    return "1 day" if window.days == 1 else f"{window.days} days"


def check_headroom(check: LimitCheck, spent: Decimal, count: int) -> None:
    """Refuse if this action would pass the limit."""
    limit = check.limit
    if limit.max_count is not None and count + 1 > limit.max_count:
        raise LimitReached(
            f"{limit.scope} count limit reached: max_count={limit.max_count} "
            f"over {_window(limit.window)}"
        )
    if (limit.max_total is not None and check.amount is not None
            and total((spent, check.amount)) > limit.max_total):
        raise LimitReached(
            f"{limit.scope} {limit.of} limit reached: max_total={limit.max_total} "
            f"over {_window(limit.window)}: reduce the quantity or wait"
        )
    if (
        limit.max_amount is not None
        and check.amount is not None
        and total((spent, check.amount)) > limit.max_amount
    ):
        currency = f" {check.currency}" if check.currency else ""
        raise LimitReached(
            f"{limit.scope} amount limit reached: max_amount={limit.max_amount:,}{currency} "
            f"over {_window(limit.window)}"
        )


def check_kept_long_enough(
    retention_class: str, days: Mapping[str, Any], *, before: datetime, now: datetime
) -> None:
    """Refuse to dispose of a class before its shortest time is over, or without one."""
    if days.get(retention_class) is None:
        raise ContractViolation(
            f"nobody has said how long {retention_class!r} is kept, so nothing of it is disposed of"
        )
    if before > now - timedelta(days=days[retention_class]):
        raise ContractViolation(
            f"{retention_class!r} is kept for {days[retention_class]} days; use an earlier cutoff"
        )


def check_page(after: int | None, limit: int | None) -> None:
    """Refuse a page that would be read as something else, such as a limit of nothing."""
    for name, value, least in (("after", after, 0), ("limit", limit, 1)):
        if value is not None and (type(value) is not int or value < least):
            raise ContractViolation(f"{name} must be a whole number, at least {least}")


def check_switch(scope: str) -> None:
    """Refuse a scope nothing would ever ask about. A typo in a kill switch is an
    operator who believes something is off when it is not."""
    if not _SWITCH.fullmatch(scope):
        raise ContractViolation(
            "a switch is 'all', or 'tenant:', 'domain:', 'capability:' or 'model:' and an id"
        )

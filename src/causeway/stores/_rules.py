"""The checks a store makes, as pure functions with no database in them."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, Decimal, localcontext
from typing import Any, Final

from ..contracts.action import ActionIntent
from ..contracts.human import ApprovalItem, DecisionOutcome, Vote
from ..contracts.limits import LimitCheck, LimitScope
from ..contracts.store import ENDED_RUNS, TRANSITIONS, ActionRecord, ActionStatus, EventDraft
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

MUTABLE: Final = frozenset(
    {
        "signals",
        "policy_version",
        "decision_id",
        "obligations",
        "approval_id",
        "receipt",
        "reason_code",
        "retention_class",
        "released",
        "clear_labels",
    }
)
"""What may change after creation. The intent, the delegation and the agent's note
may not: they are what policy judged and what the approver read."""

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
    return replace(record, status=to, updated_at=at, **changes)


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
        raise PolicyDenied("this run has ended", reason_code="run_ended")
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
    if record.intent.principal_id in behind:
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
    if behind.intersection(approvers):
        raise PolicyDenied(
            "an approver has since done a conflicting step", reason_code="separation_of_duties"
        )
    if len(approvers) < item.requirement.quorum:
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
    grant: datetime | None,
    facts: datetime | None,
    now: datetime,
) -> None:
    """Refuse when something the decision rests on has run out since.

    With ``envelope`` the delegation must still be live. An approval carries it forward.
    """
    if envelope and now >= record.delegation.body.expires_at:
        raise DelegationExpired("the envelope ran out before the action could start")
    if facts is not None and now >= facts:
        raise FactUnavailable("a fact ran out before the action could start")
    if grant is not None and now >= grant:
        raise CredentialUnavailable("the credential ran out before the action could start")


def check_start(event: EventDraft, earlier: Sequence[Mapping[str, Any]]) -> None:
    """Refuse a start that would make what is stored here mean something else.

    Every decision names its pack by label. If one label could mean two sets of rules,
    nobody could say later which of them was in force. And every idempotency key is a tag:
    with another tag key no repeat would be recognised.
    """
    tag = event.payload.get("tag_key_check")
    if any(payload.get("tag_key_check", tag) != tag for payload in earlier):
        raise ContractViolation(
            "this store was filled with another tag key, so it would not recognise a repeat; "
            "use the signer's old tag_key"
        )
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
    return len({vote.approver_id for vote in votes}) >= review.requirement.quorum


def check_vote_again(
    item: ApprovalItem, earlier: Sequence[Vote], vote: Vote, *, cast_before: int | None
) -> None:
    """Refuse a second vote of one person, unless it renews a yes that lapsed or takes a yes back.
    And any vote on a review that is answered: the record would say something else later.
    And one whose person has voted since the caller looked: it opened the packet once."""
    mine = sum(prior.approver_id == vote.approver_id for prior in earlier)
    if cast_before is not None and mine != cast_before:
        raise ReplayDetected("this person has voted on this item in the meantime")
    if item.after_the_fact and is_answered(item, earlier):
        raise ContractViolation(f"review {item.approval_id} is already answered")
    if any(
        prior.approver_id == vote.approver_id
        and prior.bars(vote.outcome, item, vote.decided_at)
        for prior in earlier
    ):
        raise ContractViolation("this person has already voted on this item")


def check_limit_matches(check: LimitCheck, intent: ActionIntent) -> None:
    """Refuse a check that does not describe this action.

    0.1 bounded one number while the handler used another. Here the number checked
    and the number later added up must be the same one.
    """
    wanted = (
        intent.tenant,
        intent.capability,
        getattr(intent, SCOPE_FIELD[check.limit.scope]),
        intent.amount,
        intent.currency,
    )
    given = (check.tenant, check.capability, check.key, check.amount, check.currency)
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


def check_headroom(check: LimitCheck, spent: Decimal, count: int) -> None:
    """Refuse if this action would pass the limit."""
    limit = check.limit
    if limit.max_count is not None and count + 1 > limit.max_count:
        raise LimitReached(f"the {limit.scope} count limit is reached")
    if (
        limit.max_amount is not None
        and check.amount is not None
        and total((spent, check.amount)) > limit.max_amount
    ):
        raise LimitReached(f"the {limit.scope} amount limit is reached")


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


def check_switch(scope: str) -> None:
    """Refuse a scope nothing would ever ask about. A typo in a kill switch is an
    operator who believes something is off when it is not."""
    if not _SWITCH.fullmatch(scope):
        raise ContractViolation(
            "a switch is 'all', or 'tenant:', 'domain:', 'capability:' or 'model:' and an id"
        )

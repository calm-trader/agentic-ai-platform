"""The checks a store makes, as pure functions with no database in them."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from decimal import ROUND_CEILING, Decimal, localcontext
from typing import Any, Final

from ..contracts.action import ActionIntent
from ..contracts.human import ApprovalItem
from ..contracts.limits import LimitCheck, LimitScope
from ..contracts.store import TRANSITIONS, ActionRecord, ActionStatus, EventDraft
from ..errors import ContractViolation, DigestMismatch, LimitReached, ReplayDetected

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
    }
)
"""What may change after creation. The intent, the delegation and the agent's note
may not: they are what policy judged and what the approver read."""

VOTABLE: Final = frozenset({ActionStatus.PROPOSED, ActionStatus.WAITING})
"""While an action is here, a decision about it can still change something."""

SCOPE_FIELD: Final[Mapping[LimitScope, str]] = {
    LimitScope.PRINCIPAL: "principal_id",
    LimitScope.SUBJECT: "subject",
    LimitScope.RESOURCE: "resource",
    LimitScope.TENANT: "tenant",
}

_SWITCH = re.compile(r"all|(tenant|domain|capability|model):\S+")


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
    if (
        item.action_id != record.intent.action_id
        or item.action_digest != record.intent.digest
    ):
        raise DigestMismatch(f"approval {item.approval_id} is for a different action")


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

    A review after the fact is about something that already happened, so it stays open.
    """
    if not item.after_the_fact and record.status not in VOTABLE:
        raise ContractViolation(f"approval {item.approval_id} closed with its action")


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


def check_switch(scope: str) -> None:
    """Refuse a scope nothing would ever ask about. A typo in a kill switch is an
    operator who believes something is off when it is not."""
    if not _SWITCH.fullmatch(scope):
        raise ContractViolation(
            "a switch is 'all', or 'tenant:', 'domain:', 'capability:' or 'model:' and an id"
        )

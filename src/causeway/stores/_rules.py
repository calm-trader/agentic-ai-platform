"""The checks a store makes, as pure functions with no database in them."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, Decimal, localcontext
from typing import Any, Final
from urllib.parse import quote, unquote

from ..canonical import canonical_json, digest
from ..contracts.action import ActionIntent, resource_key
from ..contracts.human import Vote
from ..contracts.identity import Identity
from ..contracts.limits import LimitCheck, LimitScope, limit_key
from ..contracts.store import (
    ActionRecord,
    EventDraft,
)
from ..errors import (
    ContractViolation,
    CredentialUnavailable,
    DelegationExpired,
    FactUnavailable,
    LimitReached,
    PolicyDenied,
    PublicCode,
)
from ..evidence.events import MAX_OPEN_STRING, party_tag
from ..life import action as life
from ..life import release as releases
from ..life import run as runs
from ..life.approval import cast_at
from ..life.approval import check_vote_again as check_vote_again
from ..protect.detect import review_reason

SCOPE_FIELD: Final[Mapping[LimitScope, str]] = {
    LimitScope.PRINCIPAL: "principal_id",
    LimitScope.SUBJECT: "subject",
    LimitScope.RESOURCE: "resource",
    LimitScope.TENANT: "tenant",
}

_SWITCH = re.compile(r"all|(domain|capability|model):\S+|tenant:.*\S.*", re.DOTALL)
"""A tenant's id comes from outside and may hold a space."""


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


def case_key(key: str | None) -> bool:
    return bool(key and key.startswith("case:"))


def same_part(intent: ActionIntent, old: ActionRecord) -> bool:
    return case_key(intent.idempotency_key) and intent.idempotency_key == old.intent.idempotency_key


def can_retry(old: ActionRecord, request: tuple[str, str] | None) -> bool:
    """Only a certain non-effect frees the same request. A person's no stands."""
    free = life.account(old) == "release"
    if case_key(old.intent.idempotency_key):
        return free  # The vote history owns refusals, even after a retry.
    if not free or (life.repeat(old) == "refuse" and old.approval_id):
        return False
    if request is None:  # Before token resolution the guard knows only the key.
        return True
    name, tag = request
    saved = old.former_tags.get(name, (None, old.request_tag))[1]
    return isinstance(tag, str) and bool(tag.strip()) and tag == saved


def refused_request(
    intent: ActionIntent, tag: str, denials: Sequence[tuple[ActionRecord, Vote]],
    former: Mapping[str, tuple[str | None, str]] | None = None,
) -> ActionRecord | None:
    """Compare requests as written. A token must never confirm a typed guess."""
    for record, _ in denials:
        old = record.intent
        key, asked = (former or {}).get(old.capability, (intent.idempotency_key, tag))
        if case_key(key):
            if same_part(intent, record) and tag and tag == record.case_content:
                return record
            continue
        if old.run_id != intent.run_id:
            continue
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
        if cast_at(vote) <= now - timedelta(days=30) and not same_part(intent, record):
            continue
        days = (now - cast_at(vote)).days
        age = f"{cast_at(vote).isoformat()} ({days} {'day' if days == 1 else 'days'} ago)"
        if life.erased(record):
            lines.append(f"{age}, details disposed of")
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
        lines.append(f"{age}, {difference}. Reason given: {reason}")
    if not lines:
        return ()
    count = "1 earlier no" if len(lines) == 1 else f"{len(lines)} earlier noes"
    return (count, *lines)


def check_payment(intent: ActionIntent, open_actions: Iterable[ActionRecord]) -> None:
    """Compare open payments the same way before a vote and in the start transaction."""
    for record in life.competing(open_actions, intent):
        other = record.intent
        if intent.resource is not None and other.resource is not None:
            same = resource_key(intent.resource) == resource_key(other.resource)
        else:
            same = intent.amount == other.amount and intent.party == other.party
        if same:
            raise PolicyDenied(
                life.PAYMENT_OPEN,
                reason_code="outcome_open",
            )


def check_no_refund(was: Mapping[str, Any], now: Mapping[str, Any]) -> None:
    """What a run has used only grows, and its ceilings only fall."""
    ceilings, before = now.get("ceilings", {}), was.get("ceilings", {})
    if any(
        now.get(name, 0) < was.get(name, 0)
        for name in ("steps", "tool_calls", "subagents", "retrieved_chunks", "active_us")
    ) or any(ceilings.get(name, limit + 1) > limit for name, limit in before.items()
             if name != "extra_microseconds"):
        raise ContractViolation("run: refund: keep what was charged and its ceilings")


def check_not_stopped(*, state: Mapping[str, Any], switched_off: str | None) -> None:
    """Refuse when somebody ended the run or pulled a switch."""
    if runs.next_work(state) == "closed":
        raise PolicyDenied("run: has ended: begin a new run", reason_code="run_ended")
    if switched_off is not None:
        raise PolicyDenied(f"{switched_off} is switched off", reason_code="kill_switch")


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
            life.BUILD_MOVED,
            reason_code="stale_code",
        )
    if waiver is not None and now >= waiver:
        raise PolicyDenied(
            life.WAIVER_ENDED,
            reason_code="waiver_ended",
        )
    if envelope and now >= record.delegation.body.expires_at:
        raise DelegationExpired("the envelope ran out before the action could start")
    if facts is not None and now >= facts:
        raise FactUnavailable("a fact ran out before the action could start")
    if grant is not None and now >= grant:
        raise CredentialUnavailable("the credential ran out before the action could start")


def check_tag_key(tag: str | None, earlier: Sequence[Mapping[str, Any]]) -> None:
    if any(payload.get("tag_key_check", tag) != tag for payload in earlier):
        raise ContractViolation(
            "store: changed key or key format would not recognise a repeat: "
            "use the original version and tag_key"
        )


def check_start(
    event: EventDraft, earlier: Sequence[Mapping[str, Any]],
    usage: Callable[[], dict[str, str]] | None = None,
) -> None:
    """Refuse a start that would make what is stored here mean something else.

    Every decision names its pack by label. If one label could mean two sets of rules,
    nobody could say later which of them was in force. And every idempotency key is a tag:
    with another tag key no repeat would be recognised.
    """
    today = event.payload
    history = releases.review(earlier, today)
    if history is not None:
        names = set(today["capability_ids"])
        seen = {name for start in history for name in start.get("capability_ids", ())}
        linked = releases.families([*history, today])
        missing = seen.difference(names, today["formerly"], today["retired"])
        used = usage() if missing and usage else {}
        if usage:
            successors = {
                new for start in history
                for old, new in zip(start.get("formerly", ()), start.get("successors", ()),
                                    strict=False) if old in names
            }
            if not today.get("store_durable"):
                successors.update(missing)
            missing = {name for name in missing if name not in successors or name in used}
        for name in sorted(names.intersection(linked)):
            family = linked[name]
            active = names.intersection(family)
            if len(active) > 1:
                raise ContractViolation(
                    f"{sorted(family)} were one capability: keep formerly= on its "
                    "successor and give the new capability another id"
                )
            omitted = sorted(used.get(k, unquote(k)) for k in family & missing)
            if omitted:
                raise ContractViolation(
                    f"missing capabilities {omitted}: keep formerly={tuple(omitted)!r} "
                    f"on {unquote(name)!r} alongside its other names"
                )
            lost = sorted(family.intersection(today["retired"]))
            if lost:
                raise ContractViolation(
                    f"{lost} have a successor that is still here: keep formerly= on it, or its "
                    "limits start again at zero"
                )
        if missing:
            raise ContractViolation(
                f"missing capabilities {sorted(missing)}: name each successor with "
                "formerly=('old.id',) or list the id in AppSpec.retired"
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
    currency = None if check.currency is None else Identity.currency(check.currency)
    given = (check.tenant, check.capability, check.comparison_key, check.amount, currency)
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


def check_page(after: int | None, limit: int | None) -> tuple[int | None, int | None]:
    """No sequence or row count can exceed SQLite's largest integer."""
    def bound(name: str, value: int | None, least: int) -> int | None:
        if value is None:
            return None
        if type(value) is not int or value < least:
            raise ContractViolation(f"{name} must be a whole number, at least {least}")
        return min(value, 2**63 - 1)

    return bound("after", after, 0), bound("limit", limit, 1)


def check_switch(scope: str) -> None:
    """Refuse a scope nothing would ever ask about. A typo in a kill switch is an
    operator who believes something is off when it is not."""
    if not _SWITCH.fullmatch(scope):
        raise ContractViolation(
            "a switch is 'all', or 'tenant:', 'domain:', 'capability:' or 'model:' and an id"
        )

"""The facts about one dispatch. Admission, rights and clocks belong to the locked store."""
from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final, Literal, Never

from ..contracts.action import ActionIntent, ExecutionReceipt, ResultClass, When
from ..contracts.evidence import EventDomain
from ..contracts.identity import subject_key
from ..errors import (
    Advice,
    CausewayError,
    ContractViolation,
    EarlierDelivery,
    OutcomeUnknown,
    PolicyDenied,
    PublicCode,
)
from . import Row, checked

if TYPE_CHECKING:
    from ..contracts.evidence import EvidenceEvent
    from ..contracts.human import ApprovalItem
    from ..contracts.identity import Principal
    from ..contracts.risk import RiskTier
    from ..contracts.store import ActionRecord, ActionSummary, EventDraft


@dataclass(frozen=True, slots=True)
class Verdict:
    verified: bool | None = None
    unchecked: bool = False


STUCK_AFTER: Final = timedelta(minutes=15)


class ActionStatus(StrEnum):
    """The life of one action."""

    PROPOSED = "proposed"
    WAITING = "waiting"
    """A person has to decide."""
    STARTED = "started"
    """The handler may be running. Found in this state after a crash means unknown."""
    SUCCEEDED = "succeeded"
    UNVERIFIED = "unverified"
    UNKNOWN = "unknown"
    DENIED = "denied"
    NOT_EXECUTED = "not_executed"
    STALE = "stale"
    """A waiting request expired, the run ended or a check no longer holds."""


class Next(StrEnum):
    WAIT = "wait"
    SAME = "ask again with the same key"
    NEW = "ask with a new key"
    PERSON = "ask a person"
    STOP = "give up"


S = ActionStatus
TABLE = (
    Row("empty", "propose", "proposed", "live",
        "The request takes its key.", dict(phase="proposed"), Next.PERSON),
    Row("proposed", "ask", "waiting", "live",
        "A person must answer the question.", dict(phase="waiting"), Next.WAIT),
    Row("proposed waiting", "deny", "denied", "live",
        "A final refusal closes the request.", dict(phase="denied"), Next.STOP),
    Row("waiting", "expire", "stale", "live",
        "The question no longer applies.", dict(phase="stale"), Next.SAME),
    Row("proposed waiting", "start", "started", "live",
        "Admission spends the approval once.", dict(phase="started"), Next.PERSON),
    Row("started", "interrupt", "unknown", "live",
        "The worker stopped without an answer.",
        dict(phase="observed", claimed=False), Next.PERSON),
    Row("started unknown", "absent", "not_executed", "absent",
        "There is proof that nothing happened.",
        dict(phase="observed", delivery=False, absent=True, claimed=False), Next.PERSON),
    Row("started unknown unverified", "pass", "succeeded", "pending_yes",
        "The check confirmed the effect.",
        dict(phase="observed", delivery=True, yes_seen=True, check="passed", claimed=False),
        Next.STOP),
    Row("started unknown unverified", "read", "succeeded", "pending_yes",
        "The read needs no further check.",
        dict(phase="observed", delivery=True, yes_seen=True, check="read", claimed=False),
        Next.STOP),
    Row("unknown unverified", "delivered_fail", "unverified", "positive",
        "Delivery is confirmed and the check failed.",
        dict(delivery=True, yes_seen=True, reported=True, check="failed", claimed=False),
        Next.PERSON),
    Row("unknown unverified", "delivered_pending", "unverified", "pending_yes",
        "Delivery is confirmed and the check has no answer.",
        dict(delivery=True, yes_seen=True, reported=True, claimed=False), Next.PERSON),
    Row("started unknown unverified", "fail", "unverified", "clear",
        "A failed check cannot be passed later.",
        dict(phase="observed", reported=True, check="failed", claimed=False), Next.PERSON),
    Row("started unknown unverified", "unanswered", "unverified", "pending",
        "There is a report but no verdict.",
        dict(phase="observed", reported=True, claimed=False), Next.PERSON),
    Row("started unknown unverified", "report", "=", "clear",
        "Keep the first report while the worker checks it.", {}, Next.PERSON),
    Row("unknown", "yes", "unverified", "compatible",
        "Delivery alone does not pass a check.", dict(delivery=True, yes_seen=True),
        Next.PERSON),
    Row("unverified succeeded", "yes", "=", "compatible",
        "Keep the delivery confirmation.", dict(delivery=True, yes_seen=True), Next.PERSON),
    Row("unknown unverified not_executed", "no", "=", "compatible",
        "Keep the negative answer until the lookup closes.", dict(delivery=False), Next.PERSON),
    Row("unknown unverified succeeded not_executed started", "conflict", "unverified",
        "live",
        "Incompatible answers need a fresh human decision.",
        dict(phase="observed", delivery=None, absent=False, disputed=True, settled=False,
             yes_seen=lambda s: s.yes_seen or s.delivery is False,
             check=lambda s: "failed" if s.check == "failed" else "pending"), Next.PERSON),
    Row("unknown unverified not_executed", "late_fail", "unverified", "clear",
        "A failed verdict survives the worker without taking the current claim.",
        dict(check="failed", reported=True, absent=False), Next.PERSON),
    Row("unknown unverified succeeded not_executed", "opposed", "unverified", "live",
        "The two checks disagree. Keep the failure and ask a person.",
        dict(check="failed", disputed=True, delivery=None, absent=False, settled=False,
             reported=True, yes_seen=True), Next.PERSON),
    Row("unknown unverified", "claim", "=", "free",
        "One worker takes the lookup.", dict(claimed=True), Next.PERSON),
    Row("unknown unverified", "takeover", "=", "claimed",
        "A new worker or a person replaces the lost lookup.", dict(claimed=False, abandoned=True),
        Next.PERSON),
    Row("unknown unverified", "release", "=", "claimed",
        "The worker releases its lookup.", dict(claimed=False), Next.PERSON),
    Row("unknown unverified", "abandon", "=", "claimed",
        "A stopped lookup may still answer.", dict(claimed=False, abandoned=True), Next.PERSON),
    Row("unknown unverified", "vote", "=", "unsettled",
        "A first no keeps the key.", {}, Next.PERSON),
    Row("unknown unverified", "settle_yes", "unverified", "unsettled",
        "A person confirms delivery without passing the check.",
        dict(settled=True, disputed=False, delivery=True, absent=False, yes_seen=True),
        Next.PERSON),
    Row("unknown unverified", "settle_no", "not_executed", "unsettled",
        "Enough people confirmed that nothing happened.",
        dict(settled=True, disputed=False, delivery=False, absent=True), Next.PERSON),
    Row("denied stale succeeded unverified not_executed", "erase", "=", "closed",
        "Erase the detail and refuse all later changes.",
        dict(erased=True, abandoned=False, claimed=False), Next.STOP),
)
_INDEX = checked(TABLE, {"empty", *S}, {
    "positive", "pending_yes",
    "live", "absent", "clear", "pending", "compatible", "free", "claimed", "unsettled", "closed",
})


_VERDICT_REQUIRED = {r.event for r in TABLE if r.requires == "pending" or r.target == S.SUCCEEDED}


@dataclass(frozen=True, slots=True)
class State:
    phase: str = "empty"
    delivery: bool | None = None
    check: str = "pending"
    yes_seen: bool = False
    absent: bool = False
    reported: bool = False
    disputed: bool = False
    claimed: bool = False
    abandoned: bool = False
    settled: bool = False
    erased: bool = False

    @property
    def status(self) -> S:
        return status(self)


def status(state: State) -> S:
    if state.phase != "observed":
        return S(state.phase)
    if state.disputed:
        return S.UNVERIFIED
    if state.check in ("passed", "read"):
        return S.SUCCEEDED
    if state.absent:
        return S.NOT_EXECUTED
    if state.delivery is True or state.reported:
        return S.UNVERIFIED
    return S.UNKNOWN


def apply(state: State, event: str) -> tuple[State, str]:
    """Apply one admitted fact. The returned word is the ledger fact."""
    source = "empty" if state.phase == "empty" else status(state).value
    row = _INDEX.get((source, event)) if type(event) is str else None
    facts = {"live"}
    if not state.disputed:
        facts.add("clear")
        if state.delivery is not False:
            facts.add("positive")
            if state.check == "pending":
                facts.add("pending_yes")
        if state.check == "pending":
            facts.add("pending")
        if state.delivery is not True and not state.reported:
            facts.add("absent")
        if state.delivery is None or (row and state.delivery is row.changes.get("delivery")):
            facts.add("compatible")
        if not state.claimed:
            facts.add("free")
            if source != S.UNVERIFIED or state.settled:
                facts.add("closed")
    if state.claimed:
        facts.add("claimed")
    elif not state.settled:
        facts.add("unsettled")
    # Disposal of an already settled delivery also closes its redundant check.
    if state.settled:
        facts.add("closed")
    if not row or state.erased or row.requires not in facts:
        if state.check == "failed" and type(event) is str and event in _VERDICT_REQUIRED:
            raise ContractViolation("action: verification failed: check the record")
        raise ContractViolation(f"event: cannot apply {event} in {source}: check the record")
    changes = {k: v(state) if callable(v) else v for k, v in row.changes.items()}
    state = replace(state, **changes)
    target = source if row.target == "=" else row.target
    if status(state) != target:
        raise ContractViolation("action: incompatible facts: check delivery and verification")
    return state, event


_NAMES = dict(propose="tool.action_proposed", ask="human.approval_requested",
              start="tool.action_started", deny="policy.denied", expire="tool.action_stale",
              interrupt="tool.action_unknown", absent="tool.action_not_executed",
              fail="tool.action_unverified", unanswered="tool.action_unverified",
              pass_="tool.action_succeeded", read="tool.action_succeeded")
_NAMES["pass"] = _NAMES.pop("pass_")
RECONCILED = "tool.action_reconciled"
TELLS_STATE = frozenset({RECONCILED, *_NAMES.values()})
"""Events that say what state an action is in. A move brings exactly one of them."""

ONLY_WITH_ITS_CHANGE = (TELLS_STATE - {"policy.denied"}) | {
    "human.settlement", "tool.action_observed",
    "human.vote_cast",
    "human.emergency_review_opened",
}
"""Events ``Store.append`` refuses. They are written with the change they tell or not at
all. A denial is not among them, because much is refused that was never stored."""

VOTABLE = frozenset({S.PROPOSED, S.WAITING})
NEVER_RAN = frozenset({S.DENIED, S.STALE})
OPEN_OUTCOMES = frozenset({S.STARTED, S.UNKNOWN, S.UNVERIFIED})
COUNTS_TOWARD_LIMITS = OPEN_OUTCOMES | {S.SUCCEEDED}
HOLDS_KEY = VOTABLE | COUNTS_TOWARD_LIMITS
SETTLED = NEVER_RAN | {S.SUCCEEDED, S.NOT_EXECUTED}

MUTABLE: Final = frozenset({
    "signals", "policy_version", "decision_id", "obligations", "receipt", "pending_fields",
    "created_tags", "reason_code", "retention_class", "released", "clear_labels",
})
"""Only these fields may change after the proposal. The store owns approval_id."""


def make_receipt(
    self: ActionRecord, result: ResultClass, verified: bool | None,
) -> ExecutionReceipt:
    """Use only the terms fixed at dispatch, also for a later human settlement."""
    if self.started_at is None or self.tier is None or self.redacted:
        raise ContractViolation("receipt: missing original terms: restore the action record")
    intent = self.intent
    return ExecutionReceipt(
        action_id=intent.action_id, action_digest=intent.digest, build=intent.build,
        run_id=intent.run_id, capability=intent.capability, risk_tier=self.tier,
        result_class=result, executed_at=self.started_at, verified=verified,
        policy_version=self.policy_version, decision_id=self.decision_id,
        evidence_ref=f"action:{intent.action_id}", idempotency_key=intent.idempotency_key,
        approval_id=self.approval_id, compensation_capability=self.compensation,
    )


def outcome(record: ActionRecord) -> When:
    """A successful read needs no verifier. A successful effect always does."""
    match record.status:
        case ActionStatus.SUCCEEDED:
            receipt = record.receipt
            if receipt and (not receipt.risk_tier.has_side_effect or receipt.verified is True):
                return When.DONE
        case ActionStatus.WAITING | ActionStatus.PROPOSED:
            return When.WAITING
        case ActionStatus.DENIED | ActionStatus.NOT_EXECUTED | ActionStatus.STALE:
            return When.NOT_DONE
    return When.UNKNOWN

def check_reference(record: ActionRecord, ref: object) -> None:
    if ref is not None and type(ref) not in (int, str):
        raise ContractViolation("reference: invalid type: use the original text or integer")
    if record.given_ref is not None and ref != record.given_ref:
        raise ContractViolation("reference: already known: keep the original reply id")

def check_receipt(record: ActionRecord, receipt: ExecutionReceipt) -> None:
    """Only reply fields and the observed outcome can come from the caller."""
    if (not isinstance(receipt, ExecutionReceipt)
            or (receipt.verified is not None and type(receipt.verified) is not bool)):
        raise ContractViolation("receipt: invalid verification: supply a receipt and verdict")
    terms = replace(receipt, output={}, output_digest=None, notes=(), external_ref=None)
    if terms != record.make_receipt(receipt.result_class, receipt.verified):
        raise ContractViolation("receipt: another start: use the original action record")

def check_about(
    action_id: str, run_id: str, tenant: str, event: EventDraft | EvidenceEvent,
) -> None:
    """Refuse an event that belongs to another action, run or tenant."""
    if (event.action_id, event.run_id, event.tenant) != (action_id, run_id, tenant):
        raise ContractViolation(f"{event.event_type} is about another action, run or tenant")

def check_new(record: ActionRecord) -> None:
    """A stored action starts at the beginning, or the state machine means nothing."""
    validate(record)
    if record.facts != PROPOSAL or record.receipt is not None:
        raise ContractViolation("a new action must be proposed and have no receipt")
    if (record.started_at is not None or record.revision or record.start_sequence
            or record.checking
            or record.settlers or record.pending_fields or record.outbound is not None
            or record.permitted is not None or record.rendering is not None):
        raise ContractViolation("action: already started: propose a new record")
    if not record.delegation.body.nonce:
        raise ContractViolation("a delegation without a nonce can be replayed")


def move(
    record: ActionRecord,
    *,
    revision: int,
    at: datetime,
    changes: Mapping[str, Any],
    events: Sequence[EventDraft],
    starting: bool = False,
    approval: ApprovalItem | None = None,
) -> tuple[ActionRecord, list[EventDraft]]:
    events = tuple(events)
    changes = dict(changes)
    if changes.pop("checking", None) != record.checking:
        raise ContractViolation("action: lookup in progress: wait for its answer")
    if type(revision) is not int or revision != record.revision:
        raise ContractViolation("action: stale revision: read the record again")
    ref = changes.pop("given_ref", record.given_ref)
    check_reference(record, ref)
    record = replace(record, given_ref=ref)
    # A caller with no class to give says None, which must not erase one given before.
    if changes.get("retention_class", "") is None:
        changes = {k: v for k, v in changes.items() if k != "retention_class"}
    fixed = sorted(set(changes) - MUTABLE)
    if record.facts.disputed:
        raise ContractViolation("action: conflicting replies: ask a person to settle")
    if record.started_at is not None:
        fixed.extend(sorted(set(changes) & {
            "signals", "policy_version", "decision_id", "obligations",
        }))
    if fixed:
        raise ContractViolation(f"{fixed} cannot change after an action is created")
    telling = [e for e in events if e.event_type in TELLS_STATE]
    if len(telling) != 1:
        raise ContractViolation("action: change needs its one event")
    event = telling[0]
    kind = event.event_type
    if (kind == _NAMES["start"]) != starting:
        raise ContractViolation("only begin_action can start an action")
    if (record.status in (S.UNKNOWN, S.UNVERIFIED)) != (kind == RECONCILED):
        raise ContractViolation("action: change needs its one event")
    check_events(record, events)
    if event.event_type.startswith("tool.") and event.domain is not EventDomain.TOOL and not (
        kind == _NAMES["interrupt"] and event.domain is EventDomain.HUMAN
    ):
        raise ContractViolation("event: wrong domain: record the tool transition")
    if (approval is None) is (kind == _NAMES["ask"]):
        raise ContractViolation("an action waits with an approval item, and only then")
    if approval:
        if event.payload.get("approval_id") != approval.approval_id:
            raise ContractViolation("the event does not say the same approval_id")
        check_about(approval.action_id, approval.run_id, approval.tenant, event)
    payload = dict(event.payload)
    if {"settled_by_person", "read", "fact", "closed"}.intersection(payload):
        raise ContractViolation(
            "event: invented delivery evidence: leave read and settlement to the store"
        )
    if event.event_type == _NAMES["deny"]:
        payload["closed"] = True
    if kind == _NAMES["absent"] or (kind == RECONCILED and payload.get("landed") is False):
        changes.setdefault("receipt", None)
    receipt = changes.get("receipt", record.receipt)
    if receipt is not None:
        check_receipt(record, receipt)
        if "verified" in payload and payload["verified"] is not receipt.verified:
            raise ContractViolation("receipt: conflicting verification: use the recorded verdict")
        if kind in (RECONCILED, _NAMES["pass"], _NAMES["fail"]):
            payload["verified"] = receipt.verified
    if kind == RECONCILED and payload.get("landed") is True and record.tier and (
        receipt and receipt.result_class is ResultClass.SUCCESS and
        not record.tier.has_side_effect and not record.verifier_required
    ):
        payload["read"] = True
    facts, _ = apply(record.facts, decode(kind, payload))
    to = facts.status
    updated = replace(record, facts=facts, updated_at=at, checking=None, **changes)
    if updated.receipt:
        required = {
            ActionStatus.UNVERIFIED: ResultClass.UNVERIFIED,
            ActionStatus.SUCCEEDED: ResultClass.SUCCESS,
        }.get(to)
        if required is not updated.receipt.result_class:
            raise ContractViolation("receipt: wrong outcome: record the actual result class")
        verdict = updated.receipt.verified
        if ((to is ActionStatus.UNVERIFIED and verdict is True)
                or (to is not ActionStatus.UNVERIFIED and verdict is False)
                or (to is not ActionStatus.UNVERIFIED and verdict is None
                    and updated.tier is not None and updated.tier.has_side_effect)):
            raise ContractViolation("receipt: conflicting verification: check the original result")
    elif to is ActionStatus.SUCCEEDED and record.verifier_required:
        raise ContractViolation("receipt: missing outcome: supply the checked receipt")
    return updated, [replace(e, payload=payload) if e is event else e for e in events]

def check_events(record: ActionRecord, events: Sequence[EventDraft]) -> None:
    intent = record.intent
    for event in events:
        if event.event_type in ONLY_WITH_ITS_CHANGE - TELLS_STATE or "fact" in event.payload:
            raise ContractViolation("a vote or a review does not come with a change of state")
        check_about(intent.action_id, intent.run_id, intent.tenant, event)

def propose(record: ActionRecord, events: Sequence[EventDraft]) -> None:
    check_new(record)
    check_events(record, events)
    if [e.event_type for e in events if e.event_type in TELLS_STATE] != [_NAMES["propose"]]:
        raise ContractViolation("becoming proposed needs its one event tool.action_proposed")

def decode(kind: str, payload: Mapping[str, Any]) -> str:
    """Decode the same open facts at admission and replay."""
    if "fact" in payload:
        fact = payload["fact"]
        if type(fact) is not str or fact not in (
            ("conflict", "opposed", "late_fail", "settle_yes", "settle_no") if kind == RECONCILED
            else ("yes", "no", "report", "claim", "takeover", "release", "abandon")
        ):
            raise ContractViolation("event: invalid observation: use the action event")
        return fact
    verified = payload.get("verified")
    if verified is not None and type(verified) is not bool:
        raise ContractViolation("event: invalid verification: use a boolean or None")
    if kind == RECONCILED:
        if "landed" not in payload or (payload["landed"] is False and verified is not None):
            raise ContractViolation("the event does not say that the action is reconciled")
        if payload["landed"] is False:
            return "absent"
        if payload["landed"] is True and (verified is True or payload.get("read")):
            return "pass" if verified is True else "read"
        if payload["landed"] is not True and (
            payload["landed"] is not None or "verified" not in payload
        ):
            raise ContractViolation("event: missing delivery: supply the observed answer")
        if verified is True:
            raise ContractViolation("event: conflicting verification: use the recorded verdict")
        if payload["landed"] is True:
            return "delivered_fail" if verified is False else "delivered_pending"
        return "fail" if verified is False else "unanswered"
    if kind == _NAMES["pass"]:
        if verified is False:
            raise ContractViolation("event: conflicting verification: use the recorded verdict")
        return "pass" if verified else "read"
    if kind == _NAMES["fail"]:
        if verified is True:
            raise ContractViolation("event: conflicting verification: use the recorded verdict")
        return "fail" if verified is False or "verified" not in payload else "unanswered"
    return next(word for word, name in _NAMES.items() if name == kind)


def takeover(record: ActionRecord, now: datetime, alone: bool, person: str | None,
             ) -> tuple[ActionRecord, list[EventDraft]]:
    from ..contracts.store import EventDraft
    if not record.checking:
        return record, []
    intent = record.intent
    if now - record.checking <= STUCK_AFTER and not alone:
        message = "action: lookup in progress: wait for its answer"
        if person is None:
            raise OutcomeUnknown(message, action_id=intent.action_id)
        raise ContractViolation(message)
    facts, word = apply(record.facts, "takeover")
    event = EventDraft(EventDomain.HUMAN if person else EventDomain.TOOL, "tool.action_observed",
                       intent.run_id, intent.tenant, person or intent.principal_id,
                       action_id=intent.action_id, payload={"fact": word})
    return replace(record, facts=facts, checking=None), [event]


_VERDICTS = {"failed": False, "passed": True}


def observe(
    current: ActionRecord, record: ActionRecord, checking: datetime | None,
    event: EventDraft | None, reply: dict[str, Any], now: datetime,
) -> tuple[ActionRecord, list[EventDraft], bool]:
    from ..contracts.store import EventDraft

    intent = current.intent
    if current.redacted:
        if event or reply.get("late_event") or reply.get("verdict") is not None:
            empty = EventDraft(EventDomain.TOOL, "tool.reply_observed", intent.run_id,
                               intent.tenant, "guard", action_id=intent.action_id)
            return current, [empty], False
        return current, [], False
    fresh = current == record and current.status in OPEN_OUTCOMES
    ref = reply.pop("given_ref", record.given_ref)
    check_reference(record, ref)
    landed = reply.pop("landed", None)
    if landed is not None and type(landed) is not bool:
        raise ContractViolation("delivery: invalid answer: supply True, False or None")
    late = reply.pop("late_event", None)
    if not fresh and late:
        event, landed = late, True
    verdict = reply.pop("verdict", None)
    if verdict is not None and current != record:
        if type(verdict) is not bool:
            raise ContractViolation("verification: invalid verdict: supply True or False")
        event = EventDraft(EventDomain.TOOL, "tool.reply_observed", intent.run_id,
                           intent.tenant, intent.principal_id, action_id=intent.action_id)
    if not fresh and verdict is None and (not event or landed is None):
        return current, [], False
    if event:
        check_about(intent.action_id, intent.run_id, intent.tenant, event)
        if event.event_type != "tool.reply_observed" or event.payload:
            raise ContractViolation("delivery: invalid event: record the observed reply")
    opposed = False
    if verdict is not None and not fresh and event:
        event = replace(event, payload={"verified": verdict})
        previous = _VERDICTS.get(current.facts.check, current.pending_fields.get("verdict"))
        opposed = previous is not None and previous is not verdict
        if not opposed and (previous is verdict or current.facts.disputed):
            return current, [event], False
        if not verdict and not opposed:
            facts, word = apply(current.facts, "late_fail")
            receipt = current.receipt or current.make_receipt(ResultClass.UNVERIFIED, False)
            return replace(current, facts=facts, updated_at=now, reason_code="unverified",
                           receipt=replace(receipt, verified=False)), [
                replace(event, event_type=RECONCILED,
                        payload={"fact": word, "verified": False, "landed": current.delivery})
            ], False
        landed = True if verdict else None
    contrary = landed is not None and current.delivery is not None and landed != current.delivery
    if opposed or contrary or (fresh and reply.pop("conflict", False)):
        if event is None:
            raise ContractViolation("delivery: conflicting answers: record the reply")
        facts, word = apply(current.facts, "opposed" if opposed else "conflict")
        receipt = current.receipt or current.make_receipt(ResultClass.UNVERIFIED, None)
        receipt = replace(receipt, result_class=ResultClass.UNVERIFIED, notes=(),
                          verified=False if facts.check == "failed" else None)
        closing = replace(event, event_type=RECONCILED,
                          payload={"landed": None, "verified": receipt.verified, "fact": word},
                          protected={"reason_code": "conflicting_reply"})
        if landed is not None:
            event = replace(event, protected={**(event.protected or {}), "landed": landed})
        return replace(current, facts=facts, reason_code="conflicting_reply", settlers=frozenset(),
                       updated_at=now, receipt=receipt), [event, closing], fresh
    if not fresh:
        if verdict is True:
            current = replace(current, pending_fields={**current.pending_fields, "verdict": True})
        if current.delivery is not None or current.facts.disputed:
            return current, [event] if event else [], False
        checking = current.checking
    if landed is not None:
        word = "yes" if landed else "no"
    elif reply.pop("abandoned", False):
        word = "abandon"
    elif checking != current.checking:
        word = "claim" if checking else "release"
    else:
        word = "report"
    facts, accepted = apply(current.facts, word)
    if fresh:
        current = replace(current, given_ref=ref)
        if reply:
            if set(reply) != {"pending_fields", "released"}:
                raise ContractViolation("reply: invalid fields: supply the original report")
            current = replace(current, **reply)
    drafts = []
    if event or current.facts != facts or fresh:
        draft = event or EventDraft(EventDomain.TOOL, "tool.action_observed", intent.run_id,
                                    intent.tenant, intent.principal_id, action_id=intent.action_id)
        drafts.append(replace(draft, payload={**draft.payload, "fact": accepted}))
    result = replace(current, facts=facts, checking=checking)
    if current.status is not result.status:
        result = replace(result, updated_at=now, reason_code="not_checked")
    return result, drafts, fresh


def settle(current: ActionRecord, record: ActionRecord, event: EventDraft,
           receipt: ExecutionReceipt, quorum: int, now: datetime,
           ) -> tuple[ActionRecord, list[EventDraft]]:
    from ..contracts.identity import person_key
    if current != record or not needs_person(current):
        raise ContractViolation("settlement: action changed: read the record again")
    intent = record.intent
    check_about(intent.action_id, intent.run_id, intent.tenant, event)
    check_receipt(record, receipt)
    happened = event.payload.get("happened")
    if (type(happened) is not bool or type(quorum) is not int or quorum < 1
            or (record.requirement and quorum < record.requirement.quorum)):
        raise ContractViolation("settlement: invalid vote: supply yes or no for this action")
    settlers = set(map(person_key, record.settlers))
    if event.event_type != "human.settlement" or person_key(event.actor) in settlers:
        raise ContractViolation("settlement: already voted: ask another person")
    facts, _ = apply(record.facts, "vote")
    record = replace(record, settlers=record.settlers | {event.actor})
    if not happened and len(settlers) + 1 < quorum:
        return record, [event]
    facts, word = apply(facts, "settle_yes" if happened else "settle_no")
    reason = "settled_by_person"
    if happened:
        notes = receipt.notes if "landed" in receipt.notes else (*receipt.notes, "landed")
        receipt = replace(receipt, notes=notes, result_class=ResultClass.UNVERIFIED,
                          verified=False if record.facts.check == "failed" else None)
        if receipt.verified is None:
            reason = "not_checked"
            if record.facts.disputed:
                record = replace(record, pending_fields={**record.pending_fields, "resolved": True})
        elif record.reason_code == "wrong_record":
            reason = "wrong_record"
    closing = replace(event, domain=EventDomain.TOOL, event_type=RECONCILED,
                      payload={"landed": happened, "fact": word,
                               **({"verified": receipt.verified} if happened else {})},
                      protected=None)
    return replace(record, facts=facts, updated_at=now, reason_code=reason,
                   receipt=receipt if happened else None), [event, closing]

def needs_person(record: ActionRecord) -> bool:
    return record.status in (S.UNKNOWN, S.UNVERIFIED) and not record.settled_by_person

def validate(record: ActionRecord) -> ActionRecord:
    facts = record.facts
    if (type(facts) is not State or type(facts.phase) is not str or type(facts.check) is not str
            or (facts.delivery is not None and type(facts.delivery) is not bool)
            or any(type(flag) is not bool for flag in (
                facts.claimed, facts.abandoned, facts.absent, facts.reported, facts.disputed,
                facts.erased, facts.settled, facts.yes_seen))
            or facts not in _REACHABLE or facts.claimed != (record.checking is not None)
            or (facts.settled and not record.settlers)
            or facts.disputed != (record.reason_code == "conflicting_reply")
            or (record.checking is not None and type(record.checking) is not datetime)
            or (record.receipt is not None and (
                not isinstance(record.receipt, ExecutionReceipt)
                or facts.status not in (S.SUCCEEDED, S.UNVERIFIED)
                or record.receipt.result_class is not (
                    ResultClass.SUCCESS if facts.status is S.SUCCEEDED else ResultClass.UNVERIFIED
                )
                or record.receipt.verified is not _VERDICTS.get(facts.check)
            ))):
        raise ContractViolation("action: inconsistent facts: restore the original record")
    return record


def reachable() -> set[State]:
    pending = [State()]
    seen: set[State] = set()
    while pending:
        state = pending.pop()
        if state in seen:
            continue
        seen.add(state)
        for row in TABLE:
            try:
                pending.append(apply(state, row.event)[0])
            except ContractViolation:
                continue
    seen.remove(State())
    return seen


_REACHABLE = reachable()
EMPTY = State()
PROPOSAL = apply(EMPTY, "propose")[0]


def replay(state: State, event: EvidenceEvent) -> State:
    kind = event.event_type
    if kind == "policy.denied" and not event.payload.get("closed"):
        return state
    if kind == "human.settlement":
        return apply(state, "vote")[0]
    if kind == RECONCILED and event.payload.get("landed") is not False and (
        event.payload.get("landed") is not True and event.payload.get("verified") is True
    ):
        return state  # An unreadable delivery answer cannot establish success.
    if kind in TELLS_STATE or "fact" in event.payload:
        return apply(state, decode(kind, event.payload))[0]
    return state


def project(item: dict[str, Any], state: State, event: EvidenceEvent) -> None:
    if state.phase != "empty":
        item["status"] = state.status.value
        if state.settled and state.delivery:
            item["settled_by_person"] = True
        else:
            item.pop("settled_by_person", None)
    elif event.event_type == "policy.denied":
        item["status"] = "denied"
    elif event.event_type == "tool.action_duplicate":
        item["status"] = "duplicate"
    else:
        item.setdefault("status", "unknown")
    if event.event_type.startswith("tool."):
        item.update({k: v for k, v in event.payload.items() if k != "fact"})
    if event.event_type == RECONCILED:
        item["verified"] = event.payload.get("verified")
    if state.disputed:
        item["landed"] = None
    elif state.delivery is True and state.phase == "observed" and state.status is S.UNVERIFIED:
        item["landed"] = True

def same_projection(record: ActionRecord, label: str, erased: bool, pending: bool) -> bool:
    return (record.status == label and record.redacted == erased
            and record.verification_pending == pending)

def check_start(record: ActionRecord, revision: int, approval_id: str | None) -> None:
    from ..errors import PolicyDenied, ReplayDetected
    if approval_id and record.status is S.DENIED and record.reason_code == "approval_denied":
        raise PolicyDenied("approval: denied: check votes", reason_code="approval_denied")
    if record.status not in VOTABLE or type(revision) is not int or record.revision != revision:
        raise ReplayDetected(f"action {record.intent.action_id} is already {record.status}")

def close(record: ActionRecord, event: EventDraft, at: datetime,
          reason: str) -> tuple[ActionRecord, list[EventDraft]]:
    draft = replace(event, event_type=closing_event(record, reason))
    return move(record, revision=record.revision, at=at, changes={"reason_code": reason},
                events=[draft])

def account(record: ActionRecord) -> Literal["release", "hold", "count"]:
    """A proposal holds its key. Only dispatches also consume the limit."""
    if record.status in COUNTS_TOWARD_LIMITS:
        return "count"
    return "hold" if record.status in VOTABLE else "release"

def erase(record: ActionRecord, **blank: Any) -> ActionRecord:
    facts, _ = apply(record.facts, "erase")
    return replace(
        record, facts=facts, checking=None, **blank,
        receipt=None
        if record.receipt is None
        else replace(
            record.receipt, build="", output={}, output_digest=None, external_ref=None,
            notes=("landed",) if "landed" in record.receipt.notes else (),
        ),
    )

def effects(items: Mapping[str, Mapping[str, Any]], *, open_only: bool = False) -> tuple[str, ...]:
    from ..contracts.risk import RiskTier
    if open_only:
        return tuple(k for k, row in items.items() if not row.get("redacted")
                     and row["status"] in OPEN_OUTCOMES)
    return tuple(k for k, row in items.items() if row["status"] in COUNTS_TOWARD_LIMITS
                 and (row.get("risk_tier") is None or RiskTier(row["risk_tier"]).has_side_effect))


_QUESTIONS = (_NAMES["ask"], "human.emergency_review_opened")


def check_item_event(
    item: ApprovalItem, event: EventDraft | EvidenceEvent,
    told_by: str = _NAMES["ask"], **says: Any,
) -> None:
    """Refuse an event that does not tell just this about ``item``."""
    if event.event_type != told_by:
        raise ContractViolation(f"this change is told by {told_by}")
    check_about(item.action_id, item.run_id, item.tenant, event)
    for name, value in {"approval_id": item.approval_id, **says}.items():
        if event.payload.get(name) != value:
            raise ContractViolation(f"the event does not say the same {name}")


def fold(actions: dict[str, dict[str, Any]], event: EvidenceEvent,
         approvals: list[EvidenceEvent], incomplete: str) -> None:
    from ..errors import EvidenceChainBroken
    key, kind = event.action_id, event.event_type
    if kind in _QUESTIONS:
        approvals.append(event)
    if key:
        if kind == _NAMES["propose"]:
            if key in actions:
                raise EvidenceChainBroken(incomplete)
            actions[key] = {"run": event.run_id, "tenant": event.tenant, "start": 0,
                            "facts": EMPTY, "settlers": set()}
        if key in actions:
            if kind == _NAMES["start"]:
                actions[key]["start"] = event.sequence
            _advance(actions[key], event)
    for changed, stamp in event.action_rows.items():
        if changed not in actions:
            raise EvidenceChainBroken(incomplete)
        actions[changed]["digest"] = stamp
    if kind == "protected.disposed":
        for erased in event.payload["action_ids"]:
            if erased in actions:
                _advance(actions[erased], event)


def _advance(stored: dict[str, Any], event: EvidenceEvent) -> None:
    from ..errors import EvidenceChainBroken
    try:
        state = stored["facts"]
        if event.event_type == "human.settlement":
            stored["settlers"].add(event.actor)
        if event.event_type == "protected.disposed":
            state = apply(state, "erase")[0]
        else:
            state = replay(state, event)
        if state.disputed and event.payload.get("fact") in ("conflict", "opposed"):
            stored["settlers"].clear()
        stored["facts"] = state
    except ContractViolation as exc:
        raise EvidenceChainBroken("action: impossible history: restore the ledger") from exc

def matches(record: ActionRecord, stored: dict[str, Any], label: str,
            erased: bool, pending: bool) -> bool:
    return (stored["facts"] == record.facts and stored["settlers"] == record.settlers
            and same_projection(record, label, erased, pending))

def verification_pending(self: ActionRecord) -> bool:
    """A recorded verdict takes precedence over an earlier timeout."""
    if self.redacted or self.facts.disputed or self.facts.check != "pending":
        return False
    if self.status is ActionStatus.UNKNOWN:
        return (bool(self.pending_fields) or self.delivery is True) and self.verifier_required
    return self.status is S.UNVERIFIED

def landed_unverified(self: ActionRecord) -> bool:
    """Delivery is known. Verification may be pending or may have failed."""
    return self.status is S.UNVERIFIED and self.delivery is True

def accepted_by_person(self: ActionRecord) -> bool:
    """A person said that it landed, so a run may go on. A lookup alone may not free a
    run: a check may have said no, and somebody has to look at that."""
    return self.landed_unverified and self.settled_by_person

def rendering(record: ActionRecord, intent: ActionIntent) -> str | None:
    if ("action" in intent.arguments and not record.redacted and record.receipt
            and "text" in record.receipt.output
            and (record.intent.run_id != intent.run_id or record.intent.build != intent.build)):
        return record.rendering
    return None

def repeat(record: ActionRecord | None) -> Literal[
    "resume", "restore", "receipt", "refuse", "report"
]:
    if record is not None:
        if record.status is S.WAITING:
            return "resume"
        if record.status is S.DENIED:
            return "refuse"
        if record.status in (S.SUCCEEDED, S.UNVERIFIED):
            if (record.status is S.SUCCEEDED and not record.redacted
                    and record.receipt and record.receipt.external_ref):
                return "restore"
            return "receipt"
    return "report"


def interruption(record: ActionRecord | None) -> tuple[
    Literal["interrupt", "abandon", "close", "keep", "leave"], datetime | None
]:
    if record is not None:
        if record.checking:
            return "abandon", record.checking
        if record.status is S.STARTED:
            return "interrupt", record.updated_at
        if record.status is S.PROPOSED:
            return "close", None
        if record.status is S.WAITING:
            return "keep", None
    return "leave", None

def review(record: ActionRecord, *, tally: bool = False
           ) -> Literal["vote", "close", "expire", "review"]:
    if record.status in NEVER_RAN:
        return "expire" if tally and record.reason_code == "approval_expired" else "close"
    return "vote" if record.status in VOTABLE else "review"

def verified_effect(record: ActionRecord) -> bool:
    return bool(record.status is S.SUCCEEDED and record.receipt and record.receipt.verified is True)

def balance(record: ActionRecord, *, returning: bool = False
            ) -> Literal["ignore", "reserve", "apply"]:
    if returning and record.landed_unverified:
        return "apply"
    if not record.start_sequence or record.status not in COUNTS_TOWARD_LIMITS:
        return "ignore"
    if record.status in OPEN_OUTCOMES and (
        record.facts.check == "failed" or not record.landed_unverified
    ):
        return "reserve"
    return "apply"

def finished(record: ActionRecord) -> bool:
    return record.status in SETTLED or record.accepted_by_person

def retention(record: ActionRecord) -> str:
    if record.redacted:
        return "cleared"
    if not finished(record):
        return "open"
    return "ready" if review(record) == "close" else "review"


def erased(record: ActionRecord) -> bool:
    return record.redacted

def lookup(record: ActionRecord) -> Literal["answer", "failed", "check"]:
    if record.facts.disputed:
        raise OutcomeUnknown("action: conflicting replies: ask a person to settle",
                             action_id=record.intent.action_id)
    if (record.redacted and record.settled_by_person and record.receipt
            and record.receipt.verified is not True):
        raise OutcomeUnknown("action: details disposed of: check the original record",
                             action_id=record.intent.action_id)
    if record.status not in (S.UNKNOWN, S.UNVERIFIED):
        return "answer"
    if record.landed_unverified and not record.verification_pending:
        return "failed"
    return "check"


def after_reply(record: ActionRecord, negative: bool = False) -> Literal[
    "absent", "reject", "compare", "check"
]:
    fields = record.pending_fields
    if record.facts.disputed:
        lookup(record)  # Reject a conflict discovered while recording this reply.
    if record.facts.check == "failed":
        return "reject"
    if (negative and record.status is S.UNKNOWN and not fields
            and record.reason_code != "handler_returned"):
        return "absent"
    if "output" in fields and (not fields.get("lost_ref") or record.released is not None
                               or fields["output"]):
        return "compare"
    return "check"


def after_check(record: ActionRecord, attempt: Verdict, wrong_record: bool,
                answer: object) -> tuple[
    Literal["conflict", "confirm", "read", "wait", "reject"], bool, str
]:
    landed = record.delivery is True
    if attempt.verified is True:
        return ("conflict" if record.delivery is False else "confirm"), landed, ""
    if attempt.unchecked and record.settled_by_person:
        not_checked(record.intent.action_id, record.pending_fields)
    if (not record.verifier_required and not wrong_record
            and attempt.verified is None and answer):
        return "read", landed, ""
    if attempt.unchecked:
        if answer is None:
            not_checked(record.intent.action_id, record.pending_fields)
        return "wait", landed, "not_checked"
    wrong = record.reason_code == "wrong_record" or wrong_record
    return "reject", landed, "wrong_record" if wrong else "unverified"

def closing_event(record: ActionRecord, reason: str) -> str:
    expire = record.status is S.WAITING and reason != "approval_denied"
    return _NAMES["expire" if expire else "deny"]

def queue(purpose: str) -> AbstractSet[S]:
    return {
        "dispatch": {S.STARTED},
        "open": OPEN_OUTCOMES,
        "lookup": {S.UNKNOWN, S.UNVERIFIED},
        "reports": {S.UNVERIFIED},
        "all": set(S),
        "approval": {S.WAITING},
        "review": OPEN_OUTCOMES | {S.WAITING},
        "proposed": {S.PROPOSED},
        "proposals": VOTABLE,
    }[purpose]

def filters(purpose: str) -> Iterator[dict[str, Any]]:
    return ({"status": label} for label in sorted(queue(purpose)))

def waiting_filter(all_actions: bool) -> dict[str, Any]:
    return {} if all_actions else {"status": S.WAITING}

def awaiting_lookup(item: ActionSummary) -> bool:
    return item.verification_pending or item.status is not S.UNVERIFIED

def display(record: ActionRecord, purpose: Literal["status", "doubt", "lookup", "warning"]
            = "status", error: str | None = None) -> tuple[str, bool]:
    """Plain words and whether a person needs to look after reconciliation."""
    if purpose == "status":
        return record.status.value, False
    if purpose == "doubt":
        return record.status.value, record.landed_unverified
    if record.unanswered_delivery:
        return record.unanswered_delivery, False
    if purpose == "warning":
        return "", False
    if record.status is S.NOT_EXECUTED:
        return "did not happen", False
    if record.status is S.SUCCEEDED or record.landed_unverified:
        if record.verification_pending:
            return "happened, verification pending", True
        if record.facts.check == "failed":
            return "happened, verification failed", True
        return "happened", False
    return "still unknown: " + ("check the record" if error is None else error), True

def statement(receipt: ExecutionReceipt) -> tuple[str, str]:
    """One answer for a new delivery and the receipt of an earlier one."""
    shown = receipt.output.get("text")
    if isinstance(shown, str):
        return "show", shown
    if receipt.external_ref or "landed" in receipt.notes:
        return "withhold", ""
    return "refuse", ""


def withheld(receipt: ExecutionReceipt) -> ExecutionReceipt:
    return replace(receipt, output={}, external_ref=None,
                   notes=("landed",) if receipt.external_ref else receipt.notes)

def response(receipt: ExecutionReceipt) -> str:
    return {ResultClass.UNKNOWN: "retry", ResultClass.UNVERIFIED: "review",
            ResultClass.DUPLICATE: "repeat", ResultClass.SUCCESS: "done"}.get(
                receipt.result_class, "other")

def settlement(record: ActionRecord) -> tuple[ExecutionReceipt, bool]:
    if not needs_person(record):
        raise ContractViolation("settlement: no doubt: choose an unknown or unverified action")
    if record.tier is None:
        raise ContractViolation("settlement: missing original terms: restore the action record")
    receipt = record.receipt or replace(
        record.make_receipt(ResultClass.UNVERIFIED, None), notes=("reply lost",)
    )
    if record.facts.check == "failed":
        receipt = replace(receipt, verified=False)
    return receipt, record.lookup_abandoned


def record_answer(
    record: ActionRecord, audience: str | None, *, caller: tuple[str, Principal] | None = None,
    keyed: bool = False, live: bool = False,
) -> Literal["whole", "status", "waiting", "not_started"] | None:
    """Only a matched key crosses runs. Live means current rights and budget."""
    if audience is not None and record.delegation.body.audience != audience:
        return None
    if caller is None:
        return "status"
    run_id, person = caller
    intent = record.intent
    local = intent.run_id == run_id
    if (intent.tenant != person.tenant or intent.principal_id != person.id
            or not (local or keyed)):
        return None
    if not record.start_sequence:
        if record.status is ActionStatus.WAITING:
            return "waiting"
        if record.status in (ActionStatus.STALE, ActionStatus.DENIED):
            return "not_started"
    return "whole" if live and local and not record.redacted else "status"


def limited_receipt(receipt: ExecutionReceipt, run_id: str, intent: ActionIntent,
                    tier: RiskTier, visible: bool, taken: str) -> ExecutionReceipt:
    return ExecutionReceipt(
        action_id=receipt.action_id if visible else "", action_digest="", run_id=run_id,
        capability=intent.capability, risk_tier=tier, result_class=receipt.result_class,
        executed_at=None, policy_version="", decision_id="", evidence_ref="",
        notes=() if visible else (taken,),
    )


def previous(record: ActionRecord, whole: bool) -> tuple[ExecutionReceipt, ExecutionReceipt | None]:
    from ..errors import NotExecuted, PolicyDenied, PublicCode
    action_id = record.intent.action_id
    if (record.settled_by_person and record.receipt is not None
            and record.receipt.result_class is ResultClass.UNVERIFIED):
        # A person found that it landed. The result is still unverified.
        ref = record.receipt.external_ref if whole else None
        return replace(record.receipt, output={}, external_ref=ref), None
    match record.status:
        case ActionStatus.SUCCEEDED if record.receipt is not None:
            duplicate = replace(record.receipt, result_class=ResultClass.DUPLICATE, output={})
            if not whole and duplicate.external_ref is not None:
                duplicate = replace(duplicate, external_ref=None, notes=("landed",))
            return duplicate, record.receipt
        case ActionStatus.PROPOSED | ActionStatus.STARTED:
            raise OutcomeUnknown("this action is still in progress", action_id=action_id)
        case ActionStatus.UNKNOWN | ActionStatus.UNVERIFIED:
            if record.verification_pending:
                not_checked(action_id, record.pending_fields)
            raise OutcomeUnknown(PublicCode.OUTCOME_UNKNOWN.value, action_id=action_id)
        case ActionStatus.NOT_EXECUTED:
            raise NotExecuted("the action did not run")
        case ActionStatus.DENIED if record.reason_code in NEVER_STARTED:
            raise NotExecuted("the action did not run")
        case _:
            refusal = PolicyDenied(
                PublicCode.NOT_PERMITTED.value, reason_code=PublicCode.NOT_PERMITTED.value
            )
            if record.reason_code == "run_ended":
                refusal.reason_code = "run_ended"
            if record.status is ActionStatus.STALE and record.reason_code in (
                Advice.STALE, Advice.VERSION, Advice.EXPIRED, Advice.CHANGED
            ):
                refusal.next_step = _INDEX[S.WAITING, "expire"].advice
                if record.reason_code in (Advice.STALE, Advice.VERSION):
                    refusal.reason_code = Advice.STALE.value
            refusal.action_id = action_id
            raise refusal

def not_checked(action_id: str, fields: Mapping[str, Any]) -> Never:
    if problem := fields.get("lost_ref"):
        raise OutcomeUnknown(f"external_ref: {problem}", action_id=action_id)
    raise OutcomeUnknown(
        "action: not checked yet: reconcile again when the verifier is available",
        action_id=action_id,
    )


NEVER_STARTED = frozenset({"proposal_expired", "process_stopped"})


def open_work(record: ActionRecord) -> bool:
    return record.status in VOTABLE | OPEN_OUTCOMES

def summary(row: Sequence[Any]) -> ActionSummary:
    from ..contracts.store import ActionSummary
    return ActionSummary(row[0], row[1], row[2], row[3], row[4], S(row[5]),
                         datetime.fromisoformat(row[6]), bool(row[7]))

def filter_value(label: S | None) -> str | None:
    return label.value if label is not None else None

def filter_labels(labels: Collection[S]) -> list[str]:
    if any(type(label) is not S for label in labels):
        raise ContractViolation("actions: unknown filter: choose an action state")
    return sorted({s.value for s in labels})

def follows(record: ActionRecord, *facts: str) -> bool:
    """Check the store's projection against the events exercised by conformance."""
    return any(row.event in facts and row.target == record.status for row in TABLE)

def warning(state: State) -> str | None:
    from ..contracts.store import UNANSWERED_DELIVERY
    if state.erased and state.delivery is True and state.check == "pending":
        return UNANSWERED_DELIVERY
    return None

def history(chain: Sequence[EvidenceEvent], run_id: str | None = None,
            items: dict[str, dict[str, Any]] | None = None) -> dict[str, State]:
    """Fold a run, including platform erasure. Never take a label from a working row."""
    states: dict[str, State] = {}
    for event in chain:
        if event.event_type == "protected.disposed":
            for key in event.payload["action_ids"]:
                if key in states:
                    states[key], _ = apply(states[key], "erase")
                    if items is not None:
                        items[key]["redacted"] = True
                        if note := warning(states[key]):
                            items[key]["delivery"] = note
        elif event.action_id and (run_id is None or event.run_id == run_id):
            key = event.action_id
            states[key] = replay(states.get(key, EMPTY), event)
            if items is not None:
                project(items.setdefault(key, {}), states[key], event)
    return states


def access(chain: Sequence[EvidenceEvent]) -> tuple[
    dict[int, str], dict[str | None, str], dict[int, EvidenceEvent], dict[str, str | None]
]:
    """A report already records access. Otherwise annotate the original dispatch."""
    states = history(chain)
    reported = {e.action_id for e in chain if e.event_type in (_NAMES["pass"], _NAMES["fail"])}
    absent = {key for key, state in states.items() if state.absent}
    kinds, proposers = {}, {}
    for e in chain:
        key, kind = e.action_id, e.event_type
        if kind == _NAMES["propose"]:
            proposers[key] = e.actor
        elif kind == _NAMES["ask"]:
            kinds[e.sequence] = "queue"
        elif kind in (_NAMES["pass"], _NAMES["fail"]):
            kinds[e.sequence] = "accessed"
        elif kind == _NAMES["start"] and key not in reported and key not in absent:
            landed = key and states[key].delivery is True
            kinds[e.sequence] = "accessed" if landed else "may_have_accessed"
    # Keep the first access time. A later confirmation may identify the fields sent.
    disclosures: dict[int, EvidenceEvent] = {}
    confirmed = {e.action_id: e for e in chain if e.event_type == "disclosure.recorded"
                 and e.action_id and e.payload.get("certain") is True}
    told = set(absent)
    for event in chain:
        key = event.action_id
        if event.event_type != "disclosure.recorded" or key in told:
            continue
        if key:
            told.add(key)
        detail = confirmed.get(key, event) if key else event
        state = states.get(key) if key else None
        certain = detail.payload.get("certain") is True and not (state and state.disputed)
        kinds[event.sequence] = "disclosed" if certain else "may_have_been_disclosed"
        disclosures[event.sequence] = detail
    return (kinds, proposers, disclosures,
            {k: warning(s) for k, s in states.items() if s.erased})


def remaining(record: ActionRecord, attempt: Verdict) -> Mapping[str, Any]:
    if attempt.unchecked:
        return record.pending_fields
    tags = record.pending_fields.get("output_tags")
    return {"output_tags": tags} if tags and attempt.verified is False else {}

def check_answer(answer: bool | None, lost_ref: str | None = None) -> Verdict:
    """A missing reference can explain a negative answer from the verifier."""
    if lost_ref and answer is False:
        answer = None
    return Verdict(answer) if isinstance(answer, bool) else Verdict(None, True)

def principal(run: Sequence[EvidenceEvent]) -> str | None:
    """Prefer the proposer. Other actors may be the service or the guard."""
    for wanted in (_NAMES["propose"], "delegation.minted", "run.started"):
        for event in run:
            if event.event_type == wanted:
                return event.actor
    return None

def sources(chain: Sequence[EvidenceEvent]) -> Iterator[tuple[EvidenceEvent, str | None]]:
    """Keep reads interleaved with pages and notes in the order they were made."""
    for event in chain:
        name = event.payload["capability"] if event.event_type == _NAMES["pass"] else None
        yield event, name

def explanations(chain: Sequence[EvidenceEvent], key: str) -> list[EvidenceEvent]:
    """Staleness explains the refusal even if a slower worker was refused later."""
    found = [e for e in chain if e.action_id == key and e.protected_ref is not None]
    return sorted(reversed(found), key=lambda e: e.event_type != _NAMES["expire"])

def tool_response(receipt: ExecutionReceipt) -> tuple[str, dict[str, Any]]:
    answer = response(receipt)
    if answer == "review":
        return answer, {"verified": receipt.verified}
    return answer, {}

def report_fields(record: ActionRecord) -> dict[str, Any]:
    return dict(status=record.status, settled_by_person=record.settled_by_person)

def source_receipt(record: ActionRecord) -> ExecutionReceipt | None:
    return record.receipt

def slot(record: ActionRecord, name: str) -> tuple[Any, bool]:
    """Statement terms come from the request. Only returned values need opening."""
    if name in {"resource", "amount", "currency"}:
        return getattr(record.intent, name), False
    return record.receipt.output.get(name) if record.receipt else None, True

def competing(records: Iterable[ActionRecord], intent: ActionIntent) -> Iterator[ActionRecord]:
    for r in records:
        if (r.intent.subject and intent.subject
                and subject_key(r.intent.subject) != subject_key(intent.subject)):
            continue
        if (not r.landed_unverified and r.intent.currency == intent.currency
                and r.intent.amount is not None and r.payment):
            yield r

def routine_refusal(drafts: Iterable[EventDraft]) -> bool:
    told = {draft.event_type for draft in drafts}
    return bool(told) and told <= {_NAMES["deny"], _NAMES["expire"]}

def resume_fields(record: ActionRecord) -> Mapping[str, Any]:
    return record.pending_fields

def claim(record: ActionRecord) -> datetime | None:
    return record.checking

def recovery(record: ActionRecord, *, scanning: bool = False
             ) -> Literal["skip", "verify", "lookup"]:
    if scanning and (record.redacted or record.tier is None or not record.tier.has_side_effect
                     or not (record.lookup_required or record.verification_pending)):
        return "skip"
    if record.verification_pending and (not record.lookup_required or (
        record.given_ref is not None and
        set(record.permitted or ()) <= record.pending_fields.get("output", {}).keys()
    )):
        return "verify"
    return "lookup"

def resume(record: ActionRecord) -> tuple[bool, bool, bool | None]:
    fields = record.pending_fields
    return not fields.get("resolved"), record.verification_pending, fields.get("verdict")

def completion(attempt: Verdict, wrong_record: bool) -> tuple[str, bool, str]:
    confirmed = attempt.verified is not False and not attempt.unchecked
    reason = "not_checked" if attempt.unchecked else "wrong_record" if wrong_record else ""
    kind = _NAMES["pass" if confirmed else "fail"]
    return kind, confirmed, reason

def verdict(attempt: Verdict) -> bool | None:
    return attempt.verified

def receipt_for(record: ActionRecord, attempt: Verdict, confirmed: bool,
                rejected: bool) -> tuple[ExecutionReceipt, bool]:
    if rejected and record.receipt:
        return record.receipt, True
    result = ResultClass.SUCCESS if confirmed else ResultClass.UNVERIFIED
    return record.make_receipt(result, attempt.verified), False

def disclosure_due(record: ActionRecord, attempt: Verdict, wrong_record: bool) -> bool:
    return not (attempt.unchecked or wrong_record or record.reason_code == "wrong_record")

def refusal(record: ActionRecord) -> Literal["unknown", "retry", "refused"]:
    if review(record) != "close":
        return "unknown"
    return "retry" if record.reason_code in NEVER_STARTED else "refused"


# Public instructions. No protected detail or words chosen by a rule reach a tool.
TAKEN = "this part of the case is taken, ask the case owner"
NO_REPLY = "action: the downstream system could not say whether this landed: reconcile later"
NO_DELIVERY = "action: reconciler found nothing after a reply: check the record before settling"
NO_CHECK = "action: verification failed: check the record and supply a reconciler"
DISPUTE = "action: conflicting replies: ask a person to settle"
BUILD_CHANGED = "approval: the build changed: after closure, propose the action again"
PAYMENT_OPEN = "payment: outcome still open: reconcile the earlier payment before retrying"
BUILD_MOVED = "action: build changed: ask again only after the old request closes"
WAIVER_ENDED = "action: the waiver ended: ask again only after this request closes"
CONFLICT = "The request differs. Check the original request with a person."
CASE_CONFLICT = "workflow part: different request: check the original with the case owner"
EARLIER = "action: earlier delivery unresolved: settle the earlier action"
TIME_OVER = "This run's time is over. Begin again."
PROPOSAL_WORDS = "workflow tool: effect: read the model proposal as data and call a named part"
STALE_QUESTION = (
    "This request needs fresh approval. The requester should use the current form with the "
    "same key. Follow the answer before making another request."
)
_WORDS = {
    Next.STOP: "Do not try this again, and do not look for another way to do it. "
               "Tell the person that you cannot do this.",
    Next.WAIT: "Nothing has happened yet. A person has to approve this first. "
               "Do not call the tool again. Say that it is waiting for approval.",
    Next.PERSON: "This may or may not have happened. Do not call the tool again. "
                 "Tell the person that somebody has to check it.",
    Next.SAME: "Nothing started. Repeat the same request with the same key on the "
               "current release for fresh approval.",
    Next.NEW: "The old form is closed. Nothing started. Submit the current form once "
              "with a new key for fresh approval.",
}


def _instruction(source: S, event: str, *, changed: bool = False) -> str:
    step = _INDEX[source, event].advice
    if step is None:
        raise ContractViolation("action: missing instruction: complete the table")
    if step is Next.SAME:
        step = Next.NEW if changed else Next.SAME
    return _WORDS[step]


NEXT: Final[Mapping[PublicCode, str]] = {
    PublicCode.DENIED: "A person said no. Do not ask again. Tell the person you work for.",
    PublicCode.NOT_PERMITTED: _instruction(S.PROPOSED, "deny"),
    PublicCode.NEEDS_APPROVAL: _instruction(S.PROPOSED, "ask"),
    PublicCode.INVALID_REQUEST: (
        "Compare your arguments with the tool's schema and correct them. "
        "If they already match, stop and tell the person."
    ),
    PublicCode.LIMIT_REACHED: "A limit is used up. Stop, and tell the person.",
    PublicCode.UNAVAILABLE: (
        "The system could not be reached. Check the original record before trying again."
    ),
    PublicCode.DUPLICATE: "This was already done before. It was not done a second time.",
    PublicCode.OUTCOME_UNKNOWN: _instruction(S.STARTED, "interrupt"),
}
"""What the model may do next, for each public code. Fixed text, so no detail leaks."""

_DID_NOT_RUN: Final = (
    "Nothing has happened: the system that was asked did not do it. "
    "Check that you named the right record. If you did, tell the person."
)


def still_unverified(action_id: str, *, missing_result: bool = False) -> Never:
    advice = "check the record before taking further action"
    if missing_result:
        advice += ". For a reference, return CapabilityResult(external_ref=...)"
    raise OutcomeUnknown(f"action: landed but unverified: {advice}", action_id=action_id)


def missing_lookup(name: str, intent: ActionIntent) -> Never:
    raise OutcomeUnknown(
        f"action: no check for {name}@{intent.capability_version}: "
        "restore its lookup and verifier, or ask a person to settle", action_id=intent.action_id,
    )


def sign_in(action_id: str | None, detail: str | None = None) -> PolicyDenied:
    message = detail if detail is not None else "the action still waits"
    error = PolicyDenied(f"resume: {message}: sign in again, then resume",
                         reason_code="sign_in_required")
    error.action_id, error.retryable = action_id, detail is None
    return error


def conflict_words(exc: CausewayError, part: bool) -> str:
    if isinstance(exc, EarlierDelivery):
        return EARLIER
    return CASE_CONFLICT if part else CONFLICT


def public_recovery(refusal: PolicyDenied, exc: CausewayError, *, waiting: bool,
                    retryable: bool) -> None:
    reason = exc.recovery()
    if reason is Advice.HOLD:
        refusal.next_step = Next.PERSON
    elif not retryable:
        if reason is Advice.STOPPED:
            refusal.next_step = Next.WAIT
        elif waiting and reason in (Advice.STALE, Advice.VERSION, Advice.EXPIRED, Advice.CHANGED):
            refusal.next_step = _INDEX[S.WAITING, "expire"].advice
            if reason in (Advice.STALE, Advice.VERSION):
                refusal.reason_code = Advice.STALE.value


def _answer(code: PublicCode, action_id: str | None = None, *,
            words: str = "", status: str = "refused") -> dict[str, Any]:
    result = {"status": status, "code": code.value, "next": words or NEXT[code]}
    if action_id:
        result["action_id"] = action_id
    return result


def refused(code: PublicCode, action_id: str | None = None) -> dict[str, Any]:
    if code in (PublicCode.OUTCOME_UNKNOWN, PublicCode.UNAVAILABLE):
        return _answer(PublicCode.OUTCOME_UNKNOWN, action_id, status="unknown")
    return _answer(code, action_id)


def conflict(part: bool = False) -> dict[str, Any]:
    return _answer(PublicCode.INVALID_REQUEST, words=CASE_CONFLICT if part else CONFLICT)


def needs_record(error: PolicyDenied) -> bool:
    return (error.retryable or error.public_code is PublicCode.UNAVAILABLE
            or error.next_step is Next.SAME or error.recovery() is Advice.STALE)


class _ClosedForm(PolicyDenied):
    """An incompatible question closed without a start."""


def form_route(record: ActionRecord) -> Literal["close", "closed", "keep"]:
    if not record.start_sequence and not erased(record):
        if record.status is S.WAITING:
            return "close"
        if record.status is S.STALE and record.reason_code in (Advice.FORM, Advice.EXPIRED):
            return "closed"
    return "keep"


def changed_form(closed: ActionRecord, holder: ActionRecord | None, retried: bool) -> PolicyDenied:
    if retried or holder != closed or form_route(closed) != "closed":
        return PolicyDenied(CONFLICT, reason_code=Advice.DIFFERENT.value)
    error = _ClosedForm(_instruction(S.WAITING, "expire", changed=True),
                        reason_code=Advice.FORM.value)
    error.next_step = Next.NEW
    error.action_id = closed.intent.action_id
    return error


def guidance(error: PolicyDenied, target: str | None, *, stopped: str | None, room: bool,
             part: bool, expired: bool) -> dict[str, Any]:
    reason, code = error.recovery(), error.public_code
    if reason is Advice.DIFFERENT:
        return conflict(part)
    if error.next_step is Next.PERSON or reason is Advice.HOLD:
        return _answer(code, target, words=EARLIER)
    if reason is Advice.TIME:
        return _answer(code, words=TIME_OVER)
    if reason is Advice.ENDED:
        return _answer(code, target, words="This run has ended. Check the original record.")
    if reason is Advice.SIGN_IN:
        return _answer(code, target, words="The action still waits. Sign in again, then "
                       "resume the same request.")
    if error.next_step is Next.WAIT or reason is Advice.STOPPED:
        return _answer(code, target, words="Wait until service resumes. Then repeat the "
                       "same request with the same key.")
    if reason is Advice.TOKEN and code is PublicCode.INVALID_REQUEST:
        return {**_answer(code, target, words="This token expired. Read the record again, "
                          "then make the same call."), "code": reason.value}
    changed = isinstance(error, _ClosedForm) and not part
    if changed or stopped:
        if not room:
            words = "Nothing started. No calls remain. Tell the person."
        elif changed or error.next_step is Next.SAME or reason is Advice.STALE:
            words = _instruction(S.WAITING, "expire", changed=changed)
        else:
            when = ("When service returns" if code is PublicCode.UNAVAILABLE
                    else "Once the hold clears")
            words = f"Nothing started. {when}, retry the same request and key."
        if room and expired:
            words = "Sign in again. " + words
        return _answer(code, stopped or target, words=words)
    return refused(code, target)


def paused(action_id: str) -> dict[str, Any]:
    return _answer(PublicCode.NEEDS_APPROVAL, action_id, status="needs_approval")


def after_approval(result: dict[str, Any]) -> None:
    if result["status"] == "needs_approval":
        result["next"] = ("Nothing has happened yet. A person has to approve this first. Say "
                          "so, and do not repeat the call until you are told it was approved. "
                          "Then make exactly the same call.")


def ended_session() -> dict[str, Any]:
    return _answer(PublicCode.NOT_PERMITTED, words="This session has ended. "
                   "Check the original record before any retry. Do not repeat an uncertain action.")


def shortened(result: dict[str, Any]) -> dict[str, Any]:
    notice = result.get("next", "Done.") + " The output was too long to send."
    return {**result, "output": {}, "next": notice}


def proposal_only(result: dict[str, Any]) -> dict[str, Any]:
    if result["code"] == PublicCode.INVALID_REQUEST.value:
        result["next"] = PROPOSAL_WORDS
    return result


def absent_reply(action_id: str | None) -> dict[str, Any]:
    return _answer(PublicCode.UNAVAILABLE, action_id, words=_DID_NOT_RUN)


def completed(receipt: ExecutionReceipt, output: Any) -> dict[str, Any]:
    response, detail = tool_response(receipt)
    if response == "retry":
        return refused(PublicCode.OUTCOME_UNKNOWN, receipt.action_id)
    result: dict[str, Any] = {"status": "done", "output": output}
    if receipt.action_id:
        result["action_id"] = receipt.action_id
    elif receipt.notes:
        return {**result, "code": PublicCode.DUPLICATE.value, "next": receipt.notes[0]}
    if response == "review":
        result |= detail
        result["next"] = ("Delivery was confirmed but the result was not verified. Do not repeat "
                          "the call. Ask a person to check the record.")
    elif response == "repeat":
        result |= {"code": PublicCode.DUPLICATE.value, "next": NEXT[PublicCode.DUPLICATE]}
    return result

"""One store, because one decision must commit once.

Starting an action touches five things: the action's own state, the delegation's
nonce, the approval, the idempotency key and the cumulative limits. If those lived
in five stores, a crash in the middle would leave them disagreeing, and two
processes could spend one approval twice. So there is one protocol, and
``begin_action`` changes all of it in one transaction or none of it.

It also writes ``tool.action_started`` in that same transaction, *before* the
handler runs. If the process dies during the effect, the reopened store shows an
action that started and never finished, which is the truth.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_CEILING, Decimal, localcontext
from enum import StrEnum
from fractions import Fraction
from typing import Any, Protocol, runtime_checkable

from ..errors import LimitReached, PolicyDenied
from .action import ActionIntent, ExecutionReceipt
from .delegation import SignedDelegation
from .evidence import EventDomain, EvidenceEvent
from .human import ApprovalItem, ApprovalRequirement, Vote
from .identity import DataClass, Principal
from .limits import LimitCheck
from .risk import RiskTier, Touches


class ActionStatus(StrEnum):
    """The life of one action."""

    PROPOSED = "proposed"
    WAITING = "waiting"
    """A person has to decide."""
    STARTED = "started"
    """The handler may be running. Found in this state after a crash means unknown."""
    SUCCEEDED = "succeeded"
    PART_DONE = "part_done"
    UNVERIFIED = "unverified"
    UNKNOWN = "unknown"
    DENIED = "denied"
    NOT_EXECUTED = "not_executed"
    STALE = "stale"
    """A waiting request expired, the run ended or a check no longer holds."""


_S = ActionStatus
TOLD_BY: Mapping[tuple[ActionStatus, ActionStatus], str] = {
    (_S.PROPOSED, _S.WAITING): "human.approval_requested",
    (_S.PROPOSED, _S.STARTED): "tool.action_started",
    (_S.PROPOSED, _S.DENIED): "policy.denied",
    (_S.WAITING, _S.STARTED): "tool.action_started",
    (_S.WAITING, _S.DENIED): "policy.denied",
    (_S.WAITING, _S.STALE): "tool.action_stale",
    (_S.STARTED, _S.PART_DONE): "tool.action_part_done",
    (_S.STARTED, _S.SUCCEEDED): "tool.action_succeeded",
    (_S.STARTED, _S.UNVERIFIED): "tool.action_unverified",
    (_S.STARTED, _S.UNKNOWN): "tool.action_unknown",
    (_S.STARTED, _S.NOT_EXECUTED): "tool.action_not_executed",
    (_S.UNVERIFIED, _S.SUCCEEDED): "tool.action_reconciled",
    (_S.UNVERIFIED, _S.UNVERIFIED): "tool.action_reconciled",
    (_S.UNKNOWN, _S.UNVERIFIED): "tool.action_reconciled",
    (_S.UNVERIFIED, _S.NOT_EXECUTED): "tool.action_reconciled",
    (_S.UNVERIFIED, _S.PART_DONE): "tool.action_reconciled",
    (_S.UNKNOWN, _S.SUCCEEDED): "tool.action_reconciled",
    (_S.UNKNOWN, _S.NOT_EXECUTED): "tool.action_reconciled",
    (_S.UNKNOWN, _S.PART_DONE): "tool.action_reconciled",
}
"""Every legal move, and the one event that tells it. The store refuses any other move, and
a move without its event, so the table of actions and the chain cannot tell two stories.
The names are those of ``evidence.events``, which imports this module."""

TRANSITIONS: Mapping[ActionStatus, frozenset[ActionStatus]] = {
    status: frozenset(to for was, to in TOLD_BY if was is status) for status in ActionStatus
}
"""Where an action can go from each state. Read from ``TOLD_BY``, so there is one table."""

TELLS_STATE = frozenset({"tool.action_proposed", *TOLD_BY.values()})
"""Events that say what state an action is in. A move brings exactly one of them."""

ONLY_WITH_ITS_CHANGE = (TELLS_STATE - {"policy.denied"}) | {
    "human.settlement",
    "human.vote_cast",
    "human.emergency_review_opened",
}
"""Events ``Store.append`` refuses. They are written with the change they tell or not at
all. A denial is not among them, because much is refused that was never stored."""

HOLDS_KEY = frozenset(
    {
        ActionStatus.PROPOSED,
        ActionStatus.WAITING,
        ActionStatus.STARTED,
        ActionStatus.SUCCEEDED,
        ActionStatus.PART_DONE,
        ActionStatus.UNVERIFIED,
        ActionStatus.UNKNOWN,
    }
)
"""States that keep an idempotency key taken. Only a certain non-effect frees it."""

OPEN_OUTCOMES = frozenset({ActionStatus.STARTED, ActionStatus.UNKNOWN, ActionStatus.UNVERIFIED})

ENDED_RUNS = frozenset({"completed", "failed", "cancelled"})
"""Run statuses nothing continues from."""

SETTLED = frozenset(
    {
        ActionStatus.SUCCEEDED,
        ActionStatus.PART_DONE,
        ActionStatus.DENIED,
        ActionStatus.NOT_EXECUTED,
        ActionStatus.STALE,
    }
)
"""Final states. A person can also settle delivery while the action stays unverified."""

COUNTS_TOWARD_LIMITS = frozenset(
    {
        ActionStatus.STARTED,
        ActionStatus.SUCCEEDED,
        ActionStatus.PART_DONE,
        ActionStatus.UNVERIFIED,
        ActionStatus.UNKNOWN,
    }
)
"""States a limit adds up. An unknown outcome counts: assume the money moved."""


@dataclass(frozen=True, slots=True)
class EventDraft:
    """An evidence event before the store gives it a place in the chain."""

    domain: EventDomain
    event_type: str
    run_id: str
    tenant: str
    actor: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    """Open facts. Only the keys allow-listed for this event type are accepted."""
    protected: Mapping[str, Any] | None = field(default=None, repr=False)
    """Restricted detail. Stored apart from the chain, reachable by reference."""
    action_id: str | None = None
    subject_ref: str | None = None
    """Keyed reference to the person the event is about, for "who saw my data?"."""
    retention_class: str | None = None


AddressLinks = tuple[tuple[str, str | None, frozenset[str], bool], ...]
"""Name, its undo, the actions it undoes and whether it can change an address."""
AddressUndos = frozenset[str] | Callable[[AddressLinks], frozenset[str]]
UndoNames = Callable[[str, str | None], frozenset[str]]


def recorded_undo(name: str, recorded: str | None) -> frozenset[str]:
    """Without a current registry only the recorded relation is known."""
    return frozenset({recorded}) if recorded else frozenset()


def address_restorations(
    history: AddressLinks, writes: set[str], undo_names: UndoNames = recorded_undo,
    known: frozenset[str] = frozenset(),
) -> frozenset[str]:
    """Follow an undo chain through any mix of old and current declarations."""
    edges: dict[str, set[str]] = {}
    sources = writes.copy()
    for name, undo, originals, changes_address in history:
        if changes_address:
            sources.add(name)
        edges.setdefault(name, set()).update(undo_names(name, undo))
        for original in originals:
            edges.setdefault(original, set()).update(undo_names(original, name))

    # A source itself counts only if an undo points back to it.
    pending = sources | known
    found = set(known)
    while pending:
        name = pending.pop()
        for undo in undo_names(name, None) | edges.get(name, set()):
            if undo not in found:
                found.add(undo)
                pending.add(undo)
    return frozenset(found)


@dataclass(frozen=True, slots=True)
class StartConditions:
    """What must still be true in the moment an action starts, besides what is stored with
    it. Nothing here has a default: a condition somebody forgot would be one not checked."""

    clock: Callable[[], datetime]
    """Read inside the transaction, once it holds its lock. A time read earlier is a time
    that has passed."""
    switches: tuple[str, ...]
    """Every kill switch that would stop this action."""
    conflicts_with: frozenset[str]
    """Capabilities nobody behind this action may also have used on its resource."""
    limits: tuple[LimitCheck, ...]
    grant_expires_at: datetime | None
    facts_expire_at: datetime | None
    """When the first of the facts behind the decision is no longer fresh."""
    build: str
    release: tuple[str, str] | None
    """The app and the digest of its rules, for an action with an effect. A newer release
    of the same app stops a worker that still has the old rules. A read has None."""
    waiver_ends_at: datetime | None
    undo_names: UndoNames
    address_undos: AddressUndos


@dataclass(frozen=True, slots=True)
class ActionRecord:
    """Everything needed to resume, replay or reconcile one action."""

    intent: ActionIntent
    delegation: SignedDelegation
    status: ActionStatus
    created_at: datetime
    updated_at: datetime
    signals: Mapping[str, float] = field(default_factory=dict)
    policy_version: str = ""
    decision_id: str = ""
    obligations: frozenset[str] = frozenset()
    """What the first decision required. A later one that requires more is stale."""
    approval_id: str | None = None
    agent_note: str = field(default="", repr=False)
    receipt: ExecutionReceipt | None = None
    reason_code: str = ""
    retention_class: str | None = None
    """How long this action and all its evidence are kept. The policy's class if one
    was given, else the store's default, fixed when the action settles."""
    redacted: bool = False
    """The content was disposed of. The intent is a blank with ids: do not compare it,
    run it or take its digest. Compare a repeat by its request and subject tags."""
    action_digest: str = ""
    """Set when redacted, because the intent can no longer produce it."""
    request_tag: str = ""
    """Keyed digest of what the agent wrote: capability, purpose and arguments, with each
    token as a token. A repeat is compared by this and never by the real values, or a
    typed guess under a used key would be told right from wrong."""
    former_tags: Mapping[str, tuple[str | None, str]] = field(
        default_factory=dict, repr=False, metadata={"omit_empty_map": True},
    )
    """The same key and request tags under each former name. No raw key is stored."""
    written_tag: str = ""
    """Keyed arguments alone, so another desk or purpose can retry the same request."""
    written: Mapping[str, Any] = field(default_factory=dict, repr=False)
    """The arguments as the agent wrote them, tokens and all. Says later which words in
    an output are the agent's own."""
    resource_tag: str = ""
    """Keyed stand-in for the resource. It survives disposal, so whoever set up a payee
    is still known as such when the payee's name is gone."""
    approvers: tuple[str, ...] = ()
    """Whose yes let it start, sorted. Only ``begin_action`` sets it, from the votes it
    counted: one may lapse and another arrive after the guard last looked."""
    released: frozenset[str] | None = None
    """The fields the rules allowed it to give out, set when it starts, and what went out
    once that is known. ``None`` on a record from before this was kept."""
    read_labels: frozenset[str] = frozenset()
    """What a model of the run had read in clear when it asked for this. Its rules look at
    that also after a wait. What the run reads later cannot be in what it wrote before."""
    clear_labels: frozenset[str] | None = None
    """Labels of what the stored answer holds in clear. The agent's model may be another
    one when the answer is asked for again. ``None`` means unknown."""
    summary: str | None = None
    touches: frozenset[Touches] | None = None
    compensation: str | None = None
    undoes: frozenset[str] = frozenset()
    """The other side of the relation, for a reader on an earlier release."""
    undo_tags: frozenset[str] = frozenset()
    """Keyed resource ids. The tags and start order survive disposal."""
    item_tags: tuple[str, ...] = ()
    """In dispatch order. A person may confirm one more than the verified count."""
    start_sequence: int = 0
    subject_tag: str | None = None
    """The exact subject reference used in the evidence chain."""
    party_tag: str | None = None
    """The tenant tag of the party key, kept after disposal."""
    quantities: Mapping[str, int] = field(default_factory=dict, repr=False)
    """Only the units needed for limits and returns survive disposal."""
    amount_disposed: bool = False
    resource_argument: str | None = None
    output_names: frozenset[str] | None = frozenset()
    """Names declared at proposal. Version seven did not keep them."""
    given_ref: str | int | None = field(default=None, repr=False)
    """The original reply id. A previous release stored all ids as text."""
    pending_fields: Mapping[str, Any] = field(default_factory=dict, repr=False)
    """Checked reply fields and why an id was unusable. Output stays on the receipt."""
    given_item: int | None = None
    """Which list item supplied the reply. A later delivery starts without an id."""
    created_tags: frozenset[str] = frozenset()
    """Reference tags and declared output tags prefixed by the output name and a colon."""
    requirement: ApprovalRequirement | None = None
    tier: RiskTier | None = None
    settlers: frozenset[str] = frozenset()
    settled_by_person: bool = False
    writes_address: bool = False
    """The effect supplied an address. Keep this after disposal, without the value."""
    checks_address: bool = False
    """This action moves money or sends labelled data."""
    can_restore_address: bool = False
    """The declaration could restore an address, even without taking one."""
    last_item_start: datetime | None = None
    """The latest dispatch after the first. The limit window still uses the first."""
    item_starts: int = 0
    """Later dispatches in this list. Two starts can have the same clock reading."""

    @property
    def party(self) -> str | None:
        """Bare stores can compare live proposals without a signer."""
        return self.party_tag or self.subject_tag or self.intent.party

    @property
    def list_start(self) -> tuple[int, datetime | None]:
        return self.item_starts, self.last_item_start

    @property
    def behind_address(self) -> frozenset[str]:
        """Everyone who requested or approved this change, even on a payment."""
        return frozenset({self.intent.principal_id, *self.approvers})

    @property
    def verification_pending(self) -> bool:
        """A recorded verdict takes precedence over an earlier timeout."""
        if self.receipt and self.receipt.verified is not None:
            return False
        if self.status is ActionStatus.UNKNOWN:
            # A failed close can leave the reason without a receipt.
            return self.reason_code == "handler_returned" and bool(
                self.pending_fields.get("lost_ref")
            )
        return self.reason_code == "not_checked" and (
            self.status is ActionStatus.UNVERIFIED or self.settled_by_person
        )

    @property
    def landed_unverified(self) -> bool:
        """Delivery is known. The result still failed a check."""
        return (
            self.status is ActionStatus.UNVERIFIED
            and self.receipt is not None and "landed" in self.receipt.notes
        )

    @property
    def accepted_by_person(self) -> bool:
        """A person said that it landed, so a run may go on. A lookup alone may not free a
        run: a check may have said no, and somebody has to look at that."""
        return self.landed_unverified and self.settled_by_person


def _same_family(one: ActionRecord, other: ActionRecord) -> bool:
    """The newer of the two carries the former names, whichever worker wrote it."""
    a, b = one.intent.capability, other.intent.capability
    return a == b or a in other.former_tags or b in one.former_tags


def _same_key(old: ActionRecord, new: ActionRecord) -> bool:
    name = old.intent.capability
    key = (new.intent.idempotency_key if name == new.intent.capability
           else new.former_tags.get(name, (None, ""))[0])
    return key is not None and key == old.intent.idempotency_key


def asked_again(source: ActionRecord, records: Iterable[ActionRecord]) -> bool:
    """Compare proposals in store order. A lapsed request has no start sequence."""
    if source.status in HOLDS_KEY:
        return False
    first = source.intent
    later = False
    for record in records:
        intent = record.intent
        if intent.action_id == first.action_id:
            later = True
        elif (later and record.status in HOLDS_KEY and intent.tenant == first.tenant
              and _same_family(source, record)):
            if _same_key(source, record) or _same_key(record, source):
                return True
            if record.party != source.party:
                continue
            if record.resource_tag != source.resource_tag:
                continue
            if source.written_tag and record.written_tag:
                if source.written_tag == record.written_tag:
                    return True
            elif record.written == source.written or record.redacted:
                return True
    return False


class Undo(StrEnum):
    NONE = "none"
    PART = "part"
    ALL = "all"
    OPEN = "open"
    UNCLEAR = "unclear"

    @property
    def description(self) -> str:
        return {
            Undo.NONE: "",
            Undo.PART: ", later undone in part",
            Undo.ALL: ", later undone",
            Undo.OPEN: ". An undo is still open",
            Undo.UNCLEAR: ". A later undo may mean this one",
        }[self]

    @property
    def refusal(self) -> str:
        problem = self.description.lstrip(",. ")
        return f"statement: {problem}: check the record and cite a current action"


@dataclass(frozen=True, slots=True)
class ActionHistory:
    """What later actions change about one outcome."""

    undo: Undo = Undo.NONE
    shared_return: bool = False
    retried: bool = False

    def check_statement(self) -> None:
        if self.retried:
            raise PolicyDenied(
                "statement: this request was made again: check the result and cite the later "
                "action",
                reason_code="wrong_outcome",
            )
        if self.undo is not Undo.NONE:
            raise PolicyDenied(self.undo.refusal, reason_code="wrong_outcome")


def delivered_items(done: int, verified: bool | None) -> int:
    """A person confirmed delivery of the next item until the verifier counted it."""
    return done if verified is True else done + 1


def _items(record: ActionRecord) -> tuple[str, ...]:
    receipt = record.receipt
    if record.output_names is not None and receipt and receipt.items_done is not None:
        if record.status is _S.PART_DONE:
            done = receipt.items_done
            if record.settled_by_person:
                done = delivered_items(done, receipt.verified)
            return record.item_tags[:done]
        if record.landed_unverified:
            # The reconciler spoke for the item after the verified prefix.
            return record.item_tags[:receipt.items_done + 1]
    return record.item_tags


class _Returns:
    """A return for a group cannot be assigned to any one payment."""

    def __init__(self, payments: list[_Effect], credit: Fraction) -> None:
        self.payments = payments
        self.credit = credit


class _Effect:
    """What is left of one action as we walk the starts in order."""

    def __init__(self, record: ActionRecord, unit: str | None = None) -> None:
        self.record = record
        self.unit = unit
        self.state = Undo.NONE
        self.remaining = set(_items(record))
        self.shared: _Returns | None = None
        self.returned = Fraction()

    @property
    def balance(self) -> Fraction:
        amount = (self.record.quantities.get(self.unit) if self.unit
                  else self.record.intent.amount)
        assert amount is not None  # Only a known amount enters a total.
        return max(Fraction(), Fraction(amount) - self.returned)

    def mark(self, state: Undo) -> None:
        if state is Undo.ALL or self.state not in (Undo.OPEN, Undo.UNCLEAR):
            self.state = state

    def identifies(self, tag: str, argument: str | None) -> bool:
        ids = self.record.created_tags
        return tag in ids or (argument is not None and f"{argument}:{tag}" in ids)

    def has_id(self, argument: str | None) -> bool:
        return any(":" not in t or (argument and t.startswith(f"{argument}:"))
                   for t in self.record.created_tags)

    def binds(self, tag: str | None) -> bool:
        if tag is None:
            return not (self.record.undo_tags or self.record.item_tags)
        return tag in self.remaining if self.record.item_tags else tag in self.record.undo_tags


class _Earlier:
    """One index of eligible originals for both statements and totals."""

    def __init__(self, undo_names: UndoNames = recorded_undo) -> None:
        self._undo_names = undo_names
        self._by_undo: dict[tuple[str, str | None, str], list[_Effect]] = {}
        self._by_name: dict[tuple[str, str | None, str], list[_Effect]] = {}

    @staticmethod
    def _key(record: ActionRecord, name: str) -> tuple[str, str | None, str]:
        intent = record.intent
        return intent.tenant, record.party, name

    def add(self, effect: _Effect) -> None:
        record = effect.record
        name = record.intent.capability
        self._by_name.setdefault(self._key(record, name), []).append(effect)
        for undo in self._undo_names(name, record.compensation):
            self._by_undo.setdefault(self._key(record, undo), []).append(effect)

    def for_undo(self, record: ActionRecord) -> list[_Effect]:
        # The undo itself can be the first record of the relation. An effect
        # named from both sides must receive the return only once.
        found = dict.fromkeys(self._by_undo.get(self._key(record, record.intent.capability), ()))
        for name in record.undoes:
            found.update(dict.fromkeys(self._by_name.get(self._key(record, name), ())))
        return list(found)


def _candidates(
    earlier: list[_Effect], undo: ActionRecord, tag: str | None, *, include_returned: bool = False,
) -> list[_Effect]:
    argument = undo.resource_argument
    if tag is not None:
        named = [e for e in earlier if e.identifies(tag, argument)]
        if any(e.record.output_names is None for e in named):
            # An old output may have been "previous". It cannot take priority
            # over another possible match.
            for effect in earlier:
                if effect.state is not Undo.ALL and (effect in named or effect.binds(tag)):
                    effect.mark(Undo.UNCLEAR)
            return []
        # Even a repeated cancellation names the same action. Never spend it on another.
        if named:
            return [e for e in named if include_returned or e.state is not Undo.ALL]
    matches = []
    for effect in earlier:
        if not include_returned and effect.state is Undo.ALL:
            continue
        record = effect.record
        bound = effect.binds(tag)
        if tag is None or record.item_tags or (
            record.undo_tags and record.resource_argument == argument
            and record.output_names is not None
        ):
            if bound:
                matches.append(effect)
        elif record.output_names is None:
            effect.mark(Undo.UNCLEAR)
        elif not effect.has_id(argument):
            # A differently named resource can stand in only by equality,
            # and only when no output of that name was promised.
            if bound and argument not in record.output_names:
                matches.append(effect)
            else:
                effect.mark(Undo.UNCLEAR)
    return matches


def _apply(earlier: list[_Effect], undo: ActionRecord, tag: str | None, pending: bool) -> None:
    matches = _candidates(earlier, undo, tag)
    if undo.intent.amount is not None:
        matches = [e for e in matches if e.record.intent.currency in (None, undo.intent.currency)]
    if not matches:
        return
    if pending:
        for effect in matches:
            effect.mark(Undo.OPEN)
        return
    records = [undo, *(e.record for e in matches)]
    if any(r.amount_disposed or (r.output_names is None and r.status is _S.PART_DONE)
           for r in records):
        for effect in matches:
            effect.mark(Undo.UNCLEAR)
        return
    if undo.intent.amount is not None and all(e.record.intent.amount is not None for e in matches):
        _credit(matches, Fraction(undo.intent.amount))
        return
    if len(undo.quantities) == 1 and all(e.record.intent.amount is None for e in matches):
        unit, value = next(iter(undo.quantities.items()))
        if all(unit in e.record.quantities for e in matches):
            for effect in matches:
                effect.unit = unit
            _credit(matches, Fraction(value))
            return
    # One return ends every loan of the same tool. A person alone cannot tell
    # two bookings apart, nor can a duplicated reference.
    shared = len(matches) > 1 and (
        tag is None or any(e.record.intent.amount is not None or not e.binds(tag) for e in matches)
    )
    for effect in matches:
        if shared:
            effect.mark(Undo.UNCLEAR)
        else:
            if tag is not None:
                effect.remaining.discard(tag)
            effect.mark(Undo.PART if effect.remaining else Undo.ALL)


def _credit(matches: list[_Effect], amount: Fraction) -> None:
    if len(matches) == 1:
        payment = matches[0]
        payment.returned += amount
        payment.mark(Undo.PART if payment.balance else Undo.ALL)
        group = payment.shared
        if group is None:
            return
    else:
        groups = {e.shared for e in matches if e.shared is not None}
        group = _Returns(matches, amount + sum(g.credit for g in groups))
        for payment in matches:
            payment.shared = group
            payment.mark(Undo.PART)
    if group.credit >= sum(e.balance for e in group.payments):
        for payment in group.payments:
            payment.mark(Undo.ALL)


def _outstanding(payments: set[_Effect], *, available: bool = False) -> Fraction:
    """A shared return can only free room that certainly belongs to this window."""
    balance = sum((e.balance for e in payments), Fraction())
    for group in {e.shared for e in payments if e.shared}:
        outside = sum(e.balance for e in group.payments if e not in payments)
        inside = sum(e.balance for e in group.payments if e in payments)
        # When asked how much we can return, assume this group already got its share.
        credit = group.credit if available else max(Fraction(), group.credit - outside)
        balance -= min(inside, credit)
    return balance


def _check_return(
    check: LimitCheck, matches: list[_Effect], pending: list[tuple[set[_Effect], Fraction]],
) -> None:
    # A lookup can confirm delivery even if the verifier rejected the result.
    paid = {e for e in matches if (
        e.record.status is _S.SUCCEEDED or e.record.landed_unverified
    )}
    left = _outstanding(paid, available=True)
    left -= sum(amount for group, amount in pending if group & paid)
    if check.amount is None or check.amount > left:
        raise LimitReached(
            f"return: exceeds what is outstanding: check earlier returns and "
            f"reduce the {check.limit.of or 'amount'}"
        )


def _exact(balance: Fraction) -> Decimal:
    with localcontext() as context:
        # At most 64 places on either side, plus the digits of a row count.
        context.prec = 160
        context.rounding = ROUND_CEILING
        return Decimal(balance.numerator) / Decimal(balance.denominator)


def net_total(
    records: Iterable[ActionRecord], counted: set[str], proposal: ActionRecord | None,
    check: LimitCheck, undo_names: UndoNames = recorded_undo, *,
    plain: Iterable[tuple[str, Decimal | int]] = (),
) -> Decimal:
    """Match returns before applying the window. Never spend an old return twice.

    In a reciprocal pair the first payment on the record sets the direction. A
    return is not itself another payment against which to draw a second return.
    Plain amounts are counted rows with no possible return in their history.
    """
    earlier = _Earlier(undo_names)
    payments: set[_Effect] = set()
    pending: list[tuple[set[_Effect], Fraction]] = []
    unit = check.limit.of
    ordered = sorted(records, key=lambda r: r.start_sequence)
    if proposal:
        ordered.append(proposal)
    for record in ordered:
        intent = record.intent
        tag = next(iter(record.undo_tags), None)
        matches = _candidates(earlier.for_undo(record), record, tag, include_returned=True)
        if record is proposal:
            if matches or check.return_only:
                _check_return(check, matches, pending)
                # A ceiling declared on the return itself still adds up its own calls.
                names = {intent.capability, *record.former_tags}
                own = sum((Fraction(v) for name, v in plain if name in names), Fraction())
                return _exact(sum((
                    Fraction(v) for r in ordered
                    if r.intent.action_id in counted and r.intent.capability in names
                    and (v := r.quantities.get(unit) if unit else r.intent.amount) is not None
                ), own))
            break
        value = record.quantities.get(unit) if unit else intent.amount
        if value is None or value < 0:
            continue
        if matches:
            if record.status is _S.SUCCEEDED and record.receipt and record.receipt.verified:
                live = [e for e in matches if e.state is not Undo.ALL]
                if live:
                    _credit(live, Fraction(value))
            else:
                pending.append((set(matches), Fraction(value)))
            continue
        effect = _Effect(record, unit)
        earlier.add(effect)
        if intent.action_id in counted:
            payments.add(effect)
    return _exact(sum((Fraction(v) for _, v in plain if v >= 0), _outstanding(payments)))


class UndoHistory:
    """The five answers by action id. Shared amounts need different wording."""

    def __init__(self, effects: Mapping[str, _Effect]) -> None:
        self._states = {key: effect.state for key, effect in effects.items()}
        self.shared = frozenset(
            key for key, effect in effects.items()
            if effect.state is Undo.PART and effect.shared is not None
        )

    def __getitem__(self, action_id: str) -> Undo:
        return self._states[action_id]


def undo_states(
    records: Iterable[ActionRecord], undo_names: UndoNames = recorded_undo,
) -> UndoHistory:
    """Read starts, never proposals or confirmations. An undo can itself be undone."""
    return UndoHistory({e.record.intent.action_id: e for e in _walk_undos(records, undo_names)})


def _walk_undos(records: Iterable[ActionRecord], undo_names: UndoNames) -> Iterator[_Effect]:
    """Apply each return to the earlier effects in start order."""
    earlier = _Earlier(undo_names)
    for record in sorted(records, key=lambda r: r.start_sequence):
        effect = _Effect(record)
        if not record.start_sequence or record.status not in COUNTS_TOWARD_LIMITS:
            yield effect
            continue
        if sources := earlier.for_undo(record):
            # A person can close a list whose check said no. That undo is still in doubt.
            rejected = record.receipt is not None and record.receipt.verified is False
            pending = (rejected and record.settled_by_person) or (
                record.status in OPEN_OUTCOMES and (rejected or not record.landed_unverified)
            )
            items = _items(record)
            for tag in items or record.undo_tags or (None,):
                # A refused check concerns only the last delivered item.
                checked = items and record.settled_by_person and tag != items[-1]
                _apply(sources, record, tag, pending and not checked)
        earlier.add(effect)
        yield effect


@dataclass(frozen=True, slots=True)
class ActionSummary:
    """One line about an action, without its content. Cheap to read for many of them."""

    action_id: str
    run_id: str
    tenant: str
    capability: str
    capability_version: str
    status: ActionStatus
    since: datetime
    """When it came into this state. Its age is the time from here."""


@dataclass(frozen=True, slots=True)
class ChainHead:
    """Where the evidence chain ends right now."""

    sequence: int
    event_hash: str | None


@runtime_checkable
class Store(Protocol):
    """Durable state for the guard, approvals, evidence and runs."""

    @property
    def durable(self) -> bool:
        """Whether state survives a restart. A production profile requires it."""
        ...

    # -- actions --------------------------------------------------------------

    def create_action(self, record: ActionRecord, events: Sequence[EventDraft]) -> None:
        """Store a new action and spend its delegation's nonce, atomically.

        ``events`` holds its own ``tool.action_proposed``, or ``ContractViolation`` is raised.

        Raises ``ReplayDetected`` if the nonce was used, so one narrowed envelope
        can only ever propose one action. Raises ``ContractViolation`` if the
        idempotency key is held by another live action of the same principal.
        """
        ...

    def action(self, action_id: str) -> ActionRecord:
        """Fetch one action, raising ``ContractViolation`` if it does not exist."""
        ...

    def action_by_key(
        self, *, tenant: str, capability: str, principal_id: str, key: str
    ) -> ActionRecord | None:
        """The action currently holding an idempotency key, if any.

        A key belongs to one principal. Otherwise one person could sit on the key
        another is about to use, and block their payment.
        """
        ...

    def actions(
        self,
        *,
        status: ActionStatus | None = None,
        tenant: str | None = None,
        resource: str | None = None,
        run_id: str | None = None,
        subject: str | None = None,
    ) -> tuple[ActionRecord, ...]:
        """Actions, oldest first. Used for recovery and separation of duties."""
        ...

    def action_history(
        self, source: ActionRecord, undo_names: UndoNames = recorded_undo,
    ) -> ActionHistory:
        """Find related starts or later retries. Check again in the starting transaction."""
        ...

    def check_payment(self, intent: ActionIntent) -> None:
        """Refuse a payment that could repeat one still in doubt."""
        ...

    def overview(self, statuses: Collection[ActionStatus]) -> tuple[ActionSummary, ...]:
        """Actions in any of these states, the longest in its state first.

        For watching and for finding what is stuck. It does not load what the actions hold.
        """
        ...

    def alone(self) -> bool:
        """Whether nobody else has this data open now: no other process, and no other store
        object in this one. ``False`` when the store cannot tell.

        ``TransactionGuard.recover`` asks this, because it may only touch what a process left
        behind that is gone. A wrong ``True`` lets it call a running payment unknown.
        """
        ...

    def move_action(
        self,
        action_id: str,
        *,
        expected: ActionStatus,
        to: ActionStatus,
        events: Sequence[EventDraft],
        approval: ApprovalItem | None = None,
        **changes: Any,
    ) -> ActionRecord:
        """Compare-and-set one legal transition, with its events, all in one transaction.

        ``events`` holds the one event that ``TOLD_BY`` names for this move and no other of
        ``TELLS_STATE``. Every event is about this action, its run and its tenant, and a
        ``tool.action_reconciled`` agrees with ``to``. A landed call with ``verified=False``
        stays unverified. For a list, the store adds ``items_done`` and ``items`` from the
        receipt, or zero and the list size if nothing landed. Refuse any mismatch with
        ``ContractViolation``.

        ``approval`` is the question that is put to people. A move to ``WAITING`` opens it, and
        no other move takes one. So no question is open without its action waiting for it, and
        no action waits for a question that nobody was asked. The event names it.
        Recheck the packet in this transaction. A declared emergency lifts only
        the limit of three noes in a day.
        After the first no that day, allow one unanswered request per run and per
        principal in the same scope. An unanswered request does not count as a no.

        A move to ``STARTED`` is refused with ``ContractViolation``. Only ``begin_action``
        starts an action, because only that one checks everything again.

        ``retention_class=`` is one of the ``changes``, here and in ``begin_action``.
        Give the policy's class as soon as it is known. An action that settles without
        one gets the default.
        """
        ...

    def begin_action(
        self,
        action_id: str,
        *,
        expected: ActionStatus,
        approval_id: str | None,
        conditions: StartConditions,
        event: EventDraft,
        **changes: Any,
    ) -> ActionRecord:
        """The commit point. In one transaction: read again everything that can change
        after the decision, spend the approval, move to ``STARTED`` and append ``event``.

        Read again are: the status, the end of the run, the switches, the votes and the
        time they are good for, separation of duties, the limits, and when the envelope,
        the facts and the credential run out. Whatever was recorded before this
        transaction counts, and whatever comes after it is too late. Something that is on
        file by the time ``conditions.clock`` is read was recorded before. Every end counts
        from its exact moment, and ``updated_at`` becomes the time the clock gave.
        ``approvers`` becomes everyone whose yes was good at that time.
        Save the start sequence in ``start_sequence``. Keep both proposal tags.
        Check for a later undo of the action a statement cites.
        For money, check for open outcomes in the same tenant and currency on the same
        resource. Without a resource, compare the subject and amount. A landed but
        unverified payment counts toward limits but no longer holds up another payment.

        Raises the refusal that fits, and then changes nothing:

        * ``ReplayDetected``: the action is no longer in ``expected``, or the approval is
          spent. This is what the loser of a race hears;
        * ``ContractViolation``: the approval it waits for is not given, or is a review after
          the fact; a limit check does not describe this action or has a negative amount;
          ``event`` is not its own ``tool.action_started``;
        * ``DigestMismatch``: the approval is for another action, or is another one than the
          action waits for;
        * ``PolicyDenied`` with ``reason_code`` ``run_ended``, ``kill_switch``,
          ``outcome_open``, ``wrong_outcome``, ``stale_code``, ``waiver_ended``,
          ``separation_of_duties``, ``approval_denied`` or
          ``approval_expired``. The guard closes the action by this code;
        * ``ApprovalRequired``: too few votes are good now;
        * ``DelegationExpired``, if no approval carries the envelope forward,
          ``FactUnavailable``, ``CredentialUnavailable`` and ``LimitReached``.

        A limit counts every action in ``COUNTS_TOWARD_LIMITS`` that started inside the
        window or later, because another machine's clock may run ahead. Its amounts are
        exact and in one currency. Its number is over all currencies. An id counts whether
        it is written in capitals or not. Use ``resource_key`` here and in
        ``people_behind``. Only money actions add to shared payment totals. Store each
        checked integer with the start. Subtract verified returns from money and unit
        totals, never from counts. Check the outstanding balance before a return.
        """
        ...

    def start_item(self, action_id: str, at: datetime) -> None:
        """Record every later item start. An older worker may still add a restoration link."""
        ...

    def address_links(self, tenants: frozenset[str] | None = None) -> tuple[AddressLinks, ...]:
        """Counted links by tenant. None asks for all tenants, kept separate."""
        ...

    def address_warnings(
        self, action_id: str, now: datetime, address_undos: AddressUndos,
    ) -> tuple[tuple[ActionRecord, datetime], ...]:
        """Recent writes and possible restorations, newest first."""
        ...

    def people_behind(self, action_id: str, capabilities: frozenset[str]) -> frozenset[str]:
        """Everyone who asked for or approved one of ``capabilities`` on this action's
        resource, also when that was disposed of since. Not those whose action was refused
        or did not happen."""
        ...

    # -- approvals ------------------------------------------------------------

    def save_review(self, item: ApprovalItem, event: EventDraft) -> None:
        """Open one review after the fact, with its ``human.emergency_review_opened``.

        Refused for any other item: an approval is opened by the move to ``WAITING``. Also
        refused when the action was called off before it started."""
        ...

    def approval(self, approval_id: str) -> tuple[ApprovalItem, tuple[Vote, ...], bool]:
        """An item, every vote cast on it, and whether it has been spent.

        The packet comes back in clear and nothing is recorded, because the guard reads
        it for its own work. To show it to a person use ``HumanDecisionService.look``,
        which records who looked and why. ``approvals`` is the same in this.
        """
        ...

    def refusal(self, intent: ActionIntent, request_tag: str) -> ActionRecord | None:
        """The action a person refused in this run under this key or for this request."""
        ...

    def denials(self, intent: ActionIntent) -> tuple[tuple[ActionRecord, Vote], ...]:
        """Refused requests, including those whose reasons were disposed of.

        Leave out reviews after the fact. Those actions already ran.
        Match tenant, capability, subject and resource by keyed references. Compare resources
        as for limits. With neither binding, match principal and arguments instead.
        """
        ...

    def verify_settled(
        self, record: ActionRecord, verified: bool | None, event: EventDraft, **reply: Any,
    ) -> None:
        """Keep a pending reply or close a list check. Only a yes advances the count.

        A list reply must name the pending index in the current receipt's items_done.
        Save released fields and any disclosure events with the reply.
        """
        ...

    def settle_action(
        self, record: ActionRecord, event: EventDraft, receipt: ExecutionReceipt, quorum: int
    ) -> None:
        """Count distinct people and record a final answer in the same transaction."""
        ...

    def add_vote(
        self, vote: Vote, event: EventDraft, *, cast_before: int | None = None
    ) -> None:
        """Record one vote and its event. One standing vote per person per item.

        A denial closes the waiting action with its policy event in this transaction.
        The event is a ``human.vote_cast`` by this person, with this item and this outcome.

        Refused while an earlier vote of the same person ``stands`` at the new one's
        ``decided_at``, read in this transaction. A no takes back a yes that stands, and is
        accepted. ``Vote.bars`` answers both. A lapsed yes stays on file next to the
        one that renews it, and ``approval`` returns both, in the order they were cast.

        An item closes with its action. Once that is neither proposed nor waiting, a
        vote is refused. A review after the fact stays open until it is answered, and then
        any further vote is refused with ``ContractViolation``. Read that in the same
        transaction too, or a late no could turn an answer around. A review whose action
        was called off before it started closes with it: nothing ran.

        ``cast_before`` is how many votes the caller found of this person on this item. If
        there are more by now, the vote is refused with ``ReplayDetected``. Whoever opened the
        packet once would otherwise vote twice when both come at the same moment.
        """
        ...

    def approvals(self, *, queue: str | None = None) -> tuple[ApprovalItem, ...]:
        """Items somebody can still decide, oldest first. Not those closed with their
        action, which for a review after the fact means: refused or stale, so never started."""
        ...

    # -- evidence -------------------------------------------------------------

    def append(
        self, event: EventDraft, *,
        given_ref: str | int | None = None, given_item: int | None = None,
    ) -> EvidenceEvent:
        """Append one event to the chain. Save an item reply in the same transaction,
        on the action only. The open event must never contain the id.
        Return the original link on a retry of the same item progress. Refuse a
        different event or reply for that action and index.

        Refuse an app event or a new delegation to a helper after the run has ended.
        Check in the transaction that writes the event.

        A ``platform.started`` event is refused with ``ContractViolation`` when one of its
        policy packs is on record with the same label and another digest, or when an
        earlier start had another ``tag_key_check``. Checked in the
        same transaction, so of two processes that start at once only one can win.

        An event type in ``evidence.events.STORE_ONLY`` is refused with
        ``ContractViolation``, so nobody can write down a start that did not happen. The same
        goes for ``ONLY_WITH_ITS_CHANGE``: such an event alone would tell of a success, a vote
        or an outcome that no table knows.
        """
        ...

    def events(
        self,
        *,
        run_id: str | None = None,
        subject_ref: str | None = None,
        after: int | None = None,
        limit: int | None = None,
    ) -> tuple[EvidenceEvent, ...]:
        """Read events in chain order.

        ``after`` is the sequence of the last event the caller has: only later ones come back,
        and older ones are not read. ``limit`` is the most to return, at least one. Whoever
        asks again with the last sequence they got sees each event once and in order, also
        while others write. An empty answer means: nothing more yet.
        """
        ...

    def head(self) -> ChainHead:
        """The current end of the chain."""
        ...

    def verify(self) -> None:
        """Recompute the chain, raising ``EvidenceChainBroken`` if it does not hold."""
        ...

    def protected(self, ref: str, *, reader: Principal, reason: str) -> Mapping[str, Any]:
        """Read restricted detail of the reader's own tenant. The read is itself recorded.

        Another tenant's detail is refused with ``ContractViolation``, and an event of the
        tenant it belongs to says who tried. Events about no
        tenant, such as an envelope that was not authentic, belong to the tenant
        ``platform``: only whoever runs the platform signs in under that name.
        """
        ...

    def dispose(self, *, before: datetime, retention_class: str, authority: str) -> int:
        """Remove what was kept under ``retention_class`` and settled before ``before``.

        That is protected evidence, and the content of settled actions with their
        approvals, votes and run checkpoints. The chain links and the ids stay, so
        disposal is visible and the chain still verifies. Skips anything on hold,
        anything not settled, and an emergency whose review is not answered: by one no, or
        by as many people as it needs. A run that ended keeps ``{"status": ...}`` as its
        checkpoint for good, so that nobody can start it again. A person can settle
        delivery even when the result stays unverified. Keep the tags, noes and amounts
        needed for repeats, limits and undo. Reuse proposal tags. If a required tag
        cannot be made, refuse disposal during a limit window or the 72 hour warning.
        With a schedule, refuse a cutoff inside the shortest
        time of the class, and any class that has none.
        Returns how many things were removed.
        """
        ...

    def use_default_retention(
        self,
        class_id: str,
        *,
        days: Mapping[str, int | None] | None = None,
        start: EventDraft | Callable[[datetime], EventDraft] | None = None,
        shares_with: frozenset[str] = frozenset(),
        build: str = "",
        tenants: frozenset[str] | None = None,
        tag: Callable[[str, str], str] | None = None,
    ) -> None:
        """Set the class for events and actions that no rule gave one.

        ``days`` gives the shortest time of every class, and ``None`` for one that nobody
        decided. ``dispose`` holds to it. Classes that are left out stay as they were.
        The platform supplies the signer's ``tag`` function for review and limit lookups.
        Keep the key outside the database.

        ``start`` is a ``platform.started`` draft or a function that makes one. Call it
        inside the transaction with the UTC time the event will carry, so waivers
        are listed for the right day. Check the draft as in ``append``, stamp its app and
        environment with ``shares_with``, and set ``waiting_under_other_build`` to the
        number of waiting actions from other builds, or None if ``build`` is unknown.
        Stamp, count, event and retention must commit in one transaction or all roll back.
        """
        ...

    def set_hold(
        self,
        *,
        hold_id: str,
        active: bool,
        authority: str,
        run_id: str | None = None,
        subject_ref: str | None = None,
    ) -> None:
        """Place or lift a legal hold on one run, or on one person. Each is an event.

        Holds add up: what two of them cover stays until both are lifted.

        A hold on a person covers every run that has an event about them, including
        runs that start later.
        """
        ...

    # -- runs and switches ----------------------------------------------------

    def save_run(self, run_id: str, state: Mapping[str, Any]) -> None:
        """Checkpoint a run as canonical JSON.

        A run that has ended stays ended. Once the stored ``status`` is one of
        ``ENDED_RUNS``, any later save raises ``ContractViolation``, checked in the same
        transaction, so a process that did not hear about the end cannot undo it.
        """
        ...

    def marks_since(
        self, tenant: str, principal_id: str, subject: str | None, since: datetime
    ) -> tuple[frozenset[str], DataClass]:
        """Marks read since this time, including reads in runs that have ended.

        ``subject`` is the keyed ``events.subject_ref`` of the person, made with the signer of
        the platform that asks. ``None`` on either side matches all.
        """
        ...

    def stamp(self, app: str, environment: str, shares_with: frozenset[str]) -> None:
        """Record or check which application and environment own the store."""
        ...

    def swap_run(
        self,
        run_id: str,
        state: Mapping[str, Any],
        *,
        was: Mapping[str, Any] | None,
        event: EventDraft | None = None,
        alive: str | None = None,
    ) -> bool:
        """``save_run``, but only if the stored checkpoint still equals ``was``, checked in
        the same transaction. ``None`` means that there is none yet.

        ``False`` means that somebody else saved first, and nothing was changed: load it
        again. Two servers that count one budget need this, or each would write its own
        number over the other's. Raises for an ended run, as ``save_run`` does.

        If ``alive`` names an ended run, raises PolicyDenied with reason run_ended.

        ``event`` is appended in the same transaction, and only if the swap is made. The end
        of a run goes with its event in this way, so there is one end and it has one reason.
        For a human run.failed event, also compare the protected actions map with the
        run's action ids and statuses in this transaction. Return False on a change.
        """
        ...

    def load_run(self, run_id: str) -> Mapping[str, Any] | None:
        """Load the last checkpoint."""
        ...

    def add_run_labels(self, run_id: str, labels: frozenset[str]) -> frozenset[str]:
        """Add labels this run has seen in clear, and return all of them. Only grows."""
        ...

    def raise_run_class(
        self, run_id: str, data_class: DataClass = DataClass.PUBLIC
    ) -> DataClass:
        """Note the class of a document without a label that this run has read, and return the
        highest one so far. It never goes down, and ``PUBLIC`` only asks. A model that may
        not see this class gets nothing more from the run, in any process."""
        ...

    def set_switch(self, scope: str, *, off: bool, by: str, reason: str) -> None:
        """Turn off ``all``, ``tenant:x``, ``domain:x``, ``capability:x`` or ``model:x``.

        Any other scope is refused with ``ContractViolation``: a typo would stop nothing.
        The change is an event with ``by`` as its actor. An open field holds no spaces, so
        the event writes the scope as in a web address: ``tenant:North West`` is
        ``tenant:North%20West``. Two scopes never read the same there.
        """
        ...

    def switched_off(self, scopes: Sequence[str]) -> str | None:
        """The first of ``scopes`` that is switched off, if any."""
        ...

    def spend(
        self, checks: Sequence[LimitCheck], *, now: datetime,
        undo_names: UndoNames = recorded_undo,
    ) -> Mapping[str, tuple[Decimal, int]]:
        """Current totals for each check's key, for simulation and dashboards."""
        ...

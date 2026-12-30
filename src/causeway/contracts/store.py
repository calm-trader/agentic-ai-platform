"""One store, because one decision must commit once.

Creating the proposal spends the delegation nonce and takes its key.
At start, ``begin_action`` checks limits, spends any required approval
and records the start together.

It also writes ``tool.action_started`` in that same transaction, *before* the
handler runs. If the process dies during the effect, the reopened store shows an
action that started and never finished, which is the truth.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_CEILING, Decimal, localcontext
from enum import StrEnum
from fractions import Fraction
from typing import Any, Protocol, runtime_checkable

from ..canonical import canonical_json, utc
from ..errors import LimitReached, PolicyDenied, ValidationFailed
from ..life import action as life
from ..life import custody as care
from ..life.action import COUNTS_TOWARD_LIMITS as COUNTS_TOWARD_LIMITS
from ..life.action import HOLDS_KEY as HOLDS_KEY
from ..life.action import ONLY_WITH_ITS_CHANGE as ONLY_WITH_ITS_CHANGE
from ..life.action import OPEN_OUTCOMES as OPEN_OUTCOMES
from ..life.action import SETTLED as SETTLED
from ..life.action import TELLS_STATE as TELLS_STATE
from ..life.action import ActionStatus as ActionStatus
from ..life.action import outcome as outcome
from .action import ActionIntent, ExecutionReceipt, ResultClass, When
from .delegation import SignedDelegation
from .evidence import EventDomain, EvidenceEvent
from .human import ApprovalItem, ApprovalRequirement, Vote
from .identity import DataClass, Principal, RequestKey, same_subject
from .limits import LimitCheck
from .operations import Premise, Quote
from .policy import BoardAdvice
from .risk import RiskTier, Touches

# Carry the caller through model fallback and note reads to the store.
Admission = tuple[SignedDelegation, tuple[str, str] | None]


def model_day(person: str, day: date) -> str:
    """The daily account shared by every run of this person."""
    return f"{person}/{day}/day"


@dataclass(frozen=True, slots=True)
class ModelReservation:
    """Terms checked at selection. The store rechecks the UTC day and caller at charge."""

    admission: Admission | None
    day: date
    labels: frozenset[str]
    personal: bool
    cleared: frozenset[str]
    classes: frozenset[DataClass]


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
ReviewCheck = Callable[[ApprovalItem, tuple[Vote, ...]], bool]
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
    it. A statement about a record or page must include its premise."""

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
    """The worker's app and rules digest. Only a standalone store has no release."""
    waiver_ends_at: datetime | None
    undo_names: UndoNames
    address_undos: AddressUndos
    premise: Premise | Quote | None = None
    rendering_tag: str | None = None
    rendering: str | None = field(default=None, repr=False)
    caller_until: datetime | None = None
    caller: SignedDelegation | None = None
    facts_through: datetime | None = None
    check_time: Callable[..., None] | None = None
    """Raises when the run has used up its working time. Called with ``save=False``."""


@dataclass(frozen=True, slots=True)
class ActionRecord:
    """Everything needed to resume, replay or reconcile one action."""

    intent: ActionIntent
    delegation: SignedDelegation
    created_at: datetime
    updated_at: datetime
    facts: life.State = life.PROPOSAL
    signals: Mapping[str, float] = field(default_factory=dict)
    board: BoardAdvice | None = None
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
    case_content: str = ""
    """Keyed arguments and shown text for a vote on this part, even after disposal."""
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
    """Fields reported by the sender, or returned to the reader. None means unknown."""
    permitted: frozenset[str] | None = None
    """The original release ceiling, even when the reply returned fewer fields."""
    rendering: str | None = field(default=None, repr=False)
    started_at: datetime | None = None
    lookup_required: bool = False
    verifier_required: bool = False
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
    return_of: str | None = None
    """The action id on the original receipt. Like our own id it survives disposal."""
    undo_tags: frozenset[str] = frozenset()
    """Keyed resource ids. The tags and start order survive disposal."""
    start_sequence: int = 0
    subject_tag: str | None = None
    """Supply the exact evidence reference for a named subject. It survives disposal."""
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
    created_tags: frozenset[str] = frozenset()
    """Reference tags and declared output tags prefixed by the output name and a colon."""
    requirement: ApprovalRequirement | None = None
    tier: RiskTier | None = None
    checking: datetime | None = None
    """When a worker claimed this delivery for a lookup. ``None`` when nobody is checking."""
    settlers: frozenset[str] = frozenset()
    writes_address: bool = False
    """The effect supplied an address. Keep this after disposal, without the value."""
    checks_address: bool = False
    """This action moves money or sends labelled data."""
    can_restore_address: bool = False
    """The declaration could restore an address, even without taking one."""
    revision: int = 0
    switches: tuple[str, ...] = ()
    release: tuple[str, str] | None = None

    outbound: frozenset[str] | None = None
    """Approved sending fields when they differ from what the handler may fetch."""

    def make_receipt(
        self, result: ResultClass, verified: bool | None,
    ) -> ExecutionReceipt:
        return life.make_receipt(self, result, verified)

    @property
    def status(self) -> ActionStatus:
        return self.facts.status

    @property
    def delivery(self) -> bool | None:
        return self.facts.delivery

    @property
    def lookup_abandoned(self) -> bool:
        return self.facts.abandoned

    @property
    def redacted(self) -> bool:
        return self.facts.erased

    @property
    def settled_by_person(self) -> bool:
        return self.facts.settled

    @property
    def party(self) -> str | None:
        """Bare stores can compare live proposals without a signer."""
        return self.party_tag or self.subject_tag or self.intent.party


    @property
    def behind_address(self) -> frozenset[str]:
        """Everyone who requested or approved this change, even on a payment."""
        return frozenset({self.intent.principal_id, *self.approvers})

    @property
    def verification_pending(self) -> bool:
        return life.verification_pending(self)

    @property
    def unanswered_delivery(self) -> str | None:
        return life.warning(self.facts)

    @property
    def landed_unverified(self) -> bool:
        """Delivery is known. Verification may be pending or may have failed."""
        return life.landed_unverified(self)

    @property
    def payment(self) -> bool:
        """Without a declaration, count the amount and check open payments."""
        return self.touches is None or Touches.MONEY in self.touches

    @property
    def accepted_by_person(self) -> bool:
        return life.accepted_by_person(self)


def statement_tag(tag: Callable[[str, str], str], text: str) -> str:
    return tag("subject", canonical_json(["statement", text]))


def check_source(record: ActionRecord, required: When, now: datetime) -> None:
    """Apply the same outcome and age rules at rendering and start."""
    if outcome(record) is not required:
        raise PolicyDenied(
            "statement: wrong outcome: choose words that match the recorded result",
            reason_code="wrong_outcome",
        )
    receipt = life.source_receipt(record)
    if receipt and not receipt.risk_tier.has_side_effect and (
        receipt.executed_at is None or utc(now) - utc(receipt.executed_at) > timedelta(minutes=5)
    ):
        raise PolicyDenied(
            "statement: read older than five minutes: read the record again",
            reason_code="stale_source",
        )


def _same_family(one: ActionRecord, other: ActionRecord) -> bool:
    """The newer of the two carries the former names, whichever worker wrote it."""
    a, b = one.intent.capability, other.intent.capability
    return a == b or a in other.former_tags or b in one.former_tags


def _same_key(old: ActionRecord, new: ActionRecord) -> bool:
    name = old.intent.capability
    keys = RequestKey(key_tag=new.intent.idempotency_key, written_tag=new.written_tag,
                      request_tag=new.request_tag, former_tags=new.former_tags)
    key = keys.for_name(new.intent.capability, name)[0]
    return key is not None and key == old.intent.idempotency_key


def asked_again(source: ActionRecord, records: Iterable[ActionRecord]) -> bool:
    """Compare proposals in store order. A lapsed request has no start sequence."""
    if life.account(source) != "release":
        return False
    first = source.intent
    later = False
    for record in records:
        intent = record.intent
        if intent.action_id == first.action_id:
            later = True
        elif (later and life.account(record) != "release" and intent.tenant == first.tenant
              and _same_family(source, record) and record.subject_tag == source.subject_tag
              and (source.subject_tag or same_subject(intent.subject, first.subject))):
            if _same_key(source, record) or _same_key(record, source):
                return True
            if record.party != source.party or record.resource_tag != source.resource_tag:
                continue
            if source.written_tag and record.written_tag:
                if source.written_tag == record.written_tag:
                    return True
            elif record.written == source.written or life.erased(record):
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


UNANSWERED_DELIVERY = "1 delivered, verification unanswered"


def _measures(record: ActionRecord) -> dict[str | None, Fraction]:
    """None is the amount in the payment's currency. Named units stay distinct."""
    intent = record.intent
    result: dict[str | None, Fraction] = {}
    for unit in (None, *record.quantities):
        value = record.quantities.get(unit) if unit else intent.amount
        if value is not None and value >= 0:
            result[unit] = Fraction(value)
    return result


class _Effect:
    """What is left of one action as we walk the starts in order."""

    def __init__(self, record: ActionRecord) -> None:
        self.record = record
        self.state = Undo.NONE
        self.left = _measures(record)
        self.reserved: dict[str | None, Fraction] = {}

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
            return not self.record.undo_tags
        return tag in self.record.undo_tags


class _Earlier:
    """One index of eligible originals for both statements and totals."""

    def __init__(self, undo_names: UndoNames = recorded_undo) -> None:
        self._undo_names = undo_names
        self._by_undo: dict[tuple[str, str | None, str], dict[str, _Effect]] = {}
        self._by_name: dict[tuple[str, str | None, str], dict[str, _Effect]] = {}

    @staticmethod
    def _key(record: ActionRecord, name: str) -> tuple[str, str | None, str]:
        intent = record.intent
        return intent.tenant, record.party, name

    def add(self, effect: _Effect) -> None:
        record = effect.record
        name = record.intent.capability
        key = record.intent.action_id
        self._by_name.setdefault(self._key(record, name), {})[key] = effect
        for undo in self._undo_names(name, record.compensation):
            self._by_undo.setdefault(self._key(record, undo), {})[key] = effect

    def _sources(self, undo: ActionRecord) -> Iterator[dict[str, _Effect]]:
        # Either release can name the relation. Both indexes use the same action ids.
        yield self._by_undo.get(self._key(undo, undo.intent.capability), {})
        for name in undo.undoes:
            yield self._by_name.get(self._key(undo, name), {})

    def payment(self, undo: ActionRecord, *, proposing: bool = False) -> _Effect | None:
        """Only the named original, even when several payments have the same payee."""
        assert undo.return_of is not None
        for source in self._sources(undo):
            if payment := source.get(undo.return_of):
                record = payment.record
                if record.intent.currency != undo.intent.currency:
                    continue
                if proposing and life.balance(record, returning=True) != "apply":
                    raise ValidationFailed(
                        "return: payment outcome unknown: settle the payment first"
                    )
                if record.undo_tags == undo.undo_tags or any(
                    payment.identifies(tag, undo.resource_argument) for tag in undo.undo_tags
                ):
                    return payment
                if proposing:
                    raise ValidationFailed(
                        "return: the payment is for another record: "
                        "bind the same record or its payment reference"
                    )
        return None

    def for_undo(self, record: ActionRecord) -> list[_Effect]:
        found: dict[str, _Effect] = {}
        for source in self._sources(record):
            found.update(source)
        return list(found.values())


def _candidates(
    earlier: list[_Effect], undo: ActionRecord, tag: str | None,
) -> list[_Effect]:
    if undo.intent.currency is not None:
        earlier = [e for e in earlier if e.record.intent.currency in (None, undo.intent.currency)]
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
            return [e for e in named if e.state is not Undo.ALL]
    matches = []
    for effect in earlier:
        if effect.state is Undo.ALL:
            continue
        record = effect.record
        bound = effect.binds(tag)
        if tag is None or (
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


def _cancel(earlier: list[_Effect], undo: ActionRecord, tag: str | None, pending: bool) -> None:
    matches = _candidates(earlier, undo, tag)
    if pending:
        for payment in matches:
            payment.mark(Undo.OPEN)
        return
    # A plain cancellation can end a loan of a tool. It cannot prove any quantity.
    records = [undo, *(e.record for e in matches)]
    unclear = any(r.amount_disposed for r in records)
    shared = len(matches) > 1 and (tag is None or any(not e.binds(tag) for e in matches))
    for payment in matches:
        if unclear or shared or payment.left:
            payment.mark(Undo.UNCLEAR)
        else:
            payment.mark(Undo.ALL)


def _apply_return(payment: _Effect, effect: _Effect) -> None:
    if not any(effect.left.values()) or payment.state is Undo.ALL:
        return
    undo = effect.record
    if not effect.left.keys() <= payment.left.keys() or undo.amount_disposed:
        payment.mark(Undo.UNCLEAR)
    elif not life.verified_effect(undo):
        payment.mark(Undo.OPEN)
    else:
        for unit, amount in effect.left.items():
            payment.left[unit] = max(Fraction(), payment.left[unit] - amount)
        payment.mark(Undo.PART if any(payment.left.values()) else Undo.ALL)
        return
    for unit, amount in effect.left.items():
        payment.reserved[unit] = payment.reserved.get(unit, Fraction()) + amount


def _check_return(check: LimitCheck, payment: _Effect | None) -> None:
    unit = check.limit.of
    if not payment or unit not in payment.left:
        raise ValidationFailed("return: no matching payment: "
                               "check the original receipt's action_id and currency")
    left = payment.left[unit] - payment.reserved.get(unit, Fraction())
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

    Only originals contribute to the net total. A limit on the returns
    themselves still counts their full amounts.
    """
    earlier = _Earlier(undo_names)
    unit = check.limit.of
    effects = list(_walk_undos(records, earlier))
    if proposal and proposal.return_of is not None:
        _check_return(check, earlier.payment(proposal, proposing=True))
        names = {proposal.intent.capability, *proposal.former_tags}
        own = sum((Fraction(v) for name, v in plain if name in names), Fraction())
        return _exact(sum((
            e.left.get(unit, Fraction()) for e in effects
            if e.record.intent.action_id in counted and e.record.intent.capability in names
        ), own))
    total = sum((Fraction(v) for _, v in plain if v >= 0), Fraction())
    return _exact(sum((
        e.left.get(unit, Fraction()) for e in effects
        if e.record.return_of is None and e.record.intent.action_id in counted
    ), total))


def undo_states(
    records: Iterable[ActionRecord], undo_names: UndoNames = recorded_undo,
) -> dict[str, Undo]:
    """Read starts, never proposals or confirmations. An undo can itself be undone."""
    effects = list(_walk_undos(records, _Earlier(undo_names)))
    return {e.record.intent.action_id: e.state for e in effects}


def _walk_undos(records: Iterable[ActionRecord], earlier: _Earlier) -> Iterator[_Effect]:
    """Apply each return to the one original in start order."""
    for record in sorted(records, key=lambda r: r.start_sequence):
        effect = _Effect(record)
        operation = life.balance(record)
        if operation == "ignore":
            yield effect
            continue
        if record.return_of is not None:
            if payment := earlier.payment(record):
                _apply_return(payment, effect)
        else:
            if not effect.left and (sources := earlier.for_undo(record)):
                for tag in record.undo_tags or (None,):
                    _cancel(sources, record, tag, operation == "reserve")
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
    verification_pending: bool = False


@dataclass(frozen=True, slots=True)
class ChainHead:
    """Where the evidence chain ends right now."""

    sequence: int
    event_hash: str | None


@dataclass(frozen=True)
class Snapshot:
    """The sampled chain. Only forensic packages accept broken rows."""

    head: ChainHead
    events: tuple[EvidenceEvent, ...]
    error: str | None = None
    unreadable: tuple[tuple[int, str, str], ...] = ()


@runtime_checkable
class Store(Protocol):
    """Durable state for the guard, approvals, evidence and runs."""

    @property
    def durable(self) -> bool:
        """Whether state survives a restart. A production profile requires it."""
        ...

    # -- actions --------------------------------------------------------------

    def create_action(self, record: ActionRecord, events: Sequence[EventDraft]) -> None:
        """Propose with its event and spend the delegation nonce atomically.

        Raise ReplayDetected for a spent nonce. A key can be taken again only
        for the same request after a certain non-effect, except a human refusal.
        """
        ...

    def action(self, action_id: str) -> ActionRecord:
        """Fetch one action, raising ``ContractViolation`` if it does not exist."""
        ...

    def action_by_key(
        self, *, tenant: str, capability: str, principal_id: str, key: str, history: bool = False,
    ) -> ActionRecord | None:
        """Find the holder, or with history the last released action if none remains.

        A case tag spans workers and capabilities. Other keys are personal.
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
        case: str | None = None,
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
        revision: int,
        events: Sequence[EventDraft],
        approval: ApprovalItem | None = None,
        **changes: Any,
    ) -> ActionRecord:
        """Compare-and-set one legal transition, with its events, all in one transaction.

        Pass the revision of the observed record. The one state event and its facts
        determine the change. Every event belongs to this action, run and tenant.
        A landed call with a failed check
        stays unverified. Refuse any mismatch with ``ContractViolation``.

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
        revision: int,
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
        file by the time the clock is read was recorded before. Every end counts
        from its exact moment, and ``updated_at`` becomes the time the clock gave.
        ``approvers`` becomes everyone whose yes was good at that time.
        Save the start sequence in ``start_sequence``. Keep both proposal tags.
        Check for a later undo of the action a statement cites.
        For money, check for open outcomes in the same tenant and currency on the same
        resource. Without a resource, compare the subject and amount. A landed but
        unverified payment counts toward limits but no longer holds up another payment.

        Raises the refusal that fits, and then changes nothing:

        * ``ReplayDetected``: the action has changed, or the approval is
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
        * ``ValidationFailed``: the return names no matching payment;
        * ``ApprovalRequired``: too few votes are good now;
        * ``DelegationExpired``, if no approval carries the envelope forward,
          ``FactUnavailable``, ``CredentialUnavailable`` and ``LimitReached``.

        A limit counts every action in ``COUNTS_TOWARD_LIMITS`` that started inside the
        window or later, because another machine's clock may run ahead. Its amounts are
        exact and in one currency. Its number is over all currencies. An id counts whether
        it is written in capitals or not. Use ``resource_key`` here and in
        ``people_behind``. Only money actions add to shared payment totals. Store each
        checked integer with the start. Subtract verified returns from money and unit
        totals, never from counts. For a return check the balance of the named payment
        under this lock. Retain return_of alongside the original action id on disposal.
        """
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

        Before storing a case proposal, return the votes on that part alone.
        Leave out reviews after the fact. Those actions already ran.
        Match tenant, capability, subject and resource by keyed references. Compare resources
        as for limits. With neither binding, match principal and arguments instead.
        """
        ...

    def observe(
        self, record: ActionRecord, *, checking: datetime | None, event: EventDraft | None = None,
        **reply: Any,
    ) -> ActionRecord:
        """Claim a lookup or save one delivery reply before its verifier runs.

        A late worker gets a refusal, but its delivery answer stays on file. Opposite
        answers hold the key for a person unless another action already holds it."""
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

    def approvals(
        self, *, queue: str | None = None, include_answered: bool = False,
    ) -> tuple[ApprovalItem, ...]:
        """Open items, oldest first. Include answered reviews only for a reader
        that has to verify the signatures before trusting an answer."""
        ...

    # -- evidence -------------------------------------------------------------

    def append(self, event: EventDraft) -> EvidenceEvent:
        """Append one event to the chain.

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

    def snapshot(self, *, forensic: bool = False, records: bool = False) -> Snapshot:
        """Check the events, protected details and head in one read, and the working
        records too if asked."""
        ...

    def approval_snapshot(
        self, approval_id: str,
    ) -> tuple[tuple[ApprovalItem, tuple[Vote, ...], bool], ActionRecord]:
        """Read an approval and the action it covers in one read."""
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

    def custody(
        self, *, reader: Principal, run_id: str | None = None,
        subject_ref: str | None = None, action_id: str | None = None,
    ) -> tuple[care.Answer, ...]:
        """The content-free retention report for one ledger reader."""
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
        reviewed: tuple[str, ReviewCheck] | None = None,
        custody_role: str | None = "auditor",
        quantities: Sequence[tuple[str, str, timedelta]] = (),
    ) -> None:
        """Set the class for events and actions that no rule gave one.

        ``days`` gives the shortest time of every class, and ``None`` for one that nobody
        decided. ``dispose`` holds to it. Classes that are left out stay as they were.
        The platform supplies the signer's ``tag`` function for review and limit lookups.
        ``reviewed`` pairs the app audience with its vote check. At disposal check each
        after-the-fact review and its votes under the write lock. Keep the record
        if its own app's check is absent or cannot verify an answer.
        Keep the key outside the database. Each entry in quantities names a capability,
        a required integer and the window whose history must be known before startup.

        ``start`` is a ``platform.started`` draft or a function that makes one. Call it
        inside the transaction with the UTC time the event will carry, so waivers
        are listed for the right day. Check the draft as in ``append``, stamp its app and
        environment with ``shares_with``, and set ``waiting_under_other_build`` to the
        number of waiting actions from other builds, or None if ``build`` is unknown.
        Pick the release inside the write. A displaced worker may not change settings.
        Stamp, count, event and retention must commit in one transaction or all roll back.
        A record keeps its original minimum even if the class changes. A missing
        period at creation keeps the record indefinitely.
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
    ) -> int:
        """Place or lift a legal hold on one run, or on one person. Each is an event.

        Holds add up: what two of them cover stays until both are lifted.

        A hold on a person covers every run that has an event about them, including
        runs that start later. Return how many distinct spellings are covered now.
        """
        ...

    # -- runs and switches ----------------------------------------------------

    def begin_run(
        self, event: EventDraft, caller: SignedDelegation, *, release: tuple[str, str] | None,
    ) -> None:
        """Check the release, claim the run and record the delegation together.
        Only the current release may begin or continue a run."""
        ...

    def commit_read(
        self, admission: Admission, event: EventDraft, *, labels: frozenset[str],
        level: DataClass, personal: bool, reader: str | None, expires_at: datetime | None = None,
        reader_day: date | None = None,
    ) -> None:
        """Admit the selected pages with their cost, marks and evidence."""
        ...

    def owns_run(self, run_id: str, audience: str) -> bool:
        """Whether this app began the run."""
        ...

    def bind_clock(self, audience: str, clock: Callable[[], datetime]) -> None:
        """Use the platform clock for admission. Of two for one app the later time counts."""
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
        step: Admission | None = None,
        model: ModelReservation | None = None,
        daily_tokens: int | None = None,
        opening: tuple[str, int] | None = None,
    ) -> bool:
        """Write facts without a status, only if the stored checkpoint equals ``was``, checked in
        the same transaction. ``None`` means that there is none yet.

        ``False`` means that somebody else saved first, and nothing was changed: load it
        again. Two servers that count one budget need this, or each would write its own
        number over the other's. Raises for an ended run.

        If ``alive`` names an ended run, raises PolicyDenied with reason run_ended.

        ``event`` is appended in the same transaction, and only if the swap is made. The end
        of a run goes with its event in this way, so there is one end and it has one reason.
        Opening a model account requires the day key and daily run limit in
        ``opening``. Take that place and open the account together.
        For a model call, charge both the original UTC day and this run while recording
        the event. Check the caller, model switch, day and marks before committing a start.
        For managed runs supply facts without status. A run.block or run.cancel request
        records a pause or failure with the derived status. For a human end, compare
        the protected actions map with the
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


def queued(store: Store, purpose: str) -> tuple[ActionSummary, ...]:
    """Fetch exactly the projection selected by the action rule."""
    return store.overview(statuses=life.queue(purpose))


def report(store: Store, record: ActionRecord, **reply: Any) -> ActionRecord:
    reply.setdefault("checking", life.claim(record))
    return store.observe(record, **reply)

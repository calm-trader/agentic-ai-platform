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

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from .action import ActionIntent, ExecutionReceipt
from .delegation import SignedDelegation
from .evidence import EventDomain, EvidenceEvent
from .human import ApprovalItem, Vote
from .identity import DataClass, Principal
from .limits import LimitCheck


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
    """Approved, but the world changed before it ran: a fact, a rule or a version."""


TRANSITIONS: Mapping[ActionStatus, frozenset[ActionStatus]] = {
    ActionStatus.PROPOSED: frozenset(
        {ActionStatus.WAITING, ActionStatus.STARTED, ActionStatus.DENIED}
    ),
    ActionStatus.WAITING: frozenset(
        {ActionStatus.STARTED, ActionStatus.DENIED, ActionStatus.STALE}
    ),
    ActionStatus.STARTED: frozenset(
        {
            ActionStatus.SUCCEEDED,
            ActionStatus.UNVERIFIED,
            ActionStatus.UNKNOWN,
            ActionStatus.NOT_EXECUTED,
        }
    ),
    ActionStatus.UNVERIFIED: frozenset({ActionStatus.SUCCEEDED, ActionStatus.NOT_EXECUTED}),
    ActionStatus.UNKNOWN: frozenset({ActionStatus.SUCCEEDED, ActionStatus.NOT_EXECUTED}),
    ActionStatus.SUCCEEDED: frozenset(),
    ActionStatus.DENIED: frozenset(),
    ActionStatus.NOT_EXECUTED: frozenset(),
    ActionStatus.STALE: frozenset(),
}
"""Every legal move. The store refuses any other."""

HOLDS_KEY = frozenset(
    {
        ActionStatus.PROPOSED,
        ActionStatus.WAITING,
        ActionStatus.STARTED,
        ActionStatus.SUCCEEDED,
        ActionStatus.UNVERIFIED,
        ActionStatus.UNKNOWN,
    }
)
"""States that keep an idempotency key taken. Only a certain non-effect frees it."""

ENDED_RUNS = frozenset({"completed", "failed", "cancelled"})
"""Run statuses nothing continues from."""

SETTLED = frozenset(
    {
        ActionStatus.SUCCEEDED,
        ActionStatus.DENIED,
        ActionStatus.NOT_EXECUTED,
        ActionStatus.STALE,
    }
)
"""States an action never leaves. Only these can be disposed of."""

COUNTS_TOWARD_LIMITS = frozenset(
    {
        ActionStatus.STARTED,
        ActionStatus.SUCCEEDED,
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
    run it or take its digest. A repeat of its key is a duplicate, and that is all."""
    action_digest: str = ""
    """Set when redacted, because the intent can no longer produce it."""
    request_tag: str = ""
    """Keyed digest of what the agent wrote: capability, purpose and arguments, with each
    token as a token. A repeat is compared by this and never by the real values, or a
    typed guess under a used key would be told right from wrong."""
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
    ) -> tuple[ActionRecord, ...]:
        """Actions, oldest first. Used for recovery and separation of duties."""
        ...

    def move_action(
        self,
        action_id: str,
        *,
        expected: ActionStatus,
        to: ActionStatus,
        events: Sequence[EventDraft] = (),
        **changes: Any,
    ) -> ActionRecord:
        """Compare-and-set one legal transition, with its events.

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

        Raises the refusal that fits, and then changes nothing:

        * ``ReplayDetected``: the action is no longer in ``expected``, or the approval is
          spent. This is what the loser of a race hears;
        * ``ContractViolation``: the approval it waits for is not given, or is a review after
          the fact; a limit check does not describe this action or has a negative amount;
          ``event`` is not its own ``tool.action_started``;
        * ``DigestMismatch``: the approval is for another action, or is another one than the
          action waits for;
        * ``PolicyDenied`` with ``reason_code`` ``run_ended``, ``kill_switch``,
          ``separation_of_duties``, ``approval_denied`` or ``approval_expired``. The guard
          closes the action by this code;
        * ``ApprovalRequired``: too few votes are good now;
        * ``DelegationExpired``, if no approval carries the envelope forward,
          ``FactUnavailable``, ``CredentialUnavailable`` and ``LimitReached``.

        A limit counts every action in ``COUNTS_TOWARD_LIMITS`` that started inside the
        window or later, because another machine's clock may run ahead. Its amounts are
        exact and in one currency. Its number is over all currencies. An id counts whether
        it is written in capitals or not, and so it does in ``people_behind``.
        """
        ...

    def people_behind(self, action_id: str, capabilities: frozenset[str]) -> frozenset[str]:
        """Everyone who asked for or approved one of ``capabilities`` on this action's
        resource, also when that was disposed of since. Not those whose action was refused
        or did not happen."""
        ...

    # -- approvals ------------------------------------------------------------

    def save_approval(self, item: ApprovalItem) -> None:
        """Open one approval item, for an action that can still use one."""
        ...

    def approval(self, approval_id: str) -> tuple[ApprovalItem, tuple[Vote, ...], bool]:
        """An item, every vote cast on it, and whether it has been spent.

        The packet comes back in clear and nothing is recorded, because the guard reads
        it for its own work. To show it to a person use ``HumanDecisionService.look``,
        which records who looked and why. ``approvals`` is the same in this.
        """
        ...

    def add_vote(
        self, vote: Vote, event: EventDraft, *, cast_before: int | None = None
    ) -> None:
        """Record one vote and its event. One standing vote per person per item.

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

    def append(self, event: EventDraft) -> EvidenceEvent:
        """Append one event to the chain.

        A ``platform.started`` event is refused with ``ContractViolation`` when one of its
        policy packs is on record with the same label and another digest, or when an
        earlier start had another ``tag_key_check``. Checked in the
        same transaction, so of two processes that start at once only one can win.

        An event type in ``evidence.events.STORE_ONLY`` is refused with
        ``ContractViolation``, so nobody can write down a start that did not happen.
        """
        ...

    def events(
        self, *, run_id: str | None = None, subject_ref: str | None = None
    ) -> tuple[EvidenceEvent, ...]:
        """Read events in chain order."""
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
        checkpoint for good, so that nobody can start it again. Refuses a cutoff
        inside the longest limit window, because blank amounts would create headroom.
        Once ``use_default_retention`` was given days, it also refuses a cutoff inside the
        shortest time of the class, and any class that has none.
        ``written`` and ``request_tag`` go too: both come from what the agent wrote.
        Returns how many things were removed.
        """
        ...

    def use_default_retention(
        self,
        class_id: str,
        *,
        days: Mapping[str, int | None] | None = None,
        start: EventDraft | None = None,
    ) -> None:
        """Set the class for events and actions that no rule gave one.

        ``days`` gives the shortest time of every class, and ``None`` for one that nobody
        decided. ``dispose`` holds to it. Classes that are left out stay as they were.

        ``start`` is the ``platform.started`` event of the platform that sets this, checked
        as in ``append`` and written in the same transaction. So a start is on record with
        all it changed, or a start that failed changed nothing and is not on record.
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

    def swap_run(
        self,
        run_id: str,
        state: Mapping[str, Any],
        *,
        was: Mapping[str, Any] | None,
        event: EventDraft | None = None,
    ) -> bool:
        """``save_run``, but only if the stored checkpoint still equals ``was``, checked in
        the same transaction. ``None`` means that there is none yet.

        ``False`` means that somebody else saved first, and nothing was changed: load it
        again. Two servers that count one budget need this, or each would write its own
        number over the other's. Raises for an ended run, as ``save_run`` does.

        ``event`` is appended in the same transaction, and only if the swap is made. The end
        of a run goes with its event in this way, so there is one end and it has one reason.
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
        The change is an event with ``by`` as its actor.
        """
        ...

    def switched_off(self, scopes: Sequence[str]) -> str | None:
        """The first of ``scopes`` that is switched off, if any."""
        ...

    def spend(
        self, checks: Sequence[LimitCheck], *, now: datetime
    ) -> Mapping[str, tuple[Decimal, int]]:
        """Current totals for each check's key, for simulation and dashboards."""
        ...

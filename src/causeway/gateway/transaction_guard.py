"""The transaction guard: the one path from a proposal to an effect.

A caller hands over a capability name, arguments and a narrowed delegation, and
gets back a receipt, a request for a human decision, or a refusal. It cannot hand
over a decision, an amount, a purpose or a claim that a check already ran. The
first version accepted all four, and each one was a way through.

``ENTRY_STEPS`` and ``COMMIT_STEPS`` list everything that happens, in order. They are
data so that a test can take out any one step and show that a named attack then
works. A step nothing depends on would be decoration.

What this protects against, and what it does not: a mistaken or hijacked *model*
only controls the arguments, so it is contained. Hostile *code in the same process*
is not contained by any Python library. Run the guard in its own process, under its
own operating-system identity, when the agent's code is not trusted.
"""

from __future__ import annotations

import math
import os
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Final, Never, TypedDict

from ..authority.signer import Signer
from ..authority.verifier import DelegationVerifier
from ..canonical import canonical_json, digest, one_spelling, to_rfc3339
from ..contracts.action import (
    ActionIntent,
    CredentialGrant,
    ExecutionReceipt,
    ResultClass,
)
from ..contracts.delegation import SignedDelegation
from ..contracts.evidence import EventDomain
from ..contracts.facts import Fact, FactCondition
from ..contracts.human import DecisionOutcome
from ..contracts.identity import AuthStrength, Principal, person_key, same_subject
from ..contracts.labels import LabelScheme
from ..contracts.limits import Limit, LimitCheck, LimitScope
from ..contracts.policy import Effect, Obligation, PolicyDecision, PublicCode
from ..contracts.risk import Touches
from ..contracts.store import (
    ActionRecord,
    ActionStatus,
    ActionSummary,
    EventDraft,
    StartConditions,
    Store,
)
from ..errors import (
    ApprovalRequired,
    AuthorityError,
    BudgetExhausted,
    CapabilityNotRegistered,
    CausewayError,
    ConfigurationError,
    ContractViolation,
    CredentialUnavailable,
    FactUnavailable,
    JudgmentUnavailable,
    KeyConflict,
    LimitReached,
    NotExecuted,
    OutcomeUnknown,
    PolicyDenied,
    ReplayDetected,
    StoreUnavailable,
    ValidationFailed,
)
from ..evidence import events
from ..human.decisions import (
    FALLBACK_REQUIREMENT,
    HumanDecisionService,
    Standing,
    count_votes,
)
from ..ids import new_action_id, new_nonce
from ..judgment.questions import read_guardrails
from ..knowledge.access import mark_subject_read
from ..knowledge.memory import _memory_arguments, _signed_owner
from ..policy.engine import PolicyEngine, fact_request, released_fields, selected
from ..policy.grounds import exceptions
from ..protect import (
    Detector,
    TokenVault,
    check_arguments,
    check_egress,
    detect,
    imply_labels,
    project_output,
)
from ..protect.detect import format_problem, visible
from ..protect.egress import outbound_marks
from ..protect.vault import _TOKEN, WITHHELD
from ..registry.capability import (
    ArgumentType,
    Capability,
    CapabilityRegistry,
    CapabilityResult,
    id_text,
)
from ..required import missing
from ..runtime.workflow import ENDED
from ..stores._rules import check_headroom, denied_by_person, rejected_result
from .credentials import CredentialBroker, LocalCredentialBroker, check_grant
from .facts import FactDirectory, answer
from .model_gateway import ModelGateway, RunContext
from .store_watch import watched

if TYPE_CHECKING:
    from ..sdk.speech import StatementResolver

ENTRY_STEPS: Final[tuple[str, ...]] = (
    "verify_delegation",
    "find_capability",
    "check_switches",
    "resolve_tokens",
    "normalise_arguments",
    "derive_intent",
    "match_subject",
    "resolve_statement",
    "check_labels",
    "require_key",
    "answer_repeat",
    "open_action",
    "precheck_policy",
    "gather_facts",
    "decide_without_model",
    "ask_guardrail_judge",
    "decide_with_signals",
    "discharge_obligations",
    "require_approval",
)
"""From a proposal to permission. Everything deterministic runs before any model."""

COMMIT_STEPS: Final[tuple[str, ...]] = (
    "reverify_authority",
    "recheck_approval",
    "recheck_world",
    "recheck_switches",
    "mint_credential",
    "open_emergency_review",
    "commit_start",
    "run_handler",
    "check_result",
    "verify_effect",
    "release_output",
    "record_outcome",
)
"""From permission to a recorded effect. Also the whole of a resume.

A credential is minted before the commit, so a broker that is down costs nobody their
approval. The handler does not get it until the start is on record."""

TIGHTENING_ADVICE: Final = frozenset({"board_concern", "board_confidence", "anomaly"})
"""Signals a caller may add. Each can only make a decision stricter, so a caller who
lies about one gains nothing. The guardrail signals are never taken from a caller."""


PROPOSAL_LEASE: Final = timedelta(minutes=5)
"""How long a proposal that has not started may hold its idempotency key.

A proposal is short-lived: checks, facts and one judgment. One this old was left by a
process that died or lost its store. If that process is only slow, it still cannot run:
starting is a compare-and-set, and the action is no longer proposed."""

KEY_ATTEMPTS: Final = 5
"""How often one proposal tries to take a key that others keep taking and letting go."""

STUCK_AFTER: Final = timedelta(minutes=15)
"""How long a started action may be left alone while another process could be running it.

An envelope and a credential live for minutes, so a handler that is still busy after this is
rare. It is only a guess. When nobody else has the store open it is not needed: then an
action that this process does not run is run by nobody."""

SWEEP_EVERY: Final = timedelta(minutes=1)
"""How often starting a run also looks for approvals and proposals that ran out."""

_NEVER_STARTED: Final = frozenset({"proposal_expired", "process_stopped"})
"""Why a proposal was closed without anyone refusing it."""

_FINAL_ANSWERS: Final[Mapping[str, tuple[type[CausewayError], ...]]] = {
    "resolve_tokens": (ApprovalRequired, OutcomeUnknown, NotExecuted, PolicyDenied),
    "answer_repeat": (ApprovalRequired, OutcomeUnknown, NotExecuted, PolicyDenied),
    "open_action": (ApprovalRequired, OutcomeUnknown, NotExecuted, PolicyDenied),
    "require_approval": (ApprovalRequired,),
    "recheck_approval": (ApprovalRequired,),
    "commit_start": (ApprovalRequired,),
    "run_handler": (OutcomeUnknown, NotExecuted),
    "check_result": (NotExecuted,),
    "record_outcome": (OutcomeUnknown,),
}
"""What each step may tell the caller as it stands, because the guard itself wrote it.
The same error from anywhere else came out of an application's code, such as a
validator, and is handled like any failure."""


class _Reference(TypedDict, total=False):
    given_ref: str | int | None
    given_item: int | None


@dataclass(slots=True)
class Attempt:
    """One action on its way through. Steps read and fill this in.

    An error tracker prints local variables, so nothing that can hold a value is in its
    ``repr``. The same goes for the intent, the record and the approval item."""

    capability_id: str
    raw_arguments: Mapping[str, Any] = field(repr=False)
    delegation: SignedDelegation
    now: datetime
    idempotency_key: str | None = field(default=None, repr=False)
    agent_note: str = field(default="", repr=False)
    advice: Mapping[str, float] = field(default_factory=dict)
    action_id: str = field(default_factory=new_action_id)

    capability: Capability | None = None
    arguments: dict[str, Any] = field(default_factory=dict, repr=False)
    argument_labels: dict[str, frozenset[str]] = field(default_factory=dict)
    written: Mapping[str, Any] = field(default_factory=dict, repr=False)
    read: frozenset[str] = frozenset()
    """Every label a model of the run had read in clear when this was asked for."""
    request_tag: str = ""
    former_tags: dict[str, tuple[str | None, str]] = field(default_factory=dict, repr=False)
    intent: ActionIntent | None = None
    status: ActionStatus | None = None
    authentic: bool = False
    authority_at: datetime | None = None
    facts: dict[str, Fact] = field(default_factory=dict)
    references: list[Fact] = field(default_factory=list, repr=False)
    statement: str | None = field(default=None, repr=False)
    signals: dict[str, float] = field(default_factory=dict)
    decision: PolicyDecision | None = None
    first_obligations: frozenset[str] | None = None
    approval_id: str | None = None
    approvers: tuple[str, ...] = ()
    preview: Mapping[str, str] | None = field(default=None, repr=False)
    """What the approvers read, if the capability shows them something."""
    released: frozenset[str] | None = None
    """The fields the rules let it give out, once it may start."""
    grant: CredentialGrant | None = None
    result: CapabilityResult | None = None
    duration_ms: int | None = None
    """How long the handler took, once it ran. ``None`` says that it did not, or that
    nobody knows. It is never zero."""
    verified: bool | None = None
    unchecked: bool = False
    lost_ref: str | None = field(default=None, repr=False)
    """Why the verifier could not see the supplied id."""
    pending_fields: dict[str, Any] = field(default_factory=dict, repr=False)
    hidden_removed: int = 0
    reply: _Reference = field(default_factory=_Reference, repr=False)
    wrong_record: bool = False
    items_done: int | None = None
    stopped: str | None = None
    output: dict[str, Any] = field(default_factory=dict, repr=False)
    clear_labels: frozenset[str] = frozenset()
    """Labels of what ``output`` holds in clear."""
    receipt: ExecutionReceipt | None = None
    looks_new: bool = False
    """Nobody held its key when ``answer_repeat`` looked."""
    overtaken: bool = False
    """Another process moved this action first."""

    @property
    def cap(self) -> Capability:
        """The capability, once found."""
        if self.capability is None:
            raise ContractViolation("no capability has been resolved")
        return self.capability

    @property
    def act(self) -> ActionIntent:
        """The intent, once derived."""
        if self.intent is None:
            raise ContractViolation("no intent has been derived")
        return self.intent

    @property
    def ruling(self) -> PolicyDecision:
        """The policy decision, once made."""
        if self.decision is None:
            raise ContractViolation("policy has not decided")
        return self.decision


_here: Final[Counter[str]] = Counter()
"""The actions that threads of this process work on now, whichever guard they came through."""
_here_lock = threading.Lock()


def _forget_the_parent() -> None:
    """A forked child has none of the parent's other threads, so it runs nothing yet."""
    global _here_lock  # another thread may have held it in the moment of the fork
    _here_lock = threading.Lock()
    _here.clear()


if hasattr(os, "register_at_fork"):  # not on Windows, which has no fork either
    os.register_at_fork(after_in_child=_forget_the_parent)


@contextmanager
def _working_on(action_id: str) -> Iterator[None]:
    with _here_lock:
        _here[action_id] += 1
    try:
        yield
    finally:
        with _here_lock:
            _here[action_id] -= 1
            if _here[action_id] <= 0:
                del _here[action_id]


def _runs_here(action_id: str) -> bool:
    with _here_lock:
        return action_id in _here


class TransactionGuard:
    """The single enforcement point for every consequential action and governed read."""

    entry_steps: tuple[str, ...] = ENTRY_STEPS
    commit_steps: tuple[str, ...] = COMMIT_STEPS

    def __init__(
        self,
        *,
        registry: CapabilityRegistry,
        policy: PolicyEngine,
        verifier: DelegationVerifier,
        signer: Signer,
        store: Store,
        labels: LabelScheme,
        facts: FactDirectory,
        models: ModelGateway,
        approvals: HumanDecisionService,
        credentials: CredentialBroker | None = None,
        agent_clear_labels: frozenset[str] = frozenset(),
        audience: str = "tool-gateway",
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        build: str = "",
        release: tuple[str, str] | None = None,
        statements: StatementResolver | None = None,
        single_tenant: str | None = None,
    ) -> None:
        self._single_tenant = single_tenant
        self._build = build
        self.read_before: Callable[[str, str], tuple[str, ...]] = lambda run_id, tenant: ()
        """What a run has read so far. The platform sets it, because it holds the pages."""
        self._release = release
        self._statements = statements
        if credentials is not None and not isinstance(
            getattr(credentials, "sandbox", None), bool
        ):
            raise missing(
                "credential broker",
                "say whether it is for a sandbox: set sandbox=True or sandbox=False",
            )
        self._registry = registry
        self._policy = policy
        self._verifier = verifier
        self._signer = signer
        self._store = watched(store)
        self._labels = labels
        self._facts = facts
        self._models = models
        self._approvals = approvals
        self._credentials = LocalCredentialBroker() if credentials is None else credentials
        self._agent_clear_labels = agent_clear_labels
        self._audience = audience
        self._clock = clock
        self._swept_at: datetime | None = None
        self._vaults: dict[str, TokenVault] = {}
        self._static: dict[Obligation, Callable[[Attempt], None]] = {
            Obligation.REQUIRE_IDEMPOTENCY_KEY: self._need_key,
            Obligation.REQUIRE_STEP_UP_AUTH: self._need_step_up,
            Obligation.REQUIRE_ATTESTED_WORKLOAD: self._need_attestation,
            Obligation.REQUIRE_COMPENSATION_DECLARED: self._need_compensation,
            Obligation.VERIFY_AFTER_EXECUTE: self._need_verifier,
            Obligation.REQUIRE_SEPARATION_OF_DUTIES: self._need_separation,
        }

    HANDLED_LATER: Final = frozenset(
        {
            Obligation.REQUIRE_HUMAN_APPROVAL,
            Obligation.REQUIRE_DUAL_CONTROL,
            Obligation.EMIT_ENHANCED_EVIDENCE,
            Obligation.REDACT_PROTECTED_FIELDS,
            Obligation.RECORD_DISCLOSURE,
            Obligation.RETAIN_AS_RECORD,
        }
    )
    """Obligations met by a later step. ``discharge_obligations`` refuses any obligation
    that is in neither place, so a new one cannot be accepted and ignored."""

    # -- public surface -------------------------------------------------------

    def submit(
        self,
        *,
        capability_id: str,
        arguments: Mapping[str, Any],
        delegation: SignedDelegation,
        idempotency_key: str | None = None,
        agent_note: str = "",
        advice: Mapping[str, float] | None = None,
    ) -> ExecutionReceipt:
        """Propose one action and carry it as far as it may go.

        Returns a receipt, raises ``ApprovalRequired`` with an ``action_id`` to resume
        later, or raises a refusal.
        """
        attempt = Attempt(
            capability_id=capability_id,
            raw_arguments=dict(arguments),
            delegation=delegation,
            now=self._clock(),
            idempotency_key=idempotency_key,
            agent_note=agent_note,
            advice=dict(advice or {}),
        )
        return self._run(attempt, (*self.entry_steps, *self.commit_steps))

    def resume(self, action_id: str, *, run_id: str) -> ExecutionReceipt:
        """Continue an action that was waiting for a person.

        Takes no arguments for the action. The stored action is what was approved, so
        it is what runs. Only the run that proposed it may continue it.
        """
        found = self._read(action_id)
        if found is None:
            raise self._unavailable(action_id)
        record = found
        if record.intent.run_id != run_id:
            raise ContractViolation("this action belongs to another run")
        if self._is_stranded(record):
            record = self._expire(record)
        if record.status is not ActionStatus.WAITING:
            return self._settled(record, run_id=run_id)
        attempt = self._again(record)
        try:
            return self._run(attempt, ("find_capability", "check_switches", *self.commit_steps))
        except (PolicyDenied, OutcomeUnknown):
            if not attempt.overtaken:
                raise
        # Another process got there first. Say what became of the action, not "refused".
        found = self._read(action_id)
        if found is None:
            raise OutcomeUnknown(PublicCode.OUTCOME_UNKNOWN.value, action_id=action_id)
        return self._settled(found, run_id=run_id)

    def _again(self, record: ActionRecord) -> Attempt:
        """A stored action, taken up where it stands."""
        return Attempt(
            capability_id=record.intent.capability,
            raw_arguments=record.intent.arguments,
            delegation=record.delegation,
            now=self._clock(),
            idempotency_key=record.intent.idempotency_key,
            agent_note=record.agent_note,
            action_id=record.intent.action_id,
            arguments=dict(record.intent.arguments),
            written=record.written,
            read=record.read_labels,
            request_tag=record.request_tag,
            intent=record.intent,
            status=record.status,
            authentic=True,
            authority_at=record.created_at,
            signals=dict(record.signals),
            first_obligations=record.obligations,
            approval_id=record.approval_id,
        )

    def _read(self, action_id: str) -> ActionRecord | None:
        """The stored action, or ``None`` when the store cannot be read just now."""
        try:
            return self._store.action(action_id)
        except StoreUnavailable:
            return None

    def simulate(
        self,
        *,
        capability_id: str,
        arguments: Mapping[str, Any],
        delegation: SignedDelegation,
        signals: Mapping[str, float] | None = None,
        facts: Mapping[str, bool] | None = None,
    ) -> PolicyDecision:
        """Ask what policy would say, changing nothing.

        ``signals`` and ``facts`` are assumptions, and exist only here. A fact nobody
        assumed counts as missing. If this read the real systems it would be a way to
        ask "is there a hold on this customer?" that leaves no trace.
        """
        now = self._clock()
        if capability_id.startswith("memory."):
            arguments = _memory_arguments(self._signer, delegation.body.tenant, arguments)
        attempt = Attempt(capability_id, dict(arguments), delegation, now, idempotency_key="sim")
        for name in self.entry_steps[: self.entry_steps.index("require_key")]:
            if name == "resolve_tokens":
                # A simulation may use tokens but must never finish a waiting action.
                self._restore_tokens(attempt)
            elif name != "check_switches":
                getattr(self, "_" + name)(attempt)
        early = self._policy.precheck(
            intent=attempt.act,
            delegation=delegation,
            capability=attempt.cap,
            read=attempt.read,
            authority_at=now,
        )
        if early is not None:
            return early
        needed = self._policy.required_facts(
            intent=attempt.act,
            delegation=delegation,
            capability=attempt.cap,
            read=attempt.read,
        )
        assumed, fields = facts or {}, self._releases(attempt)
        found = {
            condition.name: answer(
                fact_request(condition.name, attempt.act, fields=fields, now=now),
                holds=assumed[condition.name],
                source="simulation",
                ref="assumed",
            )
            for condition in (*exceptions(needed), *needed)
            if condition.name in assumed
        }
        return self._policy.evaluate(
            intent=attempt.act,
            delegation=delegation,
            capability=attempt.cap,
            read=attempt.read,
            facts=found,
            signals=signals,
            now=now,
            authority_at=now,
        )

    def recover(self) -> tuple[ActionRecord, ...]:
        """After a restart, settle what the last process left open.

        A started action becomes unknown. A proposed one is closed, because it never
        started. Returns the unknown ones, which need ``reconcile``.

        Refused with ``ContractViolation`` when there is something to settle and it may still
        be running: this process works on it, or somebody else has the store open. Then
        nothing changes, and ``mark_unknown`` takes one action at a time.
        """
        found = []
        stopped = {"reason_code": "process_stopped"}
        started = self._store.actions(status=ActionStatus.STARTED)
        proposed = self._store.actions(status=ActionStatus.PROPOSED)
        # First the list and then the question. Whoever comes later is not on the list.
        if any(_runs_here(record.intent.action_id) for record in (*started, *proposed)):
            raise ContractViolation("this process is running actions, so nothing was recovered")
        if (started or proposed) and not self._store.alone():
            raise ContractViolation(
                "somebody else has the store open and may be running these actions, so nothing "
                "was recovered; stop them first, or settle one stuck action with mark_unknown"
            )
        for record in started:
            found.append(
                self._store.move_action(
                    record.intent.action_id,
                    expected=ActionStatus.STARTED,
                    to=ActionStatus.UNKNOWN,
                    events=[
                        self._event(
                            record.intent,
                            events.ACTION_UNKNOWN,
                            {"cause": "restart"},
                            protected=stopped,
                        ),
                        *self._disclosure(
                            record.intent, record.obligations, record.released, certain=False
                        ),
                    ],
                    reason_code="process_stopped",
                )
            )
        for record in proposed:
            self._abandon(record, "process_stopped")
        self.sweep()
        return tuple(found)

    def stuck(self) -> tuple[ActionSummary, ...]:
        """Started actions that nobody is running any more, the oldest first. Changes nothing.

        Their handler may have done its work, and nobody wrote down how it ended: the process
        died, or the store failed after the effect. While somebody else has the store open,
        only those without progress for longer than ``STUCK_AFTER`` are named.
        """
        # In this order. What ends in between is no longer started when it is looked at again.
        found = [
            replace(item, since=self._last_progress(item, item.since))
            for item in self._store.overview({ActionStatus.STARTED})
            if not _runs_here(item.action_id)
        ]
        found.sort(key=lambda item: item.since)
        now = self._clock()
        if any(now - item.since <= STUCK_AFTER for item in found) and not self._store.alone():
            found = [item for item in found if now - item.since > STUCK_AFTER]
        return tuple(
            item
            for item in found
            if self._store.action(item.action_id).status is ActionStatus.STARTED
        )

    def _last_progress(self, item: ActionSummary | ActionIntent, since: datetime) -> datetime:
        for event in reversed(self._store.events(run_id=item.run_id)):
            if event.action_id == item.action_id and event.event_type == events.ITEM_DONE:
                return event.recorded_at
        return since

    def mark_unknown(self, action_id: str, *, by: str, reason: str) -> ActionRecord:
        """Say that one started action is stuck, so that ``reconcile`` can ask what happened.

        ``by`` is the person who decided it, and ``reason`` is why. Both go on record. Safe
        while other actions run, because it touches this one only. Refused when this process
        is running it, or when it may be running in another one: that is, when it started
        less than ``STUCK_AFTER`` ago and somebody else has the store open. After that time
        nothing here can tell, so look whether that process is really gone. If it is not and
        the reconciler answers too early, the same payment can go out twice.
        """
        if not by.strip() or not reason.strip():
            raise ContractViolation("marking an action unknown needs a person and a reason")
        record = self._store.action(action_id)
        if record.status is not ActionStatus.STARTED:
            raise ContractViolation(f"only a started action can be stuck; this is {record.status}")
        if _runs_here(action_id):
            raise ContractViolation("this process is running the action, so it is not stuck")
        since = self._last_progress(record.intent, record.updated_at)
        if self._clock() - since <= STUCK_AFTER and not self._store.alone():
            raise ContractViolation(
                f"it made progress less than {STUCK_AFTER.seconds // 60} minutes ago and "
                "somebody else has the store open, so it may still be running"
            )
        event = self._event(
            record.intent,
            events.ACTION_UNKNOWN,
            {"cause": "marked_by_person"},
            protected={"reason_code": "marked_unknown", "reason": reason},
        )
        return self._store.move_action(
            action_id,
            expected=ActionStatus.STARTED,
            to=ActionStatus.UNKNOWN,
            events=[
                replace(event, domain=EventDomain.HUMAN, actor=by),
                *self._disclosure(
                    record.intent, record.obligations, record.released, certain=False
                ),
            ],
            reason_code="marked_unknown",
        )

    def beyond_reconciling(
        self, tenants: frozenset[str] | None = None,
    ) -> tuple[ActionSummary, ...]:
        """Open actions that a change of the application put out of reach: their capability
        is gone, or only another version is here that does not say it can answer for them.

        ``Platform.build`` warns about them. Reads are left out, because nothing happened
        that could happen twice. So is a capability that never had a reconciler.
        """
        in_doubt = {ActionStatus.STARTED, ActionStatus.UNKNOWN, ActionStatus.UNVERIFIED}
        return tuple(
            item
            for item in self._store.overview(in_doubt)
            if tenants is None or item.tenant in tenants
            if not self._registry.has(name := self._registry.family(item.capability)[0])
            or (
                (now := self._registry.get(name)).risk_tier.has_side_effect
                and now.version != item.capability_version
                and not now.can_reconcile(item.capability_version)
            )
        )

    def _can_settle(self, capability: str, version: str) -> bool:
        return self._registry.has(capability) and self._registry.get(capability).can_reconcile(
            version
        )

    def sweep(self, *, every: timedelta = timedelta(0)) -> tuple[ActionRecord, ...]:
        """Close what ran out of time and nobody came back for. Returns what it closed.

        That is an approval whose window has lapsed, and a proposal older than its lease.
        Without this an unanswered question would leave no end in the evidence. Starting a
        run calls it, at most once in ``SWEEP_EVERY`` for each process. A deployment that
        can be quiet for hours should also call it on a timer.
        """
        now = self._clock()
        if self._swept_at is not None and now - self._swept_at < every:
            return ()
        self._swept_at = now
        closed = []
        for status in (ActionStatus.PROPOSED, ActionStatus.WAITING):
            for record in self._store.actions(status=status):
                reason = self._ran_out(record, now)
                if reason is not None:
                    # Someone may resume or close it first. Then it is theirs.
                    with suppress(ContractViolation):
                        closed.append(self._abandon(record, reason))
        return tuple(closed)

    def _ran_out(self, record: ActionRecord, now: datetime) -> str | None:
        """Why time is up for this action, or ``None`` if it is not."""
        if self._is_stranded(record):
            return "proposal_expired"
        if record.status is not ActionStatus.WAITING or record.approval_id is None:
            return None
        item, votes, _ = self._store.approval(record.approval_id)
        if now < item.expires_at:
            return None
        # A no that nobody came back for is still a no, not a lapse.
        denied = any(vote.outcome is DecisionOutcome.DENIED for vote in votes)
        return "approval_denied" if denied else "approval_expired"

    def _abandon(self, record: ActionRecord, reason_code: str) -> ActionRecord:
        """Close an action that has not started. Nothing happened, and closing it frees
        its idempotency key. An approval item closes with it."""
        again = reason_code in _NEVER_STARTED
        code = PublicCode.UNAVAILABLE if again else PublicCode.NOT_PERMITTED
        to = _closed_as(record.status, reason_code)
        return self._store.move_action(
            record.intent.action_id,
            expected=record.status,
            to=to,
            events=[
                self._event(
                    record.intent,
                    events.ACTION_STALE if to is ActionStatus.STALE else events.POLICY_DENIED,
                    {"public_code": code.value, "retryable": again},
                    protected={"reason_code": reason_code},
                )
            ],
            reason_code=reason_code,
        )

    def _is_stranded(self, record: ActionRecord) -> bool:
        """Whether a proposal is older than any live attempt should be."""
        return (
            record.status is ActionStatus.PROPOSED
            and self._clock() - record.created_at > PROPOSAL_LEASE
        )

    def _expire(self, record: ActionRecord) -> ActionRecord:
        """Close an action that ran out of time, or find out that it moved on after all."""
        reason = self._ran_out(record, self._clock())
        if reason is None:
            return record
        try:
            return self._abandon(record, reason)
        except ContractViolation:
            return self._store.action(record.intent.action_id)

    def reconcile(self, action_id: str) -> ExecutionReceipt:
        """Settle an unknown or unverified action by asking the downstream system.

        Raises ``OutcomeUnknown`` while the answer is still "cannot tell", and
        ``NotExecuted`` once it is certain that nothing landed.

        Only the version that ran the action is asked, or one that names it in
        ``reconciles_versions``. Another one may look elsewhere, find nothing and say so, and
        that would free the key for a second payment. Neither its yes nor its no counts.
        """
        record = self._store.action(action_id)
        if (record.redacted and record.settled_by_person
                and record.receipt and record.receipt.verified is not True):
            raise OutcomeUnknown(
                "action: details disposed of: check the original record", action_id=action_id,
            )
        if (record.status not in (ActionStatus.UNKNOWN, ActionStatus.UNVERIFIED)
                and not record.verification_pending):
            return self._settled(record, run_id=record.intent.run_id)
        if record.landed_unverified and not record.verification_pending:
            self._still_unverified(action_id)
        name = self._registry.family(record.intent.capability)[0]
        version = record.intent.capability_version
        if not self._can_settle(name, version) and not (
            record.verification_pending and self._registry.has(name)
            and self._registry.get(name).version == version
        ):
            raise OutcomeUnknown(
                f"nothing registered can say what became of an action of {name}@{version}; "
                "register that version, or one that names it in reconciles_versions",
                action_id=action_id,
            )
        capability = self._registry.get(name)
        items = done = None
        attempt = None
        binding = record.intent.items_argument
        if binding is None:
            record, attempt = self._check_landed(record, capability, record.intent)
            landed = attempt is not None
        else:
            ids = record.intent.arguments.get(binding) if isinstance(binding, str) else None
            if not isinstance(ids, (list, tuple)) or not ids:
                raise OutcomeUnknown(
                    "action: list binding missing: restore the original intent with "
                    "items_argument set to the list name or None for a single call",
                    action_id=action_id,
                )
            items = len(ids)
            if (record.settled_by_person and record.receipt
                    and record.receipt.items_done is not None):
                # Verification cannot advance a list. Check only the item the person saw.
                item = _one_item(record.intent, binding, record.receipt.items_done)
                self._verify_again(record, capability, item, True)
                checked = self._store.action(action_id).receipt
                assert checked is not None
                return checked
            done, previous = self._approvals._done_items(record.intent)
            if done < items:
                item = _one_item(record.intent, binding, done)
                record, attempt = self._check_landed(
                    record, capability, item, items, done, previous,
                )
                if attempt is not None:
                    done += 1
            landed = done > 0
        partial = bool(done and done != items)
        to = ActionStatus.SUCCEEDED if landed else ActionStatus.NOT_EXECUTED
        if partial:
            to = ActionStatus.PART_DONE
        receipt = self._receipt(
            record.intent, capability, record, ResultClass.SUCCESS, True, attempt
        )
        gone = attempt.released if attempt else record.released
        receipt = replace(
            receipt, items=items, items_done=done,
            result_class=ResultClass.PART_DONE if partial else ResultClass.SUCCESS,
        )
        outcome: dict[str, Any] = {"landed": "part_done" if partial else landed}
        if record.verification_pending and attempt is not None:
            outcome["verified"] = True
        self._store.move_action(
            action_id,
            expected=record.status,
            to=to,
            reason_code="stopped_part_way" if partial else "",
            events=[
                self._event(
                    record.intent, events.ACTION_RECONCILED,
                    outcome,
                    protected={"reason_code": "stopped_part_way"} if partial else None,
                ),
                *self._reconciled_disclosure(record, gone, landed),
            ],
            receipt=receipt if landed else None, pending_fields={},
            created_tags=self._created_tags(record, attempt),
            **(attempt.reply if attempt else {}),
            released=gone,
            clear_labels=attempt.clear_labels if attempt else record.clear_labels,
        )
        if not landed:
            raise NotExecuted("reconciliation confirmed that nothing happened")
        return replace(receipt, output=self._masked(record, receipt.output, capability))

    @staticmethod
    def _not_checked(action_id: str, fields: Mapping[str, Any]) -> Never:
        if problem := fields.get("lost_ref"):
            raise OutcomeUnknown(f"external_ref: {problem}", action_id=action_id)
        raise OutcomeUnknown(
            "action: not checked yet: reconcile again when the verifier is available",
            action_id=action_id,
        )

    @staticmethod
    def _still_unverified(action_id: str, *, missing_result: bool = False) -> Never:
        advice = "check the record before taking further action"
        if missing_result:
            advice += ". For a reference, return CapabilityResult(external_ref=...)"
        raise OutcomeUnknown(f"action: landed but unverified: {advice}", action_id=action_id)

    def _check_landed(
        self, record: ActionRecord, capability: Capability, intent: ActionIntent,
        items: int | None = None, done: int | None = None, previous: str = "",
    ) -> tuple[ActionRecord, Attempt | None]:
        """A record can supply a lost reply. It cannot overturn a previous no."""
        result = True if record.landed_unverified else self._ask_reconciler(capability, intent)
        if result is None and not record.verification_pending:
            raise OutcomeUnknown(
                "action: the downstream system could not say whether this landed: reconcile later",
                action_id=intent.action_id,
            )
        rejected = rejected_result(record, previous)
        if result is False:
            if (record.status is ActionStatus.UNKNOWN and not rejected
                    and previous != "not_checked" and record.reason_code != "handler_returned"):
                return record, None
            if not record.verification_pending:
                self._unconfirmed(record, capability, None, result, items, done)
        attempt = None
        if (record.status is ActionStatus.UNKNOWN or record.verification_pending) and not rejected:
            record, attempt = self._verify_again(record, capability, intent, result)
            if attempt.verified is True:
                return record, attempt
            if record.landed_unverified:
                result = True
            if attempt.unchecked and result is None:
                self._not_checked(intent.action_id, attempt.pending_fields)

        self._unconfirmed(record, capability, attempt, result, items, done)

    def _verify_again(
        self, record: ActionRecord, capability: Capability, intent: ActionIntent,
        result: CapabilityResult | bool | None,
    ) -> tuple[ActionRecord, Attempt]:
        known = record.given_ref
        saved = record.receipt if record.verification_pending else None
        if saved and (record.landed_unverified or record.settled_by_person):
            # Delivery alone says nothing about the fields needed for a pending check.
            result = self._ask_reconciler(capability, intent)
        if saved:
            # Another lookup may have supplied part of this reply while we waited.
            latest = self._store.action(intent.action_id)
            if (not latest.verification_pending
                    or latest.settled_by_person != record.settled_by_person):
                raise OutcomeUnknown(
                    "action: check changed during lookup: read the record again",
                    action_id=intent.action_id,
                )
            record, saved, known = latest, latest.receipt, latest.given_ref
        attempt = self._again(record)
        attempt.capability = capability
        attempt.intent = intent
        attempt.released = record.released
        recovered = result if isinstance(result, CapabilityResult) else CapabilityResult()
        if saved:
            fields = record.pending_fields
            recovered = replace(
                recovered, output={**saved.output, **recovered.output},
                subject=fields.get("subject") if recovered.subject is None else recovered.subject,
                tenant=fields.get("tenant") if recovered.tenant is None else recovered.tenant,
                disclosed=recovered.disclosed or fields.get("disclosed", ()),
            )
        same_item = record.given_item == intent.item_index
        self._reply(attempt, recovered, known if same_item else None,
                    record.pending_fields.get("lost_ref") if same_item else None)
        self._check_result(attempt)
        self._verify_effect(attempt)
        if capability.compiled and attempt.verified:
            # Only the statement can supply the words, even after a timeout.
            attempt.output = self._delivered_words(record)
        elif attempt.result and not capability.compiled:
            if isinstance(result, CapabilityResult) and result.output:
                # Only new output needs projection. Saved fields are already masked.
                self._filter_output(attempt, record.released or frozenset(), record.obligations,
                                    output=result.output)
            if saved:
                attempt.output = {**saved.output, **attempt.output}
                attempt.clear_labels |= record.clear_labels or frozenset()
            attempt.released = self._disclosed(attempt, lookup=True)
        if record.settled_by_person and (intent.item_index is not None or attempt.unchecked):
            self._store.verify_settled(
                record, attempt.verified, self._event(record.intent, events.ACTION_RECONCILED, {}),
                pending_fields=attempt.pending_fields, output=attempt.output,
                clear_labels=attempt.clear_labels, released=attempt.released,
                disclosures=self._reconciled_disclosure(record, attempt.released, True),
                **attempt.reply,
            )
            if attempt.verified is None:
                self._not_checked(intent.action_id, attempt.pending_fields)
        return record, attempt

    def _reconciled_disclosure(
        self, record: ActionRecord, fields: frozenset[str] | None, landed: bool,
    ) -> list[EventDraft]:
        """Confirm delivery once. A later lookup can correct which fields went out."""
        if not landed:
            return []
        confirmed = record.landed_unverified or record.settled_by_person
        if confirmed and fields == record.released:
            return []
        return self._disclosure(record.intent, record.obligations, fields)

    def _unconfirmed(
        self, record: ActionRecord, capability: Capability, attempt: Attempt | None,
        result: CapabilityResult | bool | None, items: int | None, done: int | None,
    ) -> Never:
        """Keep delivery and verification separate, including when there is no reconciler."""
        intent = record.intent
        pending = attempt is not None and attempt.unchecked
        wrong = record.reason_code == "wrong_record" or bool(attempt and attempt.wrong_record)
        reason = "not_checked" if pending else "wrong_record" if wrong else "unverified"
        verified = None if pending else False
        receipt = record.receipt if attempt is None else None
        receipt = receipt or self._receipt(
            intent, capability, record, ResultClass.UNVERIFIED, verified, attempt
        )
        gone = attempt.released if attempt else record.released
        landed = True if result else None
        events_to_write = [self._event(
            intent, events.ACTION_RECONCILED, {"landed": landed, "verified": verified},
            protected={"reason_code": reason},
        )]
        if result is False and "reconciler found nothing" not in receipt.notes:
            receipt = replace(receipt, notes=(*receipt.notes, "reconciler found nothing"))
        if landed:
            receipt = replace(receipt, notes=(*receipt.notes, "landed"))
            events_to_write.extend(self._reconciled_disclosure(record, gone, landed))
        self._store.move_action(
            intent.action_id, expected=record.status, to=ActionStatus.UNVERIFIED,
            receipt=replace(receipt, items=items, items_done=done),
            pending_fields=attempt.pending_fields if attempt else {},
            created_tags=self._created_tags(record, attempt),
            **(attempt.reply if attempt else {}),
            reason_code=reason, released=gone, events=events_to_write,
            clear_labels=attempt.clear_labels if attempt else record.clear_labels,
        )
        if result is False:
            raise OutcomeUnknown(
                "action: reconciler found nothing after a reply: check the record before settling",
                action_id=intent.action_id,
            )
        if attempt and attempt.unchecked:
            self._not_checked(intent.action_id, attempt.pending_fields)
        if not landed:
            raise OutcomeUnknown(
                "action: verification failed: check the record and supply a reconciler",
                action_id=intent.action_id,
            )
        self._still_unverified(
            intent.action_id, missing_result=result is True and attempt is not None
            and not wrong and not receipt.external_ref,
        )

    def _delivered_words(self, record: ActionRecord) -> dict[str, Any]:
        """Recover the answer without calling the sender a second time."""
        intent, body = record.intent, record.delegation.body
        if (
            self._statements is None or record.redacted or intent.build != self._build
            or "text" not in (record.released or ())
            or (intent.tenant, intent.principal_id) != (body.tenant, body.principal.id)
            or not same_subject(body.subject, intent.subject)
        ):
            return {}
        try:
            # This read had to be fresh when the words were chosen.
            words = self._statements.resolve(intent, now=record.created_at)
            labels = {"text": intent.labels} if intent.labels else {}
            return self.vault(intent.run_id).protect_tree({"text": words}, labels)
        except CausewayError:
            # Lost tokens or a changed source cannot undo a confirmed delivery.
            return {}

    @staticmethod
    def _ask_reconciler(
        capability: Capability, intent: ActionIntent,
    ) -> CapabilityResult | bool | None:
        """Only a definite answer can change the action."""
        if capability.reconciler is not None:
            try:
                answer = capability.reconciler(intent, intent.idempotency_key)
            except Exception:
                answer = None  # The message may quote the record.
            if isinstance(answer, (bool, CapabilityResult)):
                return answer
            if answer is not None:
                raise OutcomeUnknown(
                    "reconciler: invalid answer: return None, False, True or a CapabilityResult",
                    action_id=intent.action_id,
                )
        return None

    @property
    def agent_clear_labels(self) -> frozenset[str]:
        """The labels the agent's model may read in clear. Everything else it gets masked."""
        return self._agent_clear_labels

    def vault(self, run_id: str) -> TokenVault:
        """The run's token vault. Tokens from one run mean nothing in another.

        A run that has ended has none. An empty one would no longer recognise the values
        the run saw, so its labels would be lost on them. That is why the guard refuses
        a new action of an ended run instead.
        """
        if self._has_ended(run_id):
            # Another process may have ended it. Then this copy goes too.
            self._vaults.pop(run_id, None)
            raise ContractViolation("this run has ended, and its tokens are gone")
        if run_id not in self._vaults:
            self._vaults[run_id] = TokenVault(
                self._signer,
                run_id,
                self._labels,
                on_label=lambda labels: self._store.add_run_labels(run_id, labels),
            )
        return self._vaults[run_id]

    def _has_ended(self, run_id: str) -> bool:
        """Read from the store each time, because another process may have ended it."""
        state = self._store.load_run(run_id)
        return state is not None and state.get("status") in ENDED

    def end_run(self, run_id: str, *, tenant: str) -> None:
        """Close what a run left open, and drop the protected values held for it.

        ``AgentRun.end`` calls this once the end is on file. Evidence and receipts do not
        need the values. Proposals go first: one that starts to wait in the meantime is
        then found among the waiting.
        """
        if not self._has_ended(run_id):
            raise ContractViolation("end the run first, with AgentRun.end")
        for status in (ActionStatus.PROPOSED, ActionStatus.WAITING):
            for record in self.actions_of(run_id, tenant=tenant, status=status):
                # It may move first. Then it started before this, or it closed itself.
                with suppress(ContractViolation):
                    self._abandon(record, "run_ended")
        self._vaults.pop(run_id, None)

    def actions_of(
        self, run_id: str, *, tenant: str, status: ActionStatus
    ) -> tuple[ActionRecord, ...]:
        """The run's actions in one state, whichever of its subagents asked for them."""
        return self._store.actions(status=status, tenant=tenant, run_id=run_id)

    def waiting_under(
        self, run_id: str, capability: str, person: Principal, key: str
    ) -> ActionIntent | None:
        """The action of this run that waits for a person under this key of the caller."""
        tag = self._key_tag(person.tenant, capability, person.id, key)
        waiting = self.actions_of(run_id, tenant=person.tenant, status=ActionStatus.WAITING)
        return next((r.intent for r in waiting if r.intent.idempotency_key == tag), None)

    def _output_vault(self, run_id: str) -> TokenVault:
        """The vault for what a finished handler returned.

        The effect has happened, so this must not fail. A run may end while its handler
        works, and then the output is masked and the values are not kept.
        """
        try:
            return self.vault(run_id)
        except StoreUnavailable:
            return self._vaults.get(run_id) or TokenVault(self._signer, run_id, self._labels)
        except CausewayError:
            return TokenVault(self._signer, run_id, self._labels)

    # -- running the steps ----------------------------------------------------

    def _run(self, attempt: Attempt, steps: Sequence[str]) -> ExecutionReceipt:
        """Run steps in order, up to a receipt."""
        with _working_on(attempt.action_id):
            self._walk(attempt, steps)
        if attempt.receipt is None:
            raise ContractViolation("the guard's steps ended without a receipt")
        return attempt.receipt

    def _walk(self, attempt: Attempt, steps: Sequence[str]) -> None:
        """Run steps in order. Whatever goes wrong before the effect is a refusal."""
        for name in steps:
            failure: CausewayError | None = None
            try:
                getattr(self, "_" + name)(attempt)
            except CausewayError as exc:
                if isinstance(exc, _FINAL_ANSWERS.get(name, ())):
                    raise
                failure = exc
            except Exception as exc:
                # A bug in a rule, a provider or a handler's output. Never a way through.
                # Only the type is kept, because the message may quote the data.
                failure = CausewayError(f"unexpected {type(exc).__name__}")
            if failure is not None:
                # Raised out here, because inside "except" Python keeps the original on
                # ``__context__``, even with "from None", and an error tracker reads it.
                raise self._stop(attempt, failure)
            if attempt.receipt is not None:
                return

    def _stop(self, attempt: Attempt, exc: CausewayError) -> CausewayError:
        """Before the effect, a failure is a refusal. After it, the outcome is unknown."""
        if attempt.status is not ActionStatus.STARTED:
            return self._refuse(attempt, exc)
        reason = exc.reason_code
        if attempt.result or attempt.reply or attempt.unchecked:
            reason = "handler_returned"
            if attempt.items_done is not None:
                # If progress landed, the open item is the next one, with no reply.
                with suppress(StoreUnavailable):
                    done, _ = self._approvals._done_items(attempt.act)
                    if done > attempt.items_done:
                        reason = exc.reason_code
        if attempt.verified is False:
            reason = "wrong_record" if attempt.wrong_record else "unverified"
        self._leave_unknown(attempt, "platform_error", reason, {"detail": str(exc)})
        return OutcomeUnknown(PublicCode.OUTCOME_UNKNOWN.value, action_id=attempt.action_id)

    def _leave_unknown(
        self, attempt: Attempt, cause: str, reason_code: str, protected: Mapping[str, Any]
    ) -> None:
        """Mark a started action unknown, if the store lets us.

        If it does not, the record still says "started", which nobody may retry. A line in
        the log says so, ``stuck`` names it, and ``recover`` or ``mark_unknown`` turns it into
        unknown. The caller hears the same either way.
        """
        try:
            self._store.move_action(
                attempt.action_id,
                expected=ActionStatus.STARTED,
                to=ActionStatus.UNKNOWN,
                events=[
                    self._event(
                        attempt.act,
                        events.ACTION_UNKNOWN,
                        {"cause": cause, **_took(attempt)},
                        protected={"reason_code": reason_code, **protected},
                    ),
                    *self._disclosure(
                        attempt.act, attempt.first_obligations, attempt.released, certain=False
                    ),
                ],
                reason_code=reason_code,
                pending_fields=attempt.pending_fields,
                **attempt.reply,  # Keep the reply on a failed close.
            )
        except Exception:
            return

    def _refuse(self, attempt: Attempt, exc: CausewayError) -> CausewayError:
        """Close the action, record the exact reason, and tell the caller very little."""
        code = public_code(exc)
        disclosed = isinstance(exc, PolicyDenied) and exc.disclosed
        waiting = attempt.status is ActionStatus.WAITING
        retryable = isinstance(
            exc,
            FactUnavailable | JudgmentUnavailable | CredentialUnavailable | StoreUnavailable,
        ) or (waiting and isinstance(exc, LimitReached))
        body = attempt.delegation.body
        protected = {
            "capability": attempt.capability_id,
            "reason_code": exc.reason_code,
            "detail": getattr(exc, "detail", str(exc)),
        }
        if attempt.authentic:
            run_id, tenant = body.run_id, body.tenant
        else:
            # Nobody has vouched for the envelope, so it does not get to write into the
            # run or the tenant it names.
            run_id = tenant = events.PLATFORM
            protected |= {"claimed_run": body.run_id, "claimed_tenant": body.tenant}
        event = EventDraft(
            domain=EventDomain.POLICY,
            event_type=events.POLICY_DENIED,
            run_id=run_id,
            tenant=tenant,
            actor="guard",
            action_id=attempt.action_id,
            payload={"public_code": code.value, "retryable": retryable},
            protected=protected,
            retention_class=self._kept_for(attempt),
        )
        try:
            self._close(attempt, exc, event, keep=waiting and retryable)
        except ContractViolation:
            # Another attempt at the same action moved it first, so it is no longer ours to
            # close. Our own failure still goes on the record, if the store lets us.
            attempt.overtaken = True
            with suppress(Exception):
                self._store.append(event)
            # If the other one got as far as starting, "refused" would be a lie about it.
            fate = self._fate(attempt.action_id)
            if fate is None or fate.status not in (ActionStatus.DENIED, ActionStatus.STALE):
                return OutcomeUnknown(PublicCode.OUTCOME_UNKNOWN.value, action_id=attempt.action_id)
            if fate.reason_code in _NEVER_STARTED:
                # We were too slow and the proposal was closed. Nobody refused it.
                code, disclosed, retryable = PublicCode.UNAVAILABLE, False, True
        except Exception:
            # The refusal is not on file, and it is still a refusal: nothing ran here.
            code, disclosed, retryable = PublicCode.UNAVAILABLE, False, True
        refusal = PolicyDenied(
            str(exc) if disclosed else code.value,
            reason_code=exc.reason_code if disclosed else code.value,
        )
        if exc.reason_code == "token_expired" and code is PublicCode.INVALID_REQUEST:
            refusal.reason_code = exc.reason_code
        if waiting and exc.reason_code in ("stale_code", "stale_version") and not retryable:
            refusal.reason_code = "stale_code"
        refusal.action_id = attempt.action_id
        refusal.public_code = code
        refusal.retryable = retryable
        return refusal

    def _kept_for(self, attempt: Attempt) -> str | None:
        """The retention class the rules give this action, known before they decide. So a
        refusal is kept as long as what it refused would have been."""
        if attempt.intent is None or attempt.capability is None:
            return None
        try:
            return self._policy.retention_class(
                intent=attempt.intent,
                delegation=attempt.delegation,
                capability=attempt.capability,
                read=attempt.read,
            )
        except Exception:
            return None  # a rule with a bug refuses the action where it decides, not here

    def _close(
        self, attempt: Attempt, exc: CausewayError, event: EventDraft, *, keep: bool
    ) -> None:
        """Write a refusal down. ``keep`` leaves an approval standing: only the world, or
        the headroom, was not there."""
        if keep or attempt.status not in (ActionStatus.PROPOSED, ActionStatus.WAITING):
            self._store.append(event)
            return
        to = _closed_as(attempt.status, exc.reason_code)
        if to is ActionStatus.STALE:
            event = self._event(
                attempt.act, events.ACTION_STALE, event.payload, protected=event.protected
            )
        self._store.move_action(
            attempt.action_id,
            expected=attempt.status,
            to=to,
            events=[event],
            reason_code=exc.reason_code,
        )

    def _unavailable(self, action_id: str) -> PolicyDenied:
        """The answer when the store cannot even be read. Nothing ran, and later may work."""
        refusal = PolicyDenied(
            PublicCode.UNAVAILABLE.value, reason_code=PublicCode.UNAVAILABLE.value
        )
        refusal.action_id, refusal.public_code = action_id, PublicCode.UNAVAILABLE
        refusal.retryable = True
        return refusal

    def _fate(self, action_id: str) -> ActionRecord | None:
        """What became of an action someone else moved, if the store can tell."""
        try:
            return self._store.action(action_id)
        except Exception:
            return None

    # -- entry steps ----------------------------------------------------------

    def _find_capability(self, attempt: Attempt) -> None:
        """Only a registered capability can run."""
        attempt.capability = self._registry.get(attempt.capability_id)

    def _check_switches(self, attempt: Attempt) -> None:
        """Refuse anything an operator has turned off, and anything of a run that ended."""
        self._check_run(attempt)
        scope = self._store.switched_off(self._switches(attempt))
        if scope is not None:
            raise PolicyDenied(f"{scope} is switched off", reason_code="kill_switch")

    def _switches(self, attempt: Attempt) -> tuple[str, ...]:
        """Every switch that stops this action. ``begin_action`` reads them once more."""
        return (
            "all",
            f"tenant:{attempt.delegation.body.tenant}",
            f"domain:{attempt.cap.domain}",
            *(f"capability:{name}" for name in self._registry.family(attempt.cap.id)),
        )

    def _verify_delegation(self, attempt: Attempt) -> None:
        """The envelope is authentic, live, for this gateway, and for this one thing."""
        self._verifier.verify(
            attempt.delegation,
            audience=self._audience,
            capability=attempt.capability_id,
            now=attempt.now,
        )
        attempt.authority_at = attempt.now
        attempt.authentic = True

    def _resolve_tokens(self, attempt: Attempt) -> None:
        """Check for a repeat as written, then restore tokens for a new proposal.

        If this happened later, limits, digests and the reviewer would all be looking
        at a placeholder.
        """
        if not attempt.cap.compiled and _TOKEN.search(canonical_json(attempt.raw_arguments)):
            self._repeat_as_written(attempt)
            if attempt.receipt is not None:
                return
        self._restore_tokens(attempt)

    def _restore_tokens(self, attempt: Attempt) -> None:
        vault = self.vault(attempt.delegation.body.run_id)
        raw = attempt.raw_arguments
        if attempt.capability_id == "say.quote" and "citation" in raw:
            # Only an exact public citation may select a page. Never substitute a
            # secret into it, even if part of the document id looks like a token.
            rest = dict(raw)
            citation = rest.pop("citation")
            attempt.arguments, attempt.argument_labels = vault.resolve_tree(rest)
            attempt.arguments["citation"] = citation
        else:
            attempt.arguments, attempt.argument_labels = vault.resolve_tree(raw)
        if matched := vault.take_silent_matches():
            body = attempt.delegation.body
            self._store.append(events.hidden_value_written(self._signer, body, matched))

    def _repeat_as_written(self, attempt: Attempt) -> None:
        """A token may have outlived this process. Only its own run can use the
        written form, and only to answer the old action, never to propose another.
        """
        body = attempt.delegation.body
        prior = self._holder(attempt)
        if (prior is None or prior.redacted or self._is_stranded(prior)
                or prior.intent.run_id != body.run_id or prior.intent.purpose != body.purpose):
            return
        written = attempt.cap.as_written(attempt.raw_arguments)
        if canonical_json(prior.written) != canonical_json(written):
            return
        attempt.intent = replace(prior.intent, action_id=attempt.action_id)
        attempt.read = prior.read_labels
        self._repeat(attempt, prior)

    def _normalise_arguments(self, attempt: Attempt) -> None:
        """Validate against the schema. Unknown arguments are refused, not dropped."""
        attempt.arguments = self._same_answer(
            attempt, lambda: attempt.cap.normalise(attempt.arguments)
        )
        attempt.argument_labels = imply_labels(
            attempt.cap, attempt.arguments, attempt.argument_labels
        )

    def _same_answer(self, attempt: Attempt, read: Callable[[], Any]) -> Any:
        """``check_labels`` will refuse a hidden value where its label may not go. If the
        value also does not fit, that must not be the answer: "invalid" for one value and
        "not permitted" for another tells the agent something about the one it holds."""
        try:
            return read()
        except Exception as exc:
            failed = exc
        # Raised out here, so that neither error is on the other's ``__context__``.
        names = {spec.name for spec in attempt.cap.arguments}
        held = {name: found for name, found in attempt.argument_labels.items() if name in names}
        check_arguments(attempt.cap, {}, held, self._labels)
        raise failed

    def _derive_intent(self, attempt: Attempt) -> None:
        """Read every value policy cares about out of the arguments themselves."""
        self._same_answer(attempt, lambda: self._read_intent(attempt))

    def _read_intent(self, attempt: Attempt) -> None:
        capability, arguments = attempt.cap, attempt.arguments
        body, bind = attempt.delegation.body, capability.bindings

        def bound(name: str | None) -> Any:
            return arguments.get(name) if name is not None else None

        subject = bound(bind.subject)
        if bind.subject is None and (capability.compiled or capability.id.startswith("memory.")):
            subject = body.subject
        # A statement binds a reference. Resolve it only after checking the source.
        resource = None if capability.compiled else bound(bind.resource)
        if capability.id.startswith("memory."):
            resource = _signed_owner(self._signer, body, arguments)
        amount = bound(bind.amount)
        fields = bound(bind.fields)
        if fields is not None and not fields:
            # A handler may read an empty list as "no filter", and the rules read "nothing".
            raise ValidationFailed("name the fields, or leave the argument out for all of them")
        attempt.intent = ActionIntent(
            build=self._build,
            items_argument=bind.items,
            destination_argument=bind.destination,
            party_arguments=frozenset(
                arg.name for arg in capability.arguments if arg.names_party is True
            ),
            non_party_arguments=frozenset(
                arg.name for arg in capability.arguments if arg.names_party is False
            ),
            action_id=attempt.action_id,
            run_id=body.run_id,
            tenant=body.tenant,
            capability=capability.id,
            capability_version=capability.version,
            arguments=arguments,
            purpose=body.purpose,
            principal_id=body.principal.id,
            salt=new_nonce(),
            resource=resource,
            subject=subject,
            destination=capability.fixed_destination or bound(bind.destination),
            amount=amount,
            currency=(bound(bind.currency) or bind.fixed_currency) if amount is not None else None,
            requested_fields=frozenset(fields) if fields is not None else None,
            labels=capability.labels.union(*attempt.argument_labels.values()),
            idempotency_key=self._scoped_key(attempt),
        )
        attempt.written = capability.as_written(attempt.raw_arguments)
        attempt.request_tag = self._request_tag(attempt)
        for old in self._registry.family(capability.id)[1:]:
            earlier = replace(attempt, capability_id=old)
            attempt.former_tags[old] = self._scoped_key(earlier), self._request_tag(earlier)

    def _request_tag(self, attempt: Attempt) -> str:
        """What was asked for, in the words it was asked in, as a keyed digest.

        Not the resolved values: then a guess typed under a used key would be answered
        as a repeat when it is right and as a conflict when it is wrong. The capability's
        version is left out, because a new version does not make an old request a new one.
        """
        body = attempt.delegation.body
        asked = self.vault(body.run_id).identify(attempt.raw_arguments)
        if attempt.capability_id == "say.quote":
            asked["citation"] = attempt.raw_arguments["citation"]
        return self._signer.tag(
            "idempotency",
            canonical_json(
                ["request", attempt.capability_id, body.purpose, attempt.cap.as_written(asked)]
            ),
        )

    def _scoped_key(self, attempt: Attempt) -> str | None:
        """The caller's key, tied to this person and capability, and unreadable.

        Two people may both use "invoice-7", and one must not be able to sit on the
        other's. The same tag goes downstream, so the other system agrees. A read has
        no key: answering it from memory would return what consent no longer allows.
        """
        body = attempt.delegation.body
        key = attempt.idempotency_key or body.idempotency_key
        if key is None and attempt.cap.compiled:
            # Use the resolved ids. Neither a tool call id nor another spelling
            # of a token makes a new delivery. Fixed words and quotations cite no
            # action, so a later conversation may use them again.
            args = attempt.arguments
            quote = attempt.cap.id == "say.quote"
            key = digest([
                attempt.cap.id.removeprefix("say."),
                args["citation"] if quote else args.get("action"),
                args["channel"], body.subject,
                None if "action" in args else body.run_id,
            ])
        if not attempt.cap.risk_tier.has_side_effect:
            return None
        if key is None or not key.strip():
            # A blank is a variable someone forgot to fill in, and every one is the same.
            return None
        return self._key_tag(body.tenant, attempt.capability_id, body.principal.id, key)

    def _key_tag(self, tenant: str, capability: str, person: str, key: str) -> str:
        # An accent typed in its other way is the same key, or it would act twice.
        return self._signer.tag("idempotency", one_spelling(canonical_json([
            self._audience, tenant, capability, person, key
        ])))

    def _match_subject(self, attempt: Attempt) -> None:
        """A run opened for one patient or customer cannot reach another's data."""
        held = attempt.delegation.body.subject
        if (held is not None and attempt.cap.bindings.subject
                and not same_subject(held, attempt.act.subject)):
            raise PolicyDenied(
                "the action is about a different subject", reason_code="subject_mismatch"
            )

    def _resolve_statement(self, attempt: Attempt) -> None:
        """Only the resolver may supply the words a compiled statement sends."""
        if not attempt.cap.compiled:
            return
        if self._statements is None:
            raise ConfigurationError(
                "statement: no resolver: register the statement when building the platform"
            )
        try:
            attempt.statement = self._statements.resolve(attempt.act, now=attempt.now)
        except PolicyDenied as refusal:
            if refusal.reason_code == "wrong_outcome":
                raise
            # The source may have expired since delivery. Confirm only the same
            # request, without rendering it again or releasing any old words.
            intent = attempt.act
            if attempt.status is not None or intent.idempotency_key is None:
                raise
            prior = self._holder(attempt)
            if not (
                prior and prior.status is ActionStatus.SUCCEEDED and not prior.redacted
                and prior.receipt and prior.receipt.external_ref
                and self._matches(attempt, prior)
            ):
                raise
            self._note_repeat(intent, prior)
            attempt.receipt = self._settled(prior, run_id=intent.run_id, whole=False)
            return
        if attempt.status is None and "action" in attempt.arguments:
            # Bind once, before policy, limits and approval. A resume keeps the signed intent.
            source = self._store.action(attempt.arguments["action"])
            attempt.intent = replace(
                attempt.act, resource=source.intent.resource,
                amount=source.intent.amount, currency=source.intent.currency,
            )

    def _check_labels(self, attempt: Attempt) -> None:
        """Protected data may only travel where the capability says it may.

        The agent's note goes to a reviewer's screen, so what is protected in it is
        masked. The reviewer sees the real values in the packet the guard writes.
        """
        intent = attempt.act
        if problem := format_problem(attempt.agent_note):
            raise PolicyDenied(f"agent note: {problem}", reason_code="hidden_character")
        if any(hit.detector is Detector.LINK for hit in detect(attempt.agent_note)):
            raise PolicyDenied(
                "agent note: links are not allowed: leave out the address",
                reason_code="link_not_allowed",
            )
        attempt.agent_note = (
            self.vault(intent.run_id)
            .view({"note": attempt.agent_note}, {}, to_agent=False, fields={"note"})
            .data["note"]
        )
        # First, so that a refusal here is kept as long as the rules for this data say.
        person = attempt.delegation.body.subject
        attempt.read, level = outbound_marks(
            self._store, intent.run_id, intent.tenant, intent.principal_id,
            person and events.subject_ref(self._signer, tenant=intent.tenant, subject=person),
            self._clock(),
        )
        detected = check_arguments(
            attempt.cap, intent.arguments, attempt.argument_labels, self._labels
        )
        if intent.destination and not attempt.cap.compiled:
            if detected:
                attempt.intent = intent = replace(intent, labels=intent.labels | detected)
            carried = self._labels.data_class(intent.labels | attempt.read)
            level = max(level, carried, key=lambda item: item.rank)
        check_egress(attempt.cap, intent.destination, attempt.argument_labels, attempt.read, level)

    def _require_key(self, attempt: Attempt) -> None:
        """A side effect without a key could not be told apart from its own retry."""
        if attempt.cap.risk_tier.has_side_effect and not attempt.act.idempotency_key:
            raise PolicyDenied(
                "an idempotency key is required", reason_code="missing_idempotency_key"
            )

    def _holder(self, attempt: Attempt) -> ActionRecord | None:
        body = attempt.delegation.body
        for name in self._registry.family(attempt.cap.id):
            # A repeat containing an expired token comes here before there is an intent.
            if attempt.intent is None:
                key = self._scoped_key(replace(attempt, capability_id=name))
            elif name == attempt.cap.id:
                key = attempt.act.idempotency_key
            else:
                key = attempt.former_tags[name][0]
            if key is None:
                return None
            held = self._store.action_by_key(
                tenant=body.tenant, capability=name, principal_id=body.principal.id, key=key,
            )
            if held:
                return held
        return None

    def _matches(self, attempt: Attempt, prior: ActionRecord) -> bool:
        intent = attempt.act
        # Compare under one name even if a later release restored the original id.
        old, tag = prior.request_tag, attempt.request_tag
        if prior.intent.capability in attempt.former_tags:
            _, tag = attempt.former_tags[prior.intent.capability]
        elif intent.capability in prior.former_tags:
            _, old = prior.former_tags[intent.capability]
        if not tag or old != tag:
            return False
        if not prior.redacted:
            return same_subject(prior.intent.subject, intent.subject)
        return prior.subject_tag == self._subject_tag(intent)

    def _answer_repeat(self, attempt: Attempt) -> None:
        """The same key again means the same action again, never a second effect."""
        intent = attempt.act
        prior = self._holder(attempt)
        if prior is not None and (
            self._is_stranded(prior)
            # In this run ``resume`` says what became of it.
            or (prior.intent.run_id != intent.run_id and self._ran_out(prior, attempt.now))
        ):
            self._expire(prior)
            # Look again: someone else may have taken the key, or moved that action on.
            prior = self._holder(attempt)
        if prior is None or prior.status in (ActionStatus.PROPOSED, ActionStatus.WAITING):
            denied = self._store.refusal(intent, attempt.request_tag)
            for name, (key, tag) in attempt.former_tags.items():
                if denied is None:
                    denied = self._store.refusal(
                        replace(intent, capability=name, idempotency_key=key), tag,
                    )
            if denied is not None:
                self._note_repeat(intent, denied)
                raise denied_by_person(denied.intent.action_id)
        if intent.idempotency_key is None:
            waiting = self._same_read_waiting(attempt)
            if waiting is not None:
                self._note_repeat(intent, waiting)
                attempt.receipt = self.resume(waiting.intent.action_id, run_id=intent.run_id)
            return

        attempt.looks_new = prior is None
        if prior is None:
            return
        if not self._matches(attempt, prior):
            raise KeyConflict("idempotency key: different request: use a new key")
        self._repeat(attempt, prior)

    def _repeat(self, attempt: Attempt, prior: ActionRecord) -> None:
        intent = attempt.act
        beyond = self._beyond(attempt, prior)
        if beyond is not None and prior.status in (ActionStatus.PROPOSED, ActionStatus.WAITING):
            raise self._refuse(attempt, beyond)
        self._note_repeat(intent, prior)
        if prior.status is ActionStatus.WAITING:
            if prior.intent.run_id != intent.run_id:
                raise KeyConflict("this action is waiting for a person in another run")
            attempt.receipt = self.resume(prior.intent.action_id, run_id=intent.run_id)
        else:
            whole = beyond is None
            if whole and attempt.statement is not None:
                # The same person can return with different roles, even in this run.
                whole = "text" in self._releases(attempt)
                if whole:
                    try:
                        self._precheck_policy(attempt)
                    except PolicyDenied:
                        whole = False
            receipt = self._settled(prior, run_id=intent.run_id, whole=whole)
            if (
                whole and attempt.statement is not None and "action" in intent.arguments
                and (prior.intent.run_id != intent.run_id or prior.intent.build != intent.build)
                and not prior.redacted and prior.receipt and "text" in prior.receipt.output
            ):
                # The resolver just checked this action. Issue fresh tokens for this run.
                vault = self.vault(intent.run_id)
                labels = {"text": intent.labels} if intent.labels else {}
                output = vault.protect_tree({"text": attempt.statement}, labels)
                mark_subject_read(self._store, intent.run_id)
                receipt = replace(receipt, output=output)
            attempt.receipt = receipt

    def _beyond(self, attempt: Attempt, prior: ActionRecord) -> PolicyDenied | None:
        """Why this caller may not have what ``prior`` asked for, or ``None`` if they may.

        A helper that holds less must not finish what a wider one asked for. Whoever holds
        at least as much may, and so may anyone who could have asked for it themselves.
        """
        body, held = attempt.delegation.body, prior.delegation.body
        if held.constraints.narrows(body.constraints) and (
            body.subject is None or same_subject(body.subject, held.subject)
        ):
            return None
        early = self._policy.precheck(
            intent=attempt.act,
            delegation=attempt.delegation,
            capability=attempt.cap,
            read=attempt.read,
            authority_at=attempt.authority_at or attempt.now,
        )
        return None if early is None else _denied(early)

    def _note_repeat(self, intent: ActionIntent, prior: ActionRecord) -> None:
        self._store.append(
            self._event(
                intent, events.ACTION_DUPLICATE, {"original_action_id": prior.intent.action_id}
            )
        )

    def _same_read_waiting(self, attempt: Attempt) -> ActionRecord | None:
        """The same read of the same run, if it already waits for a person.

        A read has no key, and a finished one is never answered from memory. But without
        this each repeat would ask people again, and none would ever finish. It has to be
        asked in the same words and under the same bounds: a helper that holds less must
        not finish what a wider one asked for.
        """
        body, intent = attempt.delegation.body, attempt.act
        if attempt.cap.risk_tier.has_side_effect:
            return None
        for record in self.actions_of(
            intent.run_id, tenant=intent.tenant, status=ActionStatus.WAITING
        ):
            held = record.delegation.body
            if (
                record.intent.idempotency_key is None
                and self._matches(attempt, record)
                and held.principal.id == body.principal.id
                and same_subject(held.subject, body.subject)
                and held.constraints == body.constraints and held.break_glass == body.break_glass
            ):
                return record
        return None

    def _open_action(self, attempt: Attempt) -> None:
        """Store the proposal. This spends the delegation's nonce.

        The same request may arrive twice in one moment, and then both found nobody with
        the key. The one that comes second here is answered as the repeat it is.
        """
        if not attempt.looks_new:
            self._propose(attempt)
            return
        for _ in range(KEY_ATTEMPTS):
            with suppress(KeyConflict):
                self._propose(attempt)
                return
            self._answer_repeat(attempt)
            if attempt.receipt is not None:
                return
            # Whoever held the key let go of it in between. So it is free to take, unless a
            # third one is faster.
        raise StoreUnavailable("others keep taking this key")

    def _undo_tags(self, intent: ActionIntent, *values: object) -> tuple[str, ...]:
        return tuple(
            events.undo_tag(self._signer.tag, intent.tenant, intent.party, value)
            for raw in values if (value := id_text(raw))
        )

    def _created_tags(self, record: ActionRecord, attempt: Attempt | None) -> frozenset[str]:
        if not attempt or not attempt.result:
            return record.created_tags
        # A later release can add an undo for a write. Keep ordinary reads out.
        if not record.compensation and not attempt.cap.risk_tier.has_side_effect:
            return record.created_tags
        # Compare the actual declared values, even when the caller gets a masked view.
        result = attempt.result
        if record.item_tags:
            # A reply for one item is not a reference for the whole list.
            return record.created_tags
        outputs = {
            f"{name}:{tag}" for name in record.output_names or ()
            for tag in self._undo_tags(record.intent, result.output.get(name))
        }
        references = self._undo_tags(record.intent, result.external_ref)
        return record.created_tags.union(outputs, references)

    @staticmethod
    def _reference_problem(ref: object) -> str | None:
        if type(ref) not in (int, str):
            return f"wrong type {type(ref).__name__}: use str() or int()"
        try:
            if len(str(ref)) <= 4300:
                return None
        except ValueError:
            pass  # The interpreter can set a lower limit on decimal conversion.
        return "id too long: supply a shorter text or integer id"

    def _reply(
        self, attempt: Attempt, result: CapabilityResult, known: str | int | None = None,
        lost_ref: str | None = None,
    ) -> None:
        """Bind a single reply before any check, display or progress write."""
        ref = known if known is not None else result.external_ref
        attempt.lost_ref = self._reference_problem(ref) if ref is not None else lost_ref
        if attempt.lost_ref:
            ref = None
        attempt.result = replace(result, external_ref=ref)
        if ref is not None or attempt.act.item_index is not None:
            attempt.reply = {"given_ref": ref, "given_item": attempt.act.item_index}

    def _propose(self, attempt: Attempt) -> None:
        intent = attempt.act
        self._store.create_action(
            ActionRecord(
                intent=intent,
                delegation=attempt.delegation,
                status=ActionStatus.PROPOSED,
                created_at=attempt.now,
                updated_at=attempt.now,
                agent_note=attempt.agent_note,
                request_tag=attempt.request_tag,
                former_tags=attempt.former_tags,
                written=attempt.written,
                written_tag=self._signer.tag(
                    "idempotency", canonical_json(["written", intent.tenant, attempt.written])
                ),
                read_labels=attempt.read,
                retention_class=self._kept_for(attempt),
                summary=attempt.cap.summary,
                touches=attempt.cap.touches,
                subject_tag=self._subject_tag(intent),
                party_tag=self._party_tag(intent),
                writes_address=not attempt.cap.address_arguments.isdisjoint(intent.arguments),
                checks_address=self._checks_address(attempt),
                requirement=attempt.cap.approval or FALLBACK_REQUIREMENT,
                tier=attempt.cap.risk_tier,
                compensation=attempt.cap.compensation_capability,
                undoes=self._registry.undoes(attempt.cap.id),
                resource_argument=attempt.cap.bindings.undo_argument,
                output_names=frozenset(o.name for o in attempt.cap.outputs),
                undo_tags=frozenset(self._undo_tags(intent, intent.resource)),
                item_tags=self._undo_tags(intent, *intent.arguments[intent.items_argument])
                if intent.items_argument else (),
                resource_tag=events.resource_tag(self._signer.tag, intent.tenant, intent.resource)
                if intent.resource is not None else "",
            ),
            [
                self._event(
                    intent,
                    events.ACTION_PROPOSED,
                    {
                        "capability": intent.capability,
                        "capability_version": intent.capability_version,
                        "risk_tier": attempt.cap.risk_tier.value,
                        "purpose": intent.purpose,
                    },
                    protected={"arguments": intent.arguments, "agent_note": attempt.agent_note},
                )
            ],
        )
        attempt.status = ActionStatus.PROPOSED

    def _precheck_policy(self, attempt: Attempt) -> None:
        """Prohibitions and scope, before any system or model is asked anything."""
        early = self._policy.precheck(
            intent=attempt.act,
            delegation=attempt.delegation,
            capability=attempt.cap,
            read=attempt.read,
            authority_at=attempt.authority_at or attempt.now,
        )
        if early is not None:
            attempt.decision = early
            raise _denied(early)

    def _gather_facts(self, attempt: Attempt) -> None:
        """Ask the systems of record what the matching rules need to know."""
        needed = self._policy.required_facts(
            intent=attempt.act,
            delegation=attempt.delegation,
            capability=attempt.cap,
            read=attempt.read,
        )
        fields = self._releases(attempt)
        attempt.facts = self._facts.gather(needed, attempt.act, fields=fields, now=attempt.now)
        attempt.references.clear()
        for spec in attempt.cap.arguments:
            if spec.resolves is None or spec.name not in attempt.arguments:
                continue
            value = attempt.arguments[spec.name]
            for ref in value if isinstance(value, (list, tuple)) else (value,):
                self._resolve_reference(attempt, spec.resolves, ref, fields)

    def _resolve_reference(
        self, attempt: Attempt, name: str, value: str, fields: frozenset[str]
    ) -> None:
        """A yes for another id, even from the right provider, answers nothing here."""
        intent = replace(attempt.act, resource=value)
        condition = FactCondition(name)
        parent = attempt.act.resource
        found = self._facts.gather(
            (condition,), intent, fields=fields, now=attempt.now, parent_resource=parent
        )
        request = fact_request(
            name, intent, fields=fields, now=attempt.now, parent_resource=parent
        )
        fact = found.get(name)
        if fact is None or not condition.met_by(fact, request):
            raise PolicyDenied(
                f"{name}: reference unresolved: supply an id your records confirm",
                reason_code="reference_unresolved",
            )
        attempt.references.append(fact)

    def _releases(self, attempt: Attempt) -> frozenset[str]:
        """Every field this action may give out, also when the caller named none."""
        return self._policy.released_fields(
            intent=attempt.act,
            delegation=attempt.delegation,
            capability=attempt.cap,
            read=attempt.read,
        )

    def _decide_without_model(self, attempt: Attempt) -> None:
        """If the rules already say no, no data goes to a judgment model."""
        self._evaluate(attempt, signals=None)

    def _ask_guardrail_judge(self, attempt: Attempt) -> None:
        """Look for injection and leakage. The guard asks; the caller cannot skip it."""
        advice = {k: v for k, v in attempt.advice.items() if k in TIGHTENING_ADVICE}
        if attempt.cap.compiled or (
            not attempt.cap.risk_tier.has_side_effect and attempt.act.destination is None
        ):
            # No judge is needed for a plain read, but a stated concern still counts.
            attempt.signals = advice
            return
        intent = attempt.act
        vault = self.vault(intent.run_id)
        judge = self._models.judge_for(
            RunContext(
                run_id=intent.run_id,
                tenant=intent.tenant,
                actor=attempt.delegation.body.workload.service,
                principal_id=intent.principal_id,
                purpose=intent.purpose,
                risk_tier=attempt.cap.risk_tier,
                subject=intent.subject,
            ),
            vault,
            attempt.argument_labels,
            written_by_agent=True,
        )
        reading = read_guardrails(
            judge,
            {
                "capability": intent.capability,
                "destination": intent.destination,
                "arguments": dict(intent.arguments),
            },
            egress_destination=intent.destination,
            egress_permitted_class=self._labels.data_class(attempt.cap.labels).value,
            propose_risk_tier=True,
        )
        attempt.signals = {**advice, **reading.signals}

    def _decide_with_signals(self, attempt: Attempt) -> None:
        """The full decision. Signals can turn a yes into a review or a no."""
        self._evaluate(attempt, signals=attempt.signals)
        ruling = attempt.ruling
        attempt.first_obligations = frozenset(o.value for o in ruling.obligations)
        self._store.append(
            self._event(
                attempt.act,
                events.POLICY_EVALUATED,
                {
                    "decision_id": ruling.decision_id,
                    "effect": ruling.effect.value,
                    "policy_version": ruling.policy_version,
                    "tier_reached": ruling.tier_reached.value,
                },
                protected=_grounds(ruling),
            )
        )

    def _discharge_obligations(self, attempt: Attempt) -> None:
        """Meet every condition that needs no one else, and refuse any unknown one."""
        for obligation in sorted(attempt.ruling.obligations):
            handler = self._static.get(obligation)
            if handler is not None:
                handler(attempt)
            elif obligation not in self.HANDLED_LATER:
                raise PolicyDenied(
                    f"no code enforces {obligation}", reason_code="unenforceable_obligation"
                )

    @staticmethod
    def _checks_address(attempt: Attempt) -> bool:
        labels = attempt.cap.labels if attempt.cap.compiled else attempt.act.labels | attempt.read
        return Touches.MONEY in attempt.cap.touches or bool(attempt.act.destination and labels)

    def _require_approval(self, attempt: Attempt) -> None:
        """Stop here and wait for people, when policy asks for people."""
        ruling = attempt.ruling
        dual = Obligation.REQUIRE_DUAL_CONTROL in ruling.obligations
        changes = (
            self._store.address_warnings(
                attempt.action_id, attempt.now, self._registry.address_undos
            )
            if self._checks_address(attempt) else ()
        )
        if not (
            changes or dual
            or ruling.effect is Effect.REVIEW
            or Obligation.REQUIRE_HUMAN_APPROVAL in ruling.obligations
        ):
            return
        self._check_run(attempt)
        if Touches.MONEY in attempt.cap.touches:
            self._store.check_payment(attempt.act)
        self._check_headroom(attempt)
        item = self._approvals.prepare(
            intent=attempt.act,
            capability=attempt.cap,
            decision=ruling,
            quorum=2 if dual else 1,
            agent_note=attempt.agent_note,
            now=attempt.now,
            preview=self._preview(attempt),
            releases=self._releases(attempt),
            excluded=self._conflicted(attempt),
            address_changes=changes,
            read_before=self.read_before(attempt.act.run_id, attempt.act.tenant),
            emergency=self._emergency(attempt),
        )
        self._store.move_action(
            attempt.action_id,
            expected=ActionStatus.PROPOSED,
            to=ActionStatus.WAITING,
            events=[
                self._event(
                    attempt.act,
                    events.APPROVAL_REQUESTED,
                    {
                        "approval_id": item.approval_id,
                        "queue": item.requirement.queue,
                        "quorum": item.requirement.quorum,
                    },
                )
            ],
            approval=item,
            signals=attempt.signals,
            policy_version=ruling.policy_version,
            decision_id=ruling.decision_id,
            obligations=attempt.first_obligations or frozenset(),
        )
        raise ApprovalRequired(
            PublicCode.NEEDS_APPROVAL.value,
            run_id=attempt.act.run_id,
            action_id=attempt.action_id,
            approval_id=item.approval_id,
        )

    # -- commit steps ---------------------------------------------------------

    def _reverify_authority(self, attempt: Attempt) -> None:
        """The envelope must have been good when the action was proposed.

        An approval can take hours and an envelope lives for minutes, so on a resume
        the approval carries the authority forward. The signature still has to hold.
        The clock is read again here: a judge may have taken seconds, a person hours.
        """
        attempt.now = self._clock()
        self._verifier.verify(
            attempt.delegation,
            audience=self._audience,
            capability=attempt.capability_id,
            now=attempt.authority_at or attempt.now,
        )
        if attempt.cap.version != attempt.act.capability_version:
            raise PolicyDenied("the capability changed version", reason_code="stale_version")

        if (
            attempt.act.build != self._build
            or attempt.act.items_argument != attempt.cap.bindings.items
        ):
            raise PolicyDenied(
                "approval: the build changed: propose the action again", reason_code="stale_code"
            )

    def _recheck_approval(self, attempt: Attempt) -> None:
        """Count the votes again, now, just before spending them."""
        if attempt.approval_id is None:
            return
        tally = count_votes(self._store, self._signer, attempt.approval_id, now=attempt.now)
        if tally.item.action_digest != attempt.act.digest:
            raise PolicyDenied("the approval is for another action", reason_code="digest_mismatch")
        if tally.standing is Standing.PENDING:
            raise ApprovalRequired(
                PublicCode.NEEDS_APPROVAL.value,
                run_id=attempt.act.run_id,
                action_id=attempt.action_id,
                approval_id=attempt.approval_id,
            )
        if tally.standing is not Standing.APPROVED:
            raise PolicyDenied(
                f"approval {tally.standing.value}", reason_code=f"approval_{tally.standing.value}"
            )
        approvers = {person_key(vote.approver_id) for vote in tally.votes}
        if approvers.intersection(map(person_key, self._conflicted(attempt))):
            raise PolicyDenied(
                "an approver has since done a conflicting step", reason_code="separation_of_duties"
            )
        if set(tally.item.packet.releases) != self._releases(attempt):
            raise PolicyDenied("what would be released has changed", reason_code="stale_preview")
        if not attempt.cap.compiled and dict(tally.item.packet.preview) != self._preview(attempt):
            raise PolicyDenied("what was approved has changed", reason_code="stale_preview")
        if attempt.cap.compiled or attempt.cap.preview is not None:
            attempt.preview = dict(tally.item.packet.preview)

    def _recheck_world(self, attempt: Attempt) -> None:
        """Read the facts again and decide again, on today's rules.

        Consent can be withdrawn while an approval waits. A denial now, or a demand
        the first decision did not make, means people approved a different situation.
        """
        if attempt.cap.compiled:
            self._resolve_statement(attempt)
            preview = self._preview(attempt)
            if attempt.approval_id is not None and attempt.preview != preview:
                raise PolicyDenied(
                    "statement: words changed: ask for approval again", reason_code="stale_preview"
                )
            attempt.preview = preview
        self._gather_facts(attempt)
        self._evaluate(attempt, signals=attempt.signals)
        ruling = attempt.ruling
        if attempt.approval_id is not None:
            item, _, _ = self._store.approval(attempt.approval_id)
            if ruling.waived_facts - set(item.packet.waived_facts):
                raise PolicyDenied(
                    "the approvers were not told that a check is skipped",
                    reason_code="stale_decision",
                )
            asked, now = item.requirement, attempt.cap.approval or FALLBACK_REQUIREMENT
            quorum = 2 if Obligation.REQUIRE_DUAL_CONTROL in ruling.obligations else 1
            if asked.quorum < max(quorum, now.quorum) or not asked.authority <= now.authority:
                raise PolicyDenied(
                    "more people, or others, have to approve this now",
                    reason_code="stale_decision",
                )
        added = {o.value for o in ruling.obligations} - (attempt.first_obligations or frozenset())
        if added:
            raise PolicyDenied(
                f"policy now also requires {sorted(added)}", reason_code="stale_decision"
            )
        if ruling.effect is Effect.REVIEW and attempt.approval_id is None:
            raise PolicyDenied("policy now requires a person", reason_code="stale_decision")
        self._discharge_obligations(attempt)

    def _commit_start(self, attempt: Attempt) -> None:
        """The point of no return, in one transaction.

        Checks once more all that may have changed since the decision, spends the approval,
        takes the limit headroom, and writes that the action started, before it does.
        """
        ruling = attempt.ruling
        if attempt.status is None:
            raise ContractViolation("an action must be stored before it starts")
        attempt.released = self._releases(attempt)
        if ruling.permitted_fields is not None:
            attempt.released &= ruling.permitted_fields
        # Recovery has the record, not the grant. Keep any narrower field limit.
        if attempt.grant is not None and attempt.grant.fields is not None:
            attempt.released &= attempt.grant.fields
        record = self._store.begin_action(
            attempt.action_id,
            expected=attempt.status,
            approval_id=attempt.approval_id,
            conditions=StartConditions(
                clock=self._clock,
                switches=self._switches(attempt),
                conflicts_with=self._conflicts(attempt.cap),
                limits=tuple(self._limit_checks(attempt.cap, attempt.act)),
                grant_expires_at=attempt.grant.expires_at if attempt.grant else None,
                facts_expire_at=self._facts_expire_at(attempt),
                build=self._build,
                release=self._release if attempt.cap.risk_tier.has_side_effect else None,
                waiver_ends_at=ruling.waiver_ends_at,
                undo_names=self._registry.undo_names,
                address_undos=self._registry.address_undos,
            ),
            event=self._event(
                attempt.act,
                events.ACTION_STARTED,
                {
                    "capability": attempt.cap.id,
                    "decision_id": ruling.decision_id,
                    **({"waiver": ruling.waiver} if ruling.waiver is not None else {}),
                },
                # The receipt names this decision, and it is not the one from before the
                # wait. So what it rests on goes on file with the start, or not at all.
                protected=_grounds(ruling),
            ),
            policy_version=ruling.policy_version,
            decision_id=ruling.decision_id,
            signals=attempt.signals,
            obligations=attempt.first_obligations or frozenset(),
            retention_class=ruling.retention_class,
            released=attempt.released,
        )
        attempt.status = ActionStatus.STARTED
        attempt.now = record.updated_at
        attempt.approvers = record.approvers
        if attempt.grant is not None:
            attempt.grant = replace(attempt.grant, approvers=record.approvers)

    def _facts_expire_at(self, attempt: Attempt) -> datetime | None:
        """When the first fact this decision used stops being fresh enough."""
        ends = [f.expires_at for f in attempt.references if f.expires_at is not None]
        needed = self._policy.required_facts(
            intent=attempt.act,
            delegation=attempt.delegation,
            capability=attempt.cap,
            read=attempt.read,
        )
        for condition in selected(
            needed, attempt.facts, attempt.act, self._releases(attempt), attempt.now
        ):
            fact = attempt.facts.get(condition.name)
            if fact is None:
                continue
            if fact.expires_at is not None:
                ends.append(fact.expires_at)
            if condition.max_age is not None:
                # Exactly at the limit is still fresh, here as in ``met_by``.
                ends.append(fact.observed_at + condition.max_age + timedelta(microseconds=1))
        return min(ends, default=None)

    def _check_run(self, attempt: Attempt) -> None:
        """An ended run acts no more, whichever process ended it."""
        if self._has_ended(attempt.delegation.body.run_id):
            raise PolicyDenied("this run has ended", reason_code="run_ended")

    def _recheck_switches(self, attempt: Attempt) -> None:
        """The last look before the effect. A switch or the end of the run may be new."""
        self._check_switches(attempt)

    def _mint_credential(self, attempt: Attempt) -> None:
        """Only now, with every yes in hand, does a usable credential exist."""
        intent = attempt.act
        if (name := attempt.act.items_argument) is not None:
            intent = _one_item(intent, name, 0)
        attempt.grant = self._grant(attempt, intent, attempt.now)

    def _grant(
        self, attempt: Attempt, intent: ActionIntent, now: datetime
    ) -> CredentialGrant:
        ruling = attempt.ruling
        fields = frozenset(spec.name for spec in attempt.cap.outputs)
        if ruling.permitted_fields is not None:
            fields &= ruling.permitted_fields
        if attempt.act.requested_fields is not None:
            fields &= attempt.act.requested_fields
        grant: CredentialGrant | None = None
        fault = "no grant"
        try:
            grant = self._credentials.mint(
                intent=intent,
                capability=attempt.cap,
                fields=fields,
                audience=self._audience,
                now=now,
            )
        except Exception as exc:
            fault = type(exc).__name__
        if grant is None:
            raise CredentialUnavailable(f"broker failed: {fault}")
        check_grant(grant, intent, fields, self._audience, now)
        self._require_words(attempt, grant.fields)
        return replace(grant, preview=attempt.preview, approvers=attempt.approvers)

    def _run_handler(self, attempt: Attempt) -> None:
        """Do it. Anything but a clean answer leaves the outcome unknown."""
        if attempt.grant is None:
            raise ContractViolation("no credential was minted")
        if attempt.cap.handler is None:
            raise ContractViolation("a prohibited capability has nothing to run")
        if (name := attempt.act.items_argument) is not None:
            self._run_items(attempt, name)
            return
        if self._clock() >= attempt.grant.expires_at:
            # The start is on file and nothing was sent, so this much is certain.
            self._did_not_run(attempt, CredentialUnavailable("the credential ran out"))
        if refused := self._invoke(attempt):
            self._did_not_run(attempt, refused)

    def _invoke(self, attempt: Attempt) -> NotExecuted | None:
        assert attempt.cap.handler is not None and attempt.grant is not None
        refused: NotExecuted | None = None
        returned = False
        begun = time.monotonic()  # the wall clock can be set while the handler works
        try:
            try:
                result = attempt.cap.handler(attempt.act, attempt.grant)
                returned = True
            finally:
                attempt.duration_ms = max(1, math.ceil((time.monotonic() - begun) * 1000))
            if not isinstance(result, CapabilityResult):
                raise TypeError("a handler must return a CapabilityResult")
        except NotExecuted as exc:
            refused = exc
        except BaseException as exc:
            self._leave_unknown(
                attempt,
                "handler_error",
                "handler_returned" if returned else "handler_error",
                {"error": type(exc).__name__, "detail": str(exc)},
            )
            if not isinstance(exc, Exception):
                raise
        else:
            self._reply(attempt, result)
            return None
        if refused is not None:
            return refused
        raise OutcomeUnknown(PublicCode.OUTCOME_UNKNOWN.value, action_id=attempt.action_id)

    def _run_items(self, attempt: Attempt, name: str) -> None:
        """Only the parent owns the start and receipt. Each call gets one id and key."""
        attempt.items_done = 0
        for index in range(len(attempt.act.arguments[name])):
            intent = _one_item(attempt.act, name, index)
            attempt.reply = {}
            item = replace(attempt, intent=intent, duration_ms=None)
            stop: CausewayError | None = None
            try:
                self._check_switches(item)
                if index:
                    item.grant = self._grant(item, intent, self._clock())
                    # The broker can take long enough for an operator to stop the run.
                    self._check_switches(item)
                if item.grant is None or self._clock() >= item.grant.expires_at:
                    raise CredentialUnavailable("the credential ran out")
            except (PolicyDenied, CredentialUnavailable) as exc:
                stop = exc
            if stop is None:
                if index:
                    self._store.start_item(intent.action_id, self._clock())
                stop = self._invoke(item)
                if stop is None:
                    # Keep the reply until the progress event is safe.
                    attempt.reply = item.reply
                    attempt.result = item.result
                    self._check_result(item)
                    self._verify_effect(item)
                    if item.verified is not True:
                        # Even the progress write can fail. Keep the no for recovery.
                        attempt.wrong_record = item.wrong_record
                        attempt.verified = item.verified
                        attempt.unchecked = item.unchecked
                        attempt.pending_fields = item.pending_fields
                outcome = "not_done" if stop else "done" if item.verified else "unverified"
                if item.unchecked:
                    outcome = "not_checked"
                self._store.append(self._event(
                    intent, events.ITEM_DONE,
                    {"index": index, "outcome": outcome, **_took(item)},
                    protected={"item": intent.item},
                    retention_class=attempt.ruling.retention_class,
                ), **item.reply)
                attempt.result = None
                if item.duration_ms is not None:
                    attempt.duration_ms = (attempt.duration_ms or 0) + item.duration_ms
            if stop is not None:
                if not index:
                    self._did_not_run(attempt, stop)
                attempt.stopped = stop.reason_code
                break
            if item.verified is not True:
                return
            attempt.items_done = index + 1
        attempt.verified = True

    def _check_result(self, attempt: Attempt) -> None:
        """A wrong read releases nothing. A wrong write may already have landed."""
        result = attempt.result
        if result is None:
            return
        read = not attempt.cap.risk_tier.has_side_effect
        subject_needed = read and attempt.cap.bindings.subject is not None
        tenant_needed = read and attempt.act.tenant != self._single_tenant
        wrong = []
        if (subject_needed and result.subject is None) or (
            result.subject is not None and not same_subject(attempt.act.subject, result.subject)
        ):
            wrong.append("subject")
        if (tenant_needed and result.tenant is None) or (
            result.tenant is not None and result.tenant != attempt.act.tenant
        ):
            wrong.append("tenant")
        if wrong:
            if read and attempt.status is ActionStatus.STARTED:
                fields = ", ".join(f"{name}=record.{name}" for name in wrong)
                self._did_not_run(attempt, PolicyDenied(
                    f"record: {' and '.join(wrong)} missing or different: "
                    f"return CapabilityResult({fields})",
                    reason_code="wrong_record",
                ))
            attempt.wrong_record = True
            attempt.result = None
            attempt.verified = False

    def _verify_effect(self, attempt: Attempt) -> None:
        """Ask whether it landed. "No error" is not the same as "it happened"."""
        if attempt.cap.verifier is None or attempt.result is None:
            return
        try:
            answer = attempt.cap.verifier(attempt.act, attempt.result)
        except Exception:
            answer = None
        if attempt.lost_ref and answer is False:
            answer = None  # It never saw the id that was given. A lookup can still supply one.
        attempt.unchecked = not isinstance(answer, bool)
        attempt.verified = None if attempt.unchecked else answer
        if attempt.unchecked:
            result = attempt.result
            attempt.pending_fields = {
                "subject": result.subject, "tenant": result.tenant, "disclosed": result.disclosed,
                "lost_ref": attempt.lost_ref,
            }

    def _release_output(self, attempt: Attempt) -> None:
        """Give back declared, permitted fields, with protected values masked."""
        if attempt.grant is not None:
            self._filter_output(attempt, attempt.grant.fields, attempt.ruling.obligations)

    def _filter_output(
        self, attempt: Attempt, fields: frozenset[str] | None, obligations: frozenset[str],
        *, output: dict[str, Any] | None = None,
    ) -> None:
        if attempt.result is None:
            return
        released, _ = project_output(
            attempt.cap, attempt.result.output if output is None else output,
            fields, attempt.act.requested_fields,
        )
        released, attempt.hidden_removed = visible(released)
        by_field = {s.name: s.label for s in attempt.cap.outputs if s.label and s.name in released}
        clear = self._agent_clear_labels
        if Obligation.REDACT_PROTECTED_FIELDS in obligations:
            clear = frozenset()
        vault = self._output_vault(attempt.act.run_id)
        sent = vault.typed_in(attempt.written, attempt.act.arguments)
        shown = vault.view(released, by_field, clear=clear, typed=sent, fields=released.keys())
        if released:
            mark_subject_read(self._store, attempt.act.run_id)
        attempt.output, attempt.clear_labels = shown.data, shown.clear
        if shown.clear:
            self._store.add_run_labels(attempt.act.run_id, shown.clear)

    @staticmethod
    def _disclosed(attempt: Attempt, *, lookup: bool = False) -> frozenset[str] | None:
        """Without an answer from the sender, keep what the rules allowed."""
        if attempt.result and attempt.result.disclosed:
            return frozenset(attempt.result.disclosed)
        if lookup:
            return attempt.released  # A lookup result is not a list of fields sent.
        if attempt.output or attempt.act.destination is None:
            return frozenset(attempt.output)
        return attempt.released

    def _record_outcome(self, attempt: Attempt) -> None:
        """Close the action and write the receipt, with any disclosure entry."""
        intent, ruling = attempt.act, attempt.ruling
        confirmed = attempt.verified is not False and not attempt.unchecked
        record = self._store.action(attempt.action_id)
        receipt = self._receipt(
            intent,
            attempt.cap,
            record,
            ResultClass.SUCCESS if confirmed else ResultClass.UNVERIFIED,
            attempt.verified,
            attempt,
        )
        retention = (
            ruling.retention_class if Obligation.RETAIN_AS_RECORD in ruling.obligations else None
        )
        detail: dict[str, Any] = {
            "external_ref": receipt.external_ref,
            "approvers": attempt.approvers,
            "fields": sorted(attempt.output),
        }
        if attempt.hidden_removed:
            detail["hidden_removed"] = attempt.hidden_removed
        if Obligation.EMIT_ENHANCED_EVIDENCE in ruling.obligations:
            detail["output"] = attempt.output
            detail["facts"] = [f"{f.name}={f.holds}:{f.ref}" for f in ruling.facts]
        status = ActionStatus.SUCCEEDED if confirmed else ActionStatus.UNVERIFIED
        kind = events.ACTION_SUCCEEDED if confirmed else events.ACTION_UNVERIFIED
        payload: dict[str, Any] = {"capability": intent.capability, "verified": attempt.verified}
        reason = "wrong_record" if attempt.wrong_record else ""
        if attempt.unchecked:
            reason = "not_checked"
        if (name := attempt.act.items_argument) is not None:
            receipt = replace(
                receipt, items=len(intent.arguments[name]), items_done=attempt.items_done,
            )
            if attempt.stopped is not None:
                receipt = replace(receipt, result_class=ResultClass.PART_DONE)
                status, kind = ActionStatus.PART_DONE, events.ACTION_PART_DONE
                payload = {
                    "capability": intent.capability,
                    "items_done": receipt.items_done,
                    "items": receipt.items,
                }
                reason = "stopped_part_way"
                detail["cause"] = attempt.stopped
        if reason:
            detail["reason_code"] = reason
        closing = [
            self._event(
                intent,
                kind,
                {**payload, **_took(attempt)},
                protected=detail,
                retention_class=retention,
            )
        ]
        gone = self._disclosed(attempt)
        closing += self._disclosure(
            intent,
            attempt.first_obligations,
            gone,
            certain=confirmed,
            retention_class=retention,
        )
        self._store.move_action(
            attempt.action_id,
            expected=ActionStatus.STARTED,
            to=status,
            events=closing,
            receipt=receipt, pending_fields=attempt.pending_fields,
            created_tags=self._created_tags(record, attempt),
            **attempt.reply,
            released=gone,
            clear_labels=attempt.clear_labels,
            reason_code=reason,
        )
        if attempt.unchecked:
            self._not_checked(attempt.action_id, attempt.pending_fields)
        if not confirmed:
            raise OutcomeUnknown(PublicCode.OUTCOME_UNKNOWN.value, action_id=attempt.action_id)
        attempt.receipt = receipt

    # -- obligations that need no one else ------------------------------------

    def _need_key(self, attempt: Attempt) -> None:
        if not attempt.act.idempotency_key:
            raise PolicyDenied(
                "an idempotency key is required", reason_code="missing_idempotency_key"
            )

    def _need_step_up(self, attempt: Attempt) -> None:
        principal = attempt.delegation.body.principal
        proven = principal.authenticated_at
        asked = attempt.authority_at or attempt.now
        if (
            principal.auth_strength < AuthStrength.STEP_UP
            or proven is None
            or not proven <= asked <= proven + self._policy.step_up_window
        ):
            raise PolicyDenied(
                "a fresh step-up sign-in is required", reason_code="step_up_required"
            )

    def _need_attestation(self, attempt: Attempt) -> None:
        if not attempt.delegation.body.workload.attested:
            raise PolicyDenied("the workload is not attested", reason_code="workload_not_attested")

    def _conflicts(self, cap: Capability) -> frozenset[str]:
        return frozenset(
            alias for name in cap.conflicts_with for alias in self._registry.family(name)
        )

    def _need_compensation(self, attempt: Attempt) -> None:
        if attempt.cap.compensation_capability is None:
            raise PolicyDenied("no compensation is declared", reason_code="missing_compensation")

    def _need_verifier(self, attempt: Attempt) -> None:
        if attempt.cap.verifier is None:
            raise PolicyDenied("no verifier is declared", reason_code="missing_verifier")

    def _need_separation(self, attempt: Attempt) -> None:
        """Whoever set up the payee may not also release the payment."""
        if attempt.act.resource is None or not attempt.cap.conflicts_with:
            raise PolicyDenied("nothing to separate on", reason_code="separation_of_duties")
        if person_key(attempt.act.principal_id) in map(person_key, self._conflicted(attempt)):
            raise PolicyDenied(
                "the same person did a conflicting step", reason_code="separation_of_duties"
            )

    def _conflicted(self, attempt: Attempt) -> frozenset[str]:
        """Everyone who asked for, or approved, a conflicting step on this resource."""
        return self._store.people_behind(attempt.action_id, self._conflicts(attempt.cap))

    # -- helpers --------------------------------------------------------------

    def _evaluate(self, attempt: Attempt, *, signals: Mapping[str, float] | None) -> None:
        """Run the engine and stop on a denial."""
        attempt.decision = self._policy.evaluate(
            intent=attempt.act,
            delegation=attempt.delegation,
            capability=attempt.cap,
            read=attempt.read,
            facts=attempt.facts,
            signals=signals,
            now=attempt.now,
            authority_at=attempt.authority_at or attempt.now,
        )
        if attempt.references:
            attempt.decision = replace(
                attempt.decision, facts=(*attempt.decision.facts, *attempt.references)
            )
        if attempt.decision.effect is Effect.DENY:
            raise _denied(attempt.decision)

        self._require_words(attempt, attempt.decision.permitted_fields)

    @staticmethod
    def _require_words(attempt: Attempt, fields: frozenset[str] | None) -> None:
        # Before approval, again after a wait, and after the broker narrows the grant.
        if attempt.cap.compiled and fields is not None and "text" not in fields:
            raise PolicyDenied(
                f"{attempt.cap.id}: reply excluded: permit 'text' in both policy and grant",
                reason_code="statement_text_refused",
            )

    def _did_not_run(self, attempt: Attempt, cause: Exception) -> None:
        """Close a started action that certainly had no effect."""
        reason = getattr(cause, "reason_code", "not_executed")
        self._store.move_action(
            attempt.action_id,
            expected=ActionStatus.STARTED,
            to=ActionStatus.NOT_EXECUTED,
            events=[
                self._event(
                    attempt.act,
                    events.ACTION_NOT_EXECUTED,
                    _took(attempt),
                    protected={"reason_code": reason, "detail": str(cause)},
                )
            ],
            reason_code=reason,
            **attempt.reply,
        )
        raise NotExecuted("the action did not run")

    def _limits(self, cap: Capability) -> Iterator[tuple[Limit, bool]]:
        """A return can put back the same units even without a limit of its own."""
        originals = [c for c in self._registry.all() if c.compensation_capability == cap.id]
        units = {limit.of for limit in cap.limits if limit.of}
        for limit in cap.limits:
            reverse = any(
                c.id != cap.compensation_capability and (
                    (limit.max_amount is not None and c.bindings.amount is not None)
                    or (limit.of and any(other.of == limit.of for other in c.limits))
                )
                for c in originals
            )
            yield limit, reverse
        integers = {arg.name for arg in cap.arguments if arg.type is ArgumentType.INTEGER}
        for original in originals:
            for limit in original.limits:
                if limit.of and limit.of in integers and limit.of not in units:
                    units.add(limit.of)
                    # Only what is still out bounds this one. Its own limits come from above.
                    # A return can only meet what this subject got, so read no one else's.
                    scope = LimitScope.SUBJECT if cap.bindings.subject else LimitScope.TENANT
                    yield replace(limit, scope=scope, max_count=None,
                                  max_total=sys.maxsize), True

    def _limit_checks(self, capability: Capability, intent: ActionIntent) -> list[LimitCheck]:
        keys = {
            LimitScope.PRINCIPAL: intent.principal_id,
            LimitScope.SUBJECT: intent.subject,
            LimitScope.RESOURCE: intent.resource,
            LimitScope.TENANT: intent.tenant,
        }
        checks = []
        for limit, reverse in self._limits(capability):
            if limit.of and limit.of not in intent.arguments:
                continue
            if limit.currency not in (None, intent.currency):
                continue  # registration saw to it that this currency has its own
            key = keys[limit.scope]
            if key is None:
                raise LimitReached("a limited value is missing, so the limit cannot be checked")
            shared = limit.scope is LimitScope.RESOURCE and limit.max_amount is not None
            checks.append(
                LimitCheck(
                    limit=limit,
                    tenant=intent.tenant,
                    capability=None if shared else capability.id,
                    formerly=() if shared else self._registry.family(capability.id)[1:],
                    key=key,
                    amount=Decimal(intent.arguments[limit.of]) if limit.of else intent.amount,
                    currency=None if limit.of else intent.currency,
                    action_id=intent.action_id,
                    return_only=reverse,
                    party=intent.party if limit.scope is LimitScope.SUBJECT else None,
                )
            )
        return checks

    def _preview(self, attempt: Attempt) -> dict[str, str]:
        """What the reviewer must read, fetched from the system that holds it."""
        if attempt.cap.compiled:
            if not isinstance(attempt.statement, str) or not attempt.statement.strip():
                raise PolicyDenied(
                    "statement: no words: supply a statement with text", reason_code="value_missing"
                )
            if problem := format_problem(attempt.statement):
                raise PolicyDenied(f"statement: {problem}", reason_code="hidden_character")
            return {"text": attempt.statement}
        if attempt.cap.preview is None:
            return {}
        fault = ""
        shown: Mapping[str, str] = {}
        try:
            shown = attempt.cap.preview(attempt.act)
        except Exception as exc:
            fault = type(exc).__name__
        if fault:
            raise FactUnavailable(f"the material to review could not be read ({fault})")
        for name, text in shown.items():
            if problem := format_problem(str(name)) or format_problem(str(text)):
                raise PolicyDenied(f"preview: {problem}", reason_code="hidden_character")
        return {str(name): str(text) for name, text in shown.items()}

    def _check_headroom(self, attempt: Attempt) -> None:
        """Do not ask people to approve what a limit will refuse.

        Advice only, but the same sum as the check that counts, so the two never disagree on
        a rounding. That one happens inside ``begin_action``, because another action can take
        the headroom while this one waits.
        """
        for check in self._limit_checks(attempt.cap, attempt.act):
            spent, count = self._store.spend(
                [check], now=attempt.now, undo_names=self._registry.undo_names,
            )[check.key]
            check_headroom(check, spent, count)

    def _disclosure(
        self,
        intent: ActionIntent,
        obligations: frozenset[str] | None,
        fields: frozenset[str] | None,
        *,
        certain: bool = True,
        retention_class: str | None = None,
    ) -> list[EventDraft]:
        """The entry for "who received this person's data?", when policy asks for one.

        Written for an unknown outcome too, marked uncertain. A release that timed out
        may have arrived, and the person it is about is owed the answer either way.
        ``fields`` is what went out, or what the rules let out while nobody knows.
        """
        if Obligation.RECORD_DISCLOSURE.value not in (obligations or ()):
            return []
        return [
            self._event(
                intent,
                events.DISCLOSURE_RECORDED,
                {"purpose": intent.purpose, "certain": certain},
                protected={
                    "subject": intent.subject,
                    "recipient": intent.destination or intent.principal_id,
                    "what": sorted(self._gone_out(intent, fields)),
                },
                retention_class=retention_class,
            )
        ]

    def _gone_out(
        self, intent: ActionIntent, fields: frozenset[str] | None
    ) -> frozenset[str]:
        """What to name in a disclosure. An action without fields gives its arguments out."""
        if fields:
            return fields
        most = intent.requested_fields or frozenset()
        if self._registry.has(intent.capability):
            most = released_fields(intent, self._registry.get(intent.capability))
        if not most:
            return frozenset(intent.arguments)
        return most if fields is None else fields

    def _open_emergency_review(self, attempt: Attempt) -> None:
        """Every use of an emergency is looked at afterwards, by someone else.

        Opened before the effect. If it waited for the outcome, a handler that timed
        out would leave an emergency nobody reviews. A resume can come here again. The
        review's id follows from the action's, so the store keeps it to one. What was
        waived in the end is on the start event. Whoever approved the action may not
        review it, which ``vote`` checks, because the last yes may come after this.
        """
        if not attempt.ruling.waived_facts:
            return
        emergency = attempt.delegation.body.break_glass
        if emergency is None:
            raise ContractViolation("facts were waived without a declared emergency")
        approval_id = f"apr_{attempt.action_id.removeprefix('act_')}"
        with suppress(ContractViolation):
            earlier, _, _ = self._store.approval(approval_id)
            if earlier.after_the_fact and earlier.action_id == attempt.action_id:
                return  # and its event is there, because the two are stored together
        item = self._approvals.prepare(
            intent=attempt.act,
            capability=attempt.cap,
            decision=attempt.ruling,
            quorum=1,
            agent_note=attempt.agent_note,
            emergency=self._emergency(attempt),
            now=attempt.now,
            after_the_fact=True,
            expires_at=emergency.review_by,
            approval_id=approval_id,
            releases=self._releases(attempt),
        )
        self._store.save_review(
            item,
            self._event(
                attempt.act,
                events.EMERGENCY_REVIEW_OPENED,
                {
                    "approval_id": item.approval_id,
                    "queue": item.requirement.queue,
                    "review_by": to_rfc3339(emergency.review_by),
                },
                protected={"waived_facts": sorted(attempt.ruling.waived_facts)},
            ),
        )

    @staticmethod
    def _emergency(attempt: Attempt) -> str | None:
        """The reason declared for an emergency, for the people who decide about it."""
        declared = attempt.delegation.body.break_glass
        return declared.reason if declared is not None else None

    def _answer(self, record: ActionRecord, receipt: ExecutionReceipt) -> dict[str, Any]:
        """The stored output, as far as it may still be given.

        A write says what it did, and that does not change. A read has no key, and its
        answer is data. So the facts and the rules are asked again, as for a new read.
        """
        output = dict(receipt.output)
        ruling: PolicyDecision | None = None
        if record.intent.idempotency_key is None:
            attempt = self._again(record)
            self._walk(attempt, ("find_capability", "check_switches", "recheck_world"))
            ruling = attempt.ruling
            if ruling.permitted_fields is not None:
                output = {k: v for k, v in output.items() if k in ruling.permitted_fields}
        if not output or not self._registry.has(record.intent.capability):
            return {}  # without the capability nobody can say what needs a mask
        capability = self._registry.get(record.intent.capability)
        if capability.compiled and record.intent.build != self._build:
            return {}
        if capability.id == "say.quote":
            # A client can resume a finished call by id, without a fresh proposal.
            if self._statements is None:
                return {}
            try:
                self._statements.resolve(record.intent, now=self._clock())
            except PolicyDenied:
                return {}
        redact = ruling is not None and Obligation.REDACT_PROTECTED_FIELDS in ruling.obligations
        return self._masked(record, output, capability, redact=redact)

    def _masked(
        self,
        record: ActionRecord,
        output: Mapping[str, Any],
        capability: Capability,
        *,
        redact: bool = False,
    ) -> dict[str, Any]:
        """A stored output, for the model the agent has now.

        It was masked for the model of that time. When this one may see less, or nobody
        wrote down what was left in clear, it is masked again. If that fails, it is empty.
        """
        if output:
            mark_subject_read(self._store, record.intent.run_id)
        clear = frozenset() if redact else self._agent_clear_labels
        if (
            record.clear_labels is not None
            and record.clear_labels <= clear
            and record.intent.capability_version == capability.version
        ):
            return dict(output)
        try:
            kept, _ = project_output(capability, output, None, None)
            kept, _ = visible(kept)
            by_field = {s.name: s.label for s in capability.outputs if s.label}
            # A token stays the token it is. This vault may not know it, and a token for a
            # token would be filed somewhere as a value.
            done = {
                name: value
                for name, value in kept.items()
                if name in by_field
                and isinstance(value, str)
                and (value == WITHHELD or _TOKEN.fullmatch(value))
            }
            rest = {name: value for name, value in kept.items() if name not in done}
            vault = self._output_vault(record.intent.run_id)
            shown = vault.view(rest, by_field, clear=clear, typed=vault.typed_in(record.written))
            if shown.clear:
                self._store.add_run_labels(record.intent.run_id, shown.clear)
            return {name: done.get(name, shown.data.get(name)) for name in kept}
        except Exception:
            return {}

    def _settled(
        self, record: ActionRecord, *, run_id: str, whole: bool = True
    ) -> ExecutionReceipt:
        """What to say about an action that is no longer waiting. Without ``whole`` that it
        happened, and not what it returned."""
        action_id = record.intent.action_id
        if (record.settled_by_person and record.receipt is not None
                and record.receipt.result_class is ResultClass.UNVERIFIED):
            # A person found that it landed. The result is still unverified.
            return replace(record.receipt, output={})
        match record.status:
            case ActionStatus.SUCCEEDED | ActionStatus.PART_DONE if record.receipt is not None:
                # A caller must still know that the rest of the list did not run.
                outcome = (
                    ResultClass.PART_DONE if record.status is ActionStatus.PART_DONE
                    else ResultClass.DUPLICATE
                )
                duplicate = replace(record.receipt, result_class=outcome)
                # Another run gets the fact that it happened, not what it returned.
                own = whole and record.intent.run_id == run_id
                return replace(
                    duplicate, output=self._answer(record, record.receipt) if own else {}
                )
            case ActionStatus.PROPOSED | ActionStatus.STARTED:
                raise OutcomeUnknown("this action is still in progress", action_id=action_id)
            case ActionStatus.UNKNOWN | ActionStatus.UNVERIFIED:
                if record.verification_pending:
                    self._not_checked(action_id, record.pending_fields)
                raise OutcomeUnknown(PublicCode.OUTCOME_UNKNOWN.value, action_id=action_id)
            case ActionStatus.NOT_EXECUTED:
                raise NotExecuted("the action did not run")
            case ActionStatus.DENIED if record.approval_id and any(
                vote.outcome is DecisionOutcome.DENIED
                for vote in self._store.approval(record.approval_id)[1]
            ):
                raise denied_by_person(action_id)
            case ActionStatus.DENIED if record.reason_code in _NEVER_STARTED:
                raise NotExecuted("the action did not run")
            case _:
                refusal = PolicyDenied(
                    PublicCode.NOT_PERMITTED.value, reason_code=PublicCode.NOT_PERMITTED.value
                )
                if record.status is ActionStatus.STALE and record.reason_code in (
                    "stale_code", "stale_version"
                ):
                    refusal.reason_code = "stale_code"
                refusal.action_id = action_id
                raise refusal

    def _receipt(
        self,
        intent: ActionIntent,
        capability: Capability,
        record: ActionRecord,
        result_class: ResultClass,
        verified: bool | None,
        attempt: Attempt | None,
    ) -> ExecutionReceipt:
        return ExecutionReceipt(
            action_id=intent.action_id,
            action_digest=intent.digest,
            build=intent.build,
            run_id=intent.run_id,
            capability=intent.capability,
            risk_tier=capability.risk_tier,
            result_class=result_class,
            executed_at=record.updated_at,
            policy_version=record.policy_version,
            decision_id=record.decision_id,
            evidence_ref=f"action:{intent.action_id}",
            idempotency_key=intent.idempotency_key,
            approval_id=record.approval_id,
            verified=verified,
            output=attempt.output if attempt else {},
            external_ref=self._shown_ref(
                intent.run_id, id_text(attempt.reply.get("given_ref"))
                if attempt and not attempt.wrong_record else None
            ),
            compensation_capability=record.compensation,
        )

    def _shown_ref(self, run_id: str, ref: str | None) -> str | None:
        """Nobody declared what a reference may hold, so it is read like an OPEN output."""
        if ref is None:
            return None
        name = "external_ref"
        shown = self._output_vault(run_id).view({name: visible(ref)[0]}, {}, fields={name})
        return str(shown.data[name])

    def _subject_tag(self, intent: ActionIntent) -> str | None:
        if intent.subject is None:
            return None
        return events.subject_ref(self._signer, tenant=intent.tenant, subject=intent.subject)

    def _party_tag(self, intent: ActionIntent) -> str | None:
        if intent.party is None:
            return None
        return events.party_tag(self._signer.tag, intent.tenant, intent.party)

    def _event(
        self,
        intent: ActionIntent,
        event_type: str,
        payload: Mapping[str, Any],
        *,
        protected: Mapping[str, Any] | None = None,
        retention_class: str | None = None,
    ) -> EventDraft:
        """Build an event about one action, with the subject as a keyed reference."""
        return EventDraft(
            domain=EventDomain.TOOL,
            event_type=event_type,
            run_id=intent.run_id,
            tenant=intent.tenant,
            actor=intent.principal_id,
            payload=payload,
            protected=protected,
            action_id=intent.action_id,
            subject_ref=self._subject_tag(intent),
            retention_class=retention_class,
        )


def _one_item(intent: ActionIntent, name: str, index: int) -> ActionIntent:
    item = intent.arguments[name][index]
    return replace(
        intent,
        arguments={**intent.arguments, name: (item,)},
        item=item,
        item_index=index,
        # Even a list of one has a different digest from the action the person approved.
        salt=f"{intent.salt}:{index}",
        idempotency_key=f"{intent.idempotency_key}:{index}",
    )


def _took(attempt: Attempt) -> dict[str, int]:
    """How long the handler ran. Left out when it did not run: nought would be a claim."""
    return {} if attempt.duration_ms is None else {"duration_ms": attempt.duration_ms}


def _grounds(ruling: PolicyDecision) -> dict[str, Any]:
    """What a decision rests on, for the protected part of the event that names it."""
    return {
        "effect": ruling.effect.value,
        "policy_version": ruling.policy_version,
        "obligations": sorted(o.value for o in ruling.obligations),
        "signals": ruling.signals,
        "facts": [
            {"name": f.name, "holds": f.holds, "source": f.source, "ref": f.ref}
            for f in ruling.facts
        ],
        "waived_facts": sorted(ruling.waived_facts),
        "rules": ruling.matched_rules,
    }


def _closed_as(status: ActionStatus, reason_code: str) -> ActionStatus:
    """Denied if someone or something said no to it. Stale if it waited for a person and
    can no longer go ahead as it was put to them."""
    if status is ActionStatus.WAITING and reason_code != "approval_denied":
        return ActionStatus.STALE
    return ActionStatus.DENIED


def _denied(decision: PolicyDecision) -> PolicyDenied:
    denial = PolicyDenied(decision.explanation, reason_code=decision.reason_code)
    denial.public_code = decision.public_code
    denial.disclosed = decision.disclose_reason
    return denial


def public_code(exc: CausewayError) -> PublicCode:
    """Collapse an exact reason into the little a caller may know."""
    match exc:
        case LimitReached() | BudgetExhausted():
            return PublicCode.LIMIT_REACHED
        case FactUnavailable() | JudgmentUnavailable() | CredentialUnavailable():
            return PublicCode.UNAVAILABLE
        case PolicyDenied():
            return exc.public_code
        case ValidationFailed() | ReplayDetected() | CapabilityNotRegistered():
            return PublicCode.INVALID_REQUEST
        case ContractViolation() | ConfigurationError():
            return PublicCode.INVALID_REQUEST
        case AuthorityError():
            return PublicCode.NOT_PERMITTED
        case _:
            return PublicCode.UNAVAILABLE

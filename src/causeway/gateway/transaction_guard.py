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
from typing import TYPE_CHECKING, Any, Final, Literal, Never

from .. import strict
from ..authority.signer import Signer
from ..authority.verifier import DelegationVerifier
from ..canonical import canonical_json, digest, one_spelling, to_rfc3339, utc
from ..contracts.action import (
    ActionIntent,
    CredentialGrant,
    ExecutionReceipt,
)
from ..contracts.delegation import SignedDelegation
from ..contracts.evidence import EventDomain
from ..contracts.facts import Fact, FactCondition
from ..contracts.identity import AuthStrength, Identity, Principal, person_key, same_subject
from ..contracts.labels import LabelScheme
from ..contracts.limits import Limit, LimitCheck, LimitScope
from ..contracts.operations import Premise, Quote
from ..contracts.policy import (
    BoardAdvice,
    BoardOutcome,
    Effect,
    Obligation,
    PolicyDecision,
    PublicCode,
)
from ..contracts.risk import Touches
from ..contracts.store import (
    ActionRecord,
    ActionStatus,
    ActionSummary,
    EventDraft,
    StartConditions,
    Store,
    queued,
    report,
    statement_tag,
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
    DelegationExpired,
    FactUnavailable,
    JudgmentUnavailable,
    KeyConflict,
    LimitReached,
    NotExecuted,
    OutcomeUnknown,
    PolicyDenied,
    ReplayDetected,
    SignatureInvalid,
    StoreUnavailable,
    ValidationFailed,
)
from ..evidence import events
from ..human.decisions import (
    FALLBACK_REQUIREMENT,
    HumanDecisionService,
    count_votes,
    record_answer,
)
from ..ids import new_action_id, new_nonce
from ..judgment.questions import read_guardrails
from ..knowledge.access import mark_subject_read
from ..life import action as life
from ..life import approval as questions
from ..life import run as runs
from ..policy.engine import PolicyEngine, _Denied, fact_request, selected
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
    RETURN_OF,
    Capability,
    CapabilityRegistry,
    CapabilityResult,
    id_text,
)
from ..required import missing
from ..runtime.budgets import WORKING, BudgetLedger, observe_session
from ..runtime.workflow import check_step
from ..stores._rules import (
    can_retry,
    check_headroom,
    check_not_stopped,
    denied_by_person,
    refused_request,
    same_part,
)
from ..stores._sql import installed, require_release
from .credentials import CredentialBroker, LocalCredentialBroker, check_grant
from .facts import FactDirectory, answer
from .model_gateway import ModelGateway, RunContext
from .store_watch import behind, watched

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
    "release_output",
    "verify_effect",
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

STUCK_AFTER: Final = life.STUCK_AFTER
"""How long a started action may be left alone while another process could be running it.

An envelope and a credential live for minutes, so a handler that is still busy after this is
rare. It is only a guess. When nobody else has the store open it is not needed: then an
action that this process does not run is run by nobody."""

SWEEP_EVERY: Final = timedelta(minutes=1)
"""How often starting a run also looks for approvals and proposals that ran out."""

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


@dataclass(frozen=True, slots=True)
class _Continuation(SignedDelegation):
    """Keep the original envelope and a separate one for a pending action."""

    waiting: SignedDelegation = field(repr=False)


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
    board: BoardAdvice | None = None
    action_id: str = field(default_factory=new_action_id)

    capability: Capability | None = None
    arguments: dict[str, Any] = field(default_factory=dict, repr=False)
    argument_labels: dict[str, frozenset[str]] = field(default_factory=dict)
    written: Mapping[str, Any] = field(default_factory=dict, repr=False)
    read: frozenset[str] = frozenset()
    """Every label a model of the run had read in clear when this was asked for."""
    request_tag: str = ""
    case_content: str = ""
    former_tags: dict[str, tuple[str | None, str]] = field(default_factory=dict, repr=False)
    intent: ActionIntent | None = None
    authentic: bool = False
    authority_at: datetime | None = None
    caller: SignedDelegation | None = None
    repeat_only: bool = False
    part: str | None = None
    new_until: datetime | None = field(default=None, kw_only=True)
    facts: dict[str, Fact] = field(default_factory=dict)
    references: list[Fact] = field(default_factory=list, repr=False)
    statement: str | None = field(default=None, repr=False)
    premise: Premise | Quote | None = None
    signals: dict[str, float] = field(default_factory=dict)
    decision: PolicyDecision | None = None
    first_obligations: frozenset[str] | None = None
    approval_id: str | None = None
    approvers: tuple[str, ...] = ()
    preview: Mapping[str, str] | None = field(default=None, repr=False)
    """What the approvers read, if the capability shows them something."""
    row: ActionRecord | None = field(default=None, repr=False)
    answer: CapabilityResult | bool | None = field(default=None, repr=False)
    """What the lookup said, if one was asked."""
    grant: CredentialGrant | None = None
    result: CapabilityResult | None = None
    duration_ms: int | None = None
    """How long the handler took, once it ran. ``None`` says that it did not, or that
    nobody knows. It is never zero."""
    verdict: life.Verdict = field(default_factory=life.Verdict)
    lost_ref: str | None = field(default=None, repr=False)
    """Why the verifier could not see the supplied id."""
    pending_fields: dict[str, Any] = field(default_factory=dict, repr=False)
    hidden_removed: int = 0
    wrong_record: bool = False
    invalid_output: bool = False
    omitted: tuple[str, ...] = ()
    output: dict[str, Any] = field(default_factory=dict, repr=False)
    clear_labels: frozenset[str] = frozenset()
    """Labels of what ``output`` holds in clear."""
    receipt: ExecutionReceipt | None = None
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


def _runs_here(action_id: str, caller: int = 0) -> bool:
    with _here_lock:
        return _here[action_id] > caller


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
        strict.sync(getattr(self._credentials, "mint", None), "credential broker.mint")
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
        part: str | None = None,
        agent_note: str = "",
        repeat_only: bool = False,
        advice: Mapping[str, float] | None = None,
        board: BoardAdvice | None = None,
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
            idempotency_key=idempotency_key or delegation.body.idempotency_key,
            agent_note=agent_note,
            repeat_only=repeat_only, part=part,
            advice=dict(advice or {}),
            board=board,
        )
        # Verify before charging. An unsigned request cannot spend another run's calls.
        self._walk(attempt, self.entry_steps[:1])
        body = delegation.body
        if part is not None or (self._registry.has(capability_id)
                                and self._registry.get(capability_id).risk_tier.has_side_effect):
            attempt.idempotency_key = self._case_place(
                body.run_id, attempt.idempotency_key, part,
            )
        try:
            with self._resume_budget(delegation, waiting=True, proposal=attempt):
                return self._run(attempt, (*self.entry_steps[1:], *self.commit_steps))
        except BudgetExhausted as exc:
            cap = self._registry.get(capability_id)
            if attempt.idempotency_key or cap.compiled:
                request = cap, attempt.idempotency_key, cap.as_written(arguments)
                prior = self.known(body.run_id, body.principal, request, body.subject, body.purpose)
                if prior:
                    if life.repeat(prior) != "resume":
                        return self._status_only(prior)
                    exc.action_id = prior.intent.action_id
            raise

    @contextmanager
    def _resume_budget(
        self, caller: SignedDelegation, waiting: bool, *, proposal: Attempt | None = None,
    ) -> Iterator[bool]:
        """Use the calling run's account. Looking up a finished action costs no call."""
        budget = WORKING.get()
        run_id = caller.body.run_id
        key = f"{run_id}/tools"
        if (budget and budget._place and budget._place[1] == key
                and behind(budget._place[0]) is behind(self._store)
                and (deadline := getattr(budget._call, "prepaid", None)) is not None):
            budget._call.prepaid = None
            if proposal is not None:
                proposal.new_until = deadline
            yield True
            return
        budget = BudgetLedger._for_run(self._store, run_id)
        if waiting:
            with budget._working(charged=True):
                budget.charge_tool_call()
                token = WORKING.set(budget)
                try:
                    yield True
                finally:
                    WORKING.reset(token)
        else:
            try:
                budget.check_time()
            except BudgetExhausted:
                yield False
            else:
                yield budget.tool_calls < budget.budget.max_tool_calls

    def resume(
        self, action_id: str, *, run_id: str, caller: SignedDelegation,
        board: BoardAdvice | None = None,
    ) -> ExecutionReceipt:
        """Only the proposing run may resume by id alone. Use the approved arguments."""
        record = self._read(action_id)
        if record is None:
            raise self._unavailable(action_id)
        waiting = life.repeat(record) == "resume"
        if (waiting and isinstance(caller, _Continuation)
                and caller.body.is_live(now=self._clock())):
            caller = caller.waiting
        body = caller.body
        if (body.run_id != run_id or not record_answer(
                record, self._audience, caller=(run_id, body.principal))
                or (not life.erased(record) and body.owner != record.delegation.body.owner)
                or record.intent.capability not in body.capabilities
                or body.purpose != record.intent.purpose):
            raise ContractViolation("resume: wrong caller: use the proposing run")
        self._verifier.authenticate(caller, audience=self._audience, resume=True)
        check_step(body.run_id, record.intent.capability, state=self._store.load_run(run_id))
        current = replace(self._again(record), delegation=caller, authority_at=None, board=board)
        if not self._session_live(caller, current.now):
            return self._status_only(record)
        if not body.is_live(now=current.now):
            return self._status_only(record)
        if self._is_stranded(record):
            record = self._expire(record)
            waiting = life.repeat(record) == "resume"
        if not waiting:
            # A continuation for pending work cannot release an earlier answer.
            try:
                self._verifier.authenticate(caller, audience=self._audience)  # ordinary rights
            except SignatureInvalid:
                return self._status_only(record)
        try:
            with self._resume_budget(caller, waiting) as room:
                if not room or self._has_ended(run_id):
                    return self._status_only(record)
                self._find_capability(current)
                return self._matched(current, record)
        except BudgetExhausted as exc:
            exc.action_id = action_id
            raise

    def _continue(
        self, record: ActionRecord, caller: SignedDelegation, board: BoardAdvice | None,
        *, new_until: datetime | None, now: datetime,
    ) -> ExecutionReceipt:
        """Execute the approved request under its original bounds and the caller's deadline."""
        action_id, run_id = record.intent.action_id, caller.body.run_id
        attempt = self._again(record, now=now)
        # A repeat cannot replace the advice in a signed packet. A new objection
        # needs its own review. A later clearance cannot release the original key.
        if (board is not None and board.outcome is not BoardOutcome.CLEAR
                and board != record.board
                and not (record.board and record.board.outcome is BoardOutcome.BLOCK
                         and board.outcome is BoardOutcome.REVIEW)):
            refusal = PolicyDenied("board: advice changed: request a new review",
                                   reason_code="board_changed")
            if record.board is not None and record.board.outcome is not BoardOutcome.CLEAR:
                # The key already carries an objection. A different one is a
                # different request and cannot cancel the existing review.
                raise refusal
            refusal.disclosed = True
            raise self._refuse(attempt, refusal)
        attempt.caller = caller
        attempt.new_until = caller.body.expires_at
        if new_until is not None and record.intent.run_id != run_id:
            attempt.new_until = min(attempt.new_until, new_until)
        try:
            receipt = self._run(attempt, ("find_capability", "check_switches", *self.commit_steps))
            return receipt if record.intent.run_id == run_id else life.withheld(receipt)
        except (PolicyDenied, OutcomeUnknown):
            if not attempt.overtaken:
                raise
        # Another process got there first. Say what became of the action, not "refused".
        found = self._read(action_id)
        if found is None:
            raise OutcomeUnknown(PublicCode.OUTCOME_UNKNOWN.value, action_id=action_id)
        return self._settled(found, run_id=run_id, whole=found.intent.run_id == run_id)

    def _session_live(self, caller: SignedDelegation, now: datetime) -> bool:
        body = caller.body
        return observe_session(self._store, body.run_id, body.principal.authenticated_at, now)

    def _sign_in_for(self, run_id: str, person: Principal, action_id: str | None) -> PolicyDenied:
        """The workflow pointer may predate another worker's answer."""
        record = self.known(run_id, person, action_id) if action_id else None
        if record:
            record = self._expire(record)
            if record_answer(record, self._audience, caller=(run_id, person)) == "waiting":
                return life.sign_in(action_id)
        detail = f"{action_id} is {life.display(record)[0]}" if record else "sign-in ended"
        return life.sign_in(action_id if record else None, detail)

    def _status_only(self, record: ActionRecord) -> ExecutionReceipt:
        """Without authority to start, report only status. A peer may have finished the wait."""
        if life.repeat(record) == "resume":
            record = self._expire(self._store.action(record.intent.action_id))
            if life.repeat(record) == "resume":
                raise life.sign_in(record.intent.action_id)
        return self._settled(record, run_id=record.intent.run_id, whole=False)

    def _again(self, record: ActionRecord, *, now: datetime | None = None) -> Attempt:
        """A stored action, taken up where it stands."""
        intent = record.intent
        return Attempt(
            capability_id=intent.capability, raw_arguments=intent.arguments,
            delegation=record.delegation, now=now or self._clock(),
            idempotency_key=intent.idempotency_key, agent_note=record.agent_note,
            action_id=intent.action_id, arguments=dict(intent.arguments), written=record.written,
            read=record.read_labels, request_tag=record.request_tag, intent=intent, row=record,
            authentic=True, authority_at=record.created_at, signals=dict(record.signals),
            board=record.board, first_obligations=record.obligations,
            approval_id=record.approval_id,
        )

    def _read(self, action_id: str) -> ActionRecord | None:
        """The stored action, or ``None`` when the store cannot be read just now."""
        try:
            return self._store.action(action_id)
        except StoreUnavailable:
            return None

    def _page_rule(
        self, name: str, subject: str, label: str | None,
    ) -> Callable[[SignedDelegation, datetime], bool]:
        """Bind a whole page to a read we can ask using just the signed subject."""
        problem = ("chunk.read_via: incompatible read: name a registered subject read "
                   "covering the page label with no other required arguments")
        try:
            cap = self._registry.get(name)
            field = cap.bindings.subject
            if (not field or cap.risk_tier.has_side_effect or cap.fixed_destination
                    or cap.bindings.destination or cap.compiled
                    or (label and label not in cap.labels
                        and all(o.label != label for o in cap.outputs))):
                raise ConfigurationError(problem)
            cap.normalise({field: subject})
        except CausewayError:
            raise ConfigurationError(problem) from None

        def permitted(caller: SignedDelegation, now: datetime) -> bool:
            # Retrieval authenticated this run envelope. Never take a subject
            # from the index or ask the handler whether the person exists.
            body = caller.body
            if body.subject is None or name not in body.capabilities:
                return False
            args = {field: body.subject}
            attempt = Attempt(name, args, caller, now, capability=cap, arguments=args)
            try:
                check_step(body.run_id, name, state=self._store.load_run(body.run_id))
                self._check_switches(attempt)
                self._normalise_arguments(attempt)
                self._derive_intent(attempt)
                self._check_labels(attempt, trial=self.vault(body.run_id).snapshot())
                self._match_subject(attempt)
                self._precheck_policy(attempt)
                self._gather_facts(attempt)
                self._may_know(attempt, signals={})
                self._discharge_obligations(attempt)
                self._recheck_switches(attempt)
            except FactUnavailable:
                raise self._unavailable(None) from None
            except (PolicyDenied, ValidationFailed, ContractViolation):
                return False
            # A page has no receipt for review or disclosure and covers every field.
            decision = attempt.ruling
            return (decision.allows_execution and not decision.waived_facts
                    and Obligation.RECORD_DISCLOSURE not in decision.obligations
                    and all(o.name in decision.permitted_fields for o in cap.outputs))

        return permitted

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
        attempt = Attempt(capability_id, dict(arguments), delegation, now, idempotency_key="sim")
        trial = self.vault(delegation.body.run_id).snapshot()
        for name in self.entry_steps[: self.entry_steps.index("require_key")]:
            if name == "resolve_tokens":
                # A simulation may use tokens but must never finish a waiting action.
                self._restore_tokens(attempt, trial=trial)
            elif name == "check_labels":
                self._check_labels(attempt, trial=trial)
            elif name == "resolve_statement":
                self._resolve_statement(attempt, repeat=False)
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

    def _owned(self, action_id: str) -> ActionRecord:
        record = self._store.action(action_id)
        if record.delegation.body.audience != self._audience:
            raise ContractViolation("recovery: different app: use the app that started the action")
        return record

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
        started, proposed, checking = recovery(self._store, self._audience)
        # First the list and then the question. Whoever comes later is not on the list.
        if any(_runs_here(record.intent.action_id) for record in (*started, *proposed, *checking)):
            raise ContractViolation("this process is running actions, so nothing was recovered")
        if (started or proposed or checking) and not self._store.alone():
            raise ContractViolation(
                "somebody else has the store open and may be running these actions, so nothing "
                "was recovered; stop them first, or settle one stuck action with mark_unknown"
            )
        for record in checking:
            release(self._store, record, abandoned=True)
        for record in started:
            event = self._event(
                record.intent, events.ACTION_UNKNOWN, {"cause": "restart"}, protected=stopped,
            )
            found.append(self._interrupted(record, event, "process_stopped", None))
        for record in proposed:
            deny(self, record, "process_stopped")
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
            item
            for item in queued(self._store, "dispatch")
            if self._store.owns_run(item.run_id, self._audience) and not _runs_here(item.action_id)
        ]
        found.sort(key=lambda item: item.since)
        now = self._clock()
        if any(now - item.since <= STUCK_AFTER for item in found) and not self._store.alone():
            found = [item for item in found if now - item.since > STUCK_AFTER]
        return tuple(
            item
            for item in found
            if life.interruption(self._store.action(item.action_id))[0] == "interrupt"
        )

    def mark_unknown(self, action_id: str, *, by: str, reason: str) -> ActionRecord:
        """Say that one started action is stuck, so that ``reconcile`` can ask what happened.
        Or that the worker of an unfinished lookup is gone, so that another may ask.

        ``by`` is the person who decided it, and ``reason`` is why. Both go on record. Safe
        while other actions run, because it touches this one only. Refused when this process
        is running it, or when it may be running in another one: that is, when it started
        less than ``STUCK_AFTER`` ago and somebody else has the store open. After that time
        nothing here can tell, so look whether that process is really gone. If it is not and
        the reconciler answers too early, the same payment can go out twice.
        """
        if not by.strip() or not reason.strip():
            raise ContractViolation("marking an action unknown needs a person and a reason")
        record = self._owned(action_id)
        operation, since = life.interruption(record)
        if since is None:
            status, _ = life.display(record)
            raise ContractViolation(f"only a started action can be stuck; this is {status}")
        if _runs_here(action_id):
            raise ContractViolation("this process is running the action, so it is not stuck")
        if self._clock() - since <= STUCK_AFTER and not self._store.alone():
            raise ContractViolation(
                f"it made progress less than {STUCK_AFTER.seconds // 60} minutes ago and "
                "somebody else has the store open, so it may still be running"
            )
        detail = {"reason_code": "marked_unknown", "reason": reason}
        if operation == "abandon":
            # Its lookup never answered. What the record knows about the delivery stays.
            gone = self._event(record.intent, events.REPLY_OBSERVED, {}, protected=detail)
            return release(
                self._store, record, abandoned=True,
                event=replace(gone, domain=EventDomain.HUMAN, actor=by),
            )
        event = self._event(
            record.intent, events.ACTION_UNKNOWN, {"cause": "marked_by_person"}, protected=detail,
        )
        return self._interrupted(
            record, replace(event, domain=EventDomain.HUMAN, actor=by), "marked_unknown", None,
        )

    def beyond_reconciling(
        self, tenants: frozenset[str] | None = None,
    ) -> tuple[ActionSummary, ...]:
        """Open actions that a change of the application put out of reach: their capability
        is gone, or only another version is here that does not say it can answer for them.

        ``Platform.build`` warns about them. Reads are left out, because nothing happened
        that could happen twice. So is a capability that never had a reconciler.
        """
        lost = []
        for item in queued(self._store, "open"):
            if tenants is not None and item.tenant not in tenants:
                continue
            record = self._store.action(item.action_id)
            if record.delegation.body.audience != self._audience:
                continue
            method = life.recovery(record, scanning=True)
            if method == "skip":
                continue
            name = self._registry.family(record.intent.capability)[0]
            if self._resolver(record, name, method) is None:
                lost.append(item)
        return tuple(lost)

    def _resolver(self, record: ActionRecord, name: str, method: str) -> Capability | None:
        if not self._registry.has(name):
            return None
        cap = self._registry.get(name)
        if record.verifier_required and cap.verifier is None:
            return None
        version = record.intent.capability_version
        if cap.can_reconcile(version) or (
            method == "verify" and cap.version == version and cap.verifier is not None
        ):
            return cap
        return None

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
        for record in _local(self._store, self._audience, "proposals"):
            reason = self._ran_out(record, now)
            if reason is not None:
                # Someone may resume or close it first. Then it is theirs.
                with suppress(ContractViolation):
                    closed.append(deny(self, record, reason))
        return tuple(closed)

    def _ran_out(self, record: ActionRecord, now: datetime) -> str | None:
        """Why time is up for this action, or ``None`` if it is not."""
        if self._is_stranded(record):
            return "proposal_expired"
        if life.repeat(record) != "resume" or record.approval_id is None:
            return None
        return questions.expired_reason(*self._store.approval(record.approval_id), now)


    def _is_stranded(self, record: ActionRecord) -> bool:
        """Whether a proposal is older than any live attempt should be."""
        return (
            life.interruption(record)[0] == "close"
            and self._clock() - record.created_at > PROPOSAL_LEASE
        )

    def _expire(self, record: ActionRecord) -> ActionRecord:
        """Close an action that ran out of time, or find out that it moved on after all."""
        reason = self._ran_out(record, self._clock())
        if reason is None:
            return record
        try:
            return deny(self, record, reason)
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
        record = self._owned(action_id)
        intent, store = record.intent, self._store
        key = intent.action_id
        match life.lookup(record):
            case "answer":
                return self._settled(record, run_id=intent.run_id)
            case "failed":
                life.still_unverified(key)
        name = self._registry.family(intent.capability)[0]
        capability = self._resolver(record, name, life.recovery(record))
        if capability is None:
            life.missing_lookup(name, intent)
        with _working_on(key):
            held = report(store, record, take=True)
            try:
                attempt = self._again(held)
                attempt.capability = capability
                return _resume(self, held, attempt)
            finally:
                release(store, store.action(key), claim=life.claim(held))

    def _delivered_words(self, record: ActionRecord) -> dict[str, Any]:
        """Recover the answer without calling the sender a second time."""
        intent, body = record.intent, record.delegation.body
        if (
            self._statements is None or life.erased(record) or record.rendering is None
            or "text" not in (record.permitted or ())
            or (intent.tenant, intent.principal_id) != (body.tenant, body.principal.id)
            or not same_subject(body.subject, intent.subject)
        ):
            return {}
        try:
            words = record.rendering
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
            try:
                if isinstance(answer, CapabilityResult):
                    return strict.record(answer, CapabilityResult, "lookup")
                return strict.optional(strict.boolean)(answer, "lookup")
            except ConfigurationError:
                raise OutcomeUnknown(
                    "reconciler: invalid answer: return None, False, True or a CapabilityResult",
                    action_id=intent.action_id,
                ) from None
        return None

    @property
    def agent_clear_labels(self) -> frozenset[str]:
        """The labels the agent's model may read in clear. Everything else it gets masked."""
        if not self._models.agent_available():
            return frozenset()
        return self._agent_clear_labels

    def vault(self, run_id: str) -> TokenVault:
        """The run's token vault. Tokens from one run mean nothing in another.

        A run that has ended has none. An empty one would no longer recognise the values
        the run saw, so its labels would be lost on them. That is why the guard refuses
        a new action of an ended run instead.
        """
        if self._has_ended(run_id):
            self._change_vault(run_id, drop=True)
            raise ContractViolation("this run has ended, and its tokens are gone")
        self._change_vault(run_id, drop=False)
        return self._vaults[run_id]

    def _change_vault(self, run_id: str, *, drop: bool) -> None:
        if drop:
            self._vaults.pop(run_id, None)
            return
        if run_id not in self._vaults:
            self._vaults[run_id] = TokenVault(
                self._signer,
                run_id,
                self._labels,
                on_label=lambda labels: self._store.add_run_labels(run_id, labels),
            )

    def _has_ended(self, run_id: str) -> bool:
        """Read from the store each time, because another process may have ended it."""
        state = self._store.load_run(run_id)
        return runs.next_work(state) == "closed"

    def end_run(self, run_id: str, *, tenant: str) -> None:
        """Drop the protected values held for a run.

        ``AgentRun.end`` calls this once the end is on file. Evidence and receipts do not
        need the values. The store closed what waited in the same write as the end.
        """
        if not self._has_ended(run_id):
            raise ContractViolation("end the run first, with AgentRun.end")
        self._change_vault(run_id, drop=True)

    def actions_of(
        self, run_id: str, *, tenant: str, status: ActionStatus
    ) -> tuple[ActionRecord, ...]:
        """Pass a caller's filter through to the run's records."""
        return self._store.actions(status=status, tenant=tenant, run_id=run_id)

    def known(
        self, run_id: str, person: Principal,
        request: str | tuple[Capability, str | None, Mapping[str, Any]],
        subject: str | None = None, purpose: str = "", *, live: Attempt | None = None,
        resolve: bool = False,
    ) -> ActionRecord | None:
        """Find this caller's record by action id or by the exact written request."""
        def ours(record: ActionRecord, *, keyed: bool = False) -> bool:
            return record_answer(record, self._audience, caller=(run_id, person),
                                 keyed=keyed) is not None

        if isinstance(request, str):
            record = self._store.action(request)
            return record if ours(record) else None
        cap, key, written = request
        if key and cap.risk_tier.has_side_effect:
            workflow = bool((self._store.load_run(run_id) or {}).get("workflow_id"))
            for name in self._registry.family(cap.id):
                tag = Identity.key_tag(self._signer.tag, self._audience, person.tenant,
                                       name, person.id, subject, key, workflow=workflow)
                prior = self._store.action_by_key(
                    tenant=person.tenant, capability=name, principal_id=person.id,
                    key=tag, history=True,
                )
                if prior is None:
                    continue
                if not ours(prior, keyed=True):
                    return None
                if name != prior.intent.capability and name not in prior.former_tags:
                    raise KeyConflict(life.CASE_CONFLICT if workflow else life.CONFLICT)
                if self._written_match(prior, purpose, written):
                    return prior
                if _TOKEN.search(canonical_json(written)):
                    vault = self._vaults.get(run_id)
                    if resolve and vault and prior.intent.purpose == purpose:
                        # A fresh token can stand for the same value. Compare its keyed name.
                        asked = cap.as_written(vault.identify(written))
                        saved = prior.former_tags.get(name, (None, prior.request_tag))[1]
                        if saved == self._written_tag(name, purpose, asked):
                            return prior
                    raise PolicyDenied("token: cannot compare: use the original request")
                raise KeyConflict(life.CASE_CONFLICT if workflow else life.CONFLICT)
            return None
        match = None
        records = self._store.actions(
            run_id=run_id, tenant=person.tenant,
            **life.waiting_filter(all_actions=bool(cap.compiled)),
        )
        for record in reversed(records):
            if not ours(record) or record.intent.capability != cap.id:
                continue
            if not self._written_match(record, purpose or record.intent.purpose, written):
                continue
            if cap.compiled:
                return record
            if live and not (self._matches(live, record)
                             and self._same_read(record, live.delegation)):
                continue
            if match is not None:
                raise PolicyDenied("read: several approvals match: use the action id")
            match = record
        return match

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
        operation, _ = life.interruption(attempt.row)
        if operation == "keep" and attempt.caller:
            if isinstance(exc, DelegationExpired):
                self._session_live(attempt.caller, self._clock())
                return life.sign_in(attempt.action_id)
            if exc.recovery() == "run_ended" and attempt.caller.body.run_id != attempt.act.run_id:
                return exc
        if operation != "interrupt":
            return self._refuse(attempt, exc)
        self._leave_unknown(attempt, "platform_error", exc.reason_code, {"detail": str(exc)})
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
            record = self._store.action(attempt.action_id)
            if life.interruption(record)[0] != "interrupt":
                return
            event = self._event(
                attempt.act, events.ACTION_UNKNOWN, {"cause": cause, **_took(attempt)},
                protected={"reason_code": reason_code, **protected},
            )
            self._interrupted(record, event, reason_code, record.released)
        except Exception:
            return

    def _interrupted(
        self, record: ActionRecord, event: EventDraft,
        reason_code: str, fields: frozenset[str] | None,
    ) -> ActionRecord:
        return self._store.move_action(
            record.intent.action_id, revision=record.revision,
            reason_code=reason_code, events=[event, *self._uncertain(record, fields)],
        )

    def _refuse(self, attempt: Attempt, exc: CausewayError) -> CausewayError:
        """Close the action, record the exact reason, and tell the caller very little."""
        code = public_code(exc)
        disclosed = isinstance(exc, PolicyDenied) and exc.disclosed
        waiting = life.repeat(attempt.row) == "resume"
        retryable = isinstance(
            exc,
            FactUnavailable | JudgmentUnavailable | CredentialUnavailable | StoreUnavailable,
        ) or (waiting and (isinstance(exc, LimitReached) or exc.recovery() == "outcome_open"))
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
            match _refusal(self._store, attempt.action_id):
                case "unknown":
                    return OutcomeUnknown(PublicCode.OUTCOME_UNKNOWN.value,
                                          action_id=attempt.action_id)
                case "retry":
                    code, disclosed, retryable = PublicCode.UNAVAILABLE, False, True
        except Exception:
            # The refusal is not on file, and it is still a refusal: nothing ran here.
            code, disclosed, retryable = PublicCode.UNAVAILABLE, False, True
        refusal = PolicyDenied(
            str(exc) if disclosed else code.value,
            reason_code=exc.reason_code if disclosed else code.value,
        )
        if isinstance(exc, KeyConflict):
            advice = life.conflict_words(exc, bool(attempt.part))
            refusal = PolicyDenied(advice, reason_code=exc.reason_code)
        if exc.recovery() == "token_expired" and code is PublicCode.INVALID_REQUEST:
            refusal.reason_code = exc.reason_code
        life.public_recovery(refusal, exc, waiting=waiting, retryable=retryable)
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
        if keep or attempt.row is None or life.review(attempt.row) != "vote":
            self._store.append(event)
            return
        code = exc.record_code(life.NEVER_STARTED)
        deny(self, attempt.row, code, event)

    def _unavailable(self, action_id: str | None) -> PolicyDenied:
        """A register or store could not answer. Keep any original key."""
        refusal = PolicyDenied(
            PublicCode.UNAVAILABLE.value, reason_code=PublicCode.UNAVAILABLE.value
        )
        refusal.action_id, refusal.public_code = action_id, PublicCode.UNAVAILABLE
        refusal.retryable = True
        return refusal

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
        return ("all", f"tenant:{attempt.delegation.body.tenant}",
                *self._read_switches(attempt.cap.id))

    def _read_switches(self, name: str) -> tuple[str, ...]:
        return (f"domain:{self._registry.get(name).domain}",
                *(f"capability:{key}" for key in self._registry.family(name)))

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
        if not self._session_live(attempt.delegation, attempt.now):
            raise DelegationExpired("session: no longer current: sign in again")
        run_id = attempt.delegation.body.run_id
        check_step(run_id, attempt.capability_id, state=self._store.load_run(run_id))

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

    def _restore_tokens(self, attempt: Attempt, *, trial: TokenVault | None = None) -> None:
        vault = trial or self.vault(attempt.delegation.body.run_id)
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
        if trial is None and (matched := vault.take_silent_matches()):
            body = attempt.delegation.body
            self._store.append(events.hidden_value_written(self._signer, body, matched))

    def _written_match(
        self, record: ActionRecord, purpose: str, written: Mapping[str, Any],
    ) -> bool:
        return (record.intent.purpose == purpose
                and record.written_tag == self._written_tag_for(record.intent.tenant, written))

    @staticmethod
    def _same_read(record: ActionRecord, caller: SignedDelegation) -> bool:
        held, body = record.delegation.body, caller.body
        return (
            not life.erased(record) and body.owner == held.owner
            and held.workload == body.workload
            and held.subject == body.subject and held.purpose == body.purpose
            and held.constraints == body.constraints and held.break_glass == body.break_glass
        )

    def _repeat_as_written(self, attempt: Attempt) -> None:
        """The exact words can identify the old action without reviving a token."""
        prior = self._holder(attempt)
        if (prior is None or self._is_stranded(prior)
                or (attempt.part and prior.intent.run_id != attempt.delegation.body.run_id)
                or (prior.intent.capability not in self._registry.family(attempt.cap.id)
                    and attempt.cap.id not in prior.former_tags)):
            return
        written = attempt.cap.as_written(attempt.raw_arguments)
        body = attempt.delegation.body
        if not self._written_match(prior, body.purpose, written):
            return
        attempt.intent = replace(prior.intent, action_id=attempt.action_id,
                                 run_id=attempt.delegation.body.run_id)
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
        if bind.subject is None and capability.compiled:
            subject = body.subject
        # A statement binds a reference. Resolve it only after checking the source.
        resource = None if capability.compiled else bound(bind.resource)
        amount = bound(bind.amount)
        fields = bound(bind.fields)
        if fields is not None and not fields:
            # A handler may read an empty list as "no filter", and the rules read "nothing".
            raise ValidationFailed("name the fields, or leave the argument out for all of them")
        attempt.intent = ActionIntent(
            build=self._build,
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
        """Use what was written. Resolved values would confirm a typed guess."""
        purpose = attempt.delegation.body.purpose
        return self._written_tag(attempt.capability_id, purpose, self._written_request(attempt))

    def _written_request(self, attempt: Attempt) -> Mapping[str, Any]:
        asked = self.vault(attempt.act.run_id).identify(attempt.raw_arguments)
        if attempt.capability_id == "say.quote":
            asked["citation"] = attempt.raw_arguments["citation"]
        return attempt.cap.as_written(asked)

    def _written_tag(self, name: str, purpose: str, written: Mapping[str, Any]) -> str:
        return self._signer.tag("idempotency", canonical_json(["request", name, purpose, written]))

    def _scoped_key(self, attempt: Attempt) -> str | None:
        """A workflow part belongs to the case. Direct keys belong to a person and capability."""
        body = attempt.delegation.body
        key = attempt.idempotency_key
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
        if not attempt.cap.risk_tier.has_side_effect or key is None or not key.strip():
            return None
        return Identity.key_tag(self._signer.tag, self._audience, body.tenant,
                                attempt.capability_id, body.principal.id, body.subject, key,
                                workflow=attempt.part is not None)

    def _written_tag_for(self, tenant: str, written: Mapping[str, Any]) -> str:
        return self._signer.tag("idempotency", canonical_json(["written", tenant, written]))

    def _match_subject(self, attempt: Attempt) -> None:
        """A run opened for one patient or customer cannot reach another's data."""
        held = attempt.delegation.body.subject
        if (held is not None and attempt.cap.bindings.subject
                and not same_subject(held, attempt.act.subject)):
            raise PolicyDenied(
                "the action is about a different subject", reason_code="subject_mismatch"
            )

    def _resolve_statement(self, attempt: Attempt, *, repeat: bool = True) -> None:
        """Only the resolver may supply the words a compiled statement sends."""
        if not attempt.cap.compiled:
            return
        if self._statements is None:
            raise ConfigurationError(
                "statement: no resolver: register the statement when building the platform"
            )
        try:
            rendered = self._statements.resolve(attempt.act, now=attempt.now)
            attempt.statement, attempt.premise = rendered.text, rendered.premise
        except PolicyDenied as refusal:
            if not repeat or refusal.reason_code == "wrong_outcome":
                raise
            # The source may have expired since delivery. Confirm only the same
            # request, without rendering it again or releasing any old words.
            intent = attempt.act
            if attempt.row is not None or intent.idempotency_key is None:
                raise
            if attempt.part:
                self._case_place(intent.run_id, None, attempt.part, ask=attempt, expired=True)
                if attempt.receipt:
                    return
                raise
            prior = self._holder(attempt)
            if not (prior and life.repeat(prior) == "restore" and self._matches(attempt, prior)):
                raise
            self._note_repeat(intent, prior)
            attempt.receipt = self._settled(prior, run_id=intent.run_id, whole=False)
            return
        if attempt.row is None and "action" in attempt.arguments:
            # Bind once, before policy, limits and approval. A resume keeps the signed intent.
            source = self._store.action(attempt.arguments["action"])
            attempt.intent = replace(
                attempt.act, resource=source.intent.resource,
                amount=source.intent.amount, currency=source.intent.currency,
            )

    def _check_labels(self, attempt: Attempt, *, trial: TokenVault | None = None) -> None:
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
            (trial or self.vault(intent.run_id))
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
            attempt.cap, intent.arguments, attempt.argument_labels, self._labels,
            vault=trial or self._vaults.get(intent.run_id),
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

    def _case_place(
        self, run_id: str, key: str | None, part: str | None, *,
        ask: Attempt | None = None, expired: bool = False,
    ) -> str | None:
        """Use the saved step. Only a checked proposal may ask about its holder."""
        state = self._store.load_run(run_id)
        if not state or not state.get("workflow_id"):
            if part is not None:
                raise ContractViolation("part: outside a workflow: use key instead")
            return key
        if key is not None or not state.get("case"):
            check_not_stopped(state=state, switched_off=None)
            raise ContractViolation('workflow: raw key: declare a case and use part="payment"')
        try:
            part = strict.text(part, "part")
        except ConfigurationError:
            part = ""
        if not part or run_id in part:
            raise ContractViolation('workflow: missing or unstable part: use part="payment"')
        key = digest([state["case"], state["current_step"], one_spelling(part)])
        if ask is None:
            return key
        if key != ask.idempotency_key:
            raise ContractViolation("workflow: step changed: read the current step")
        intent, principal = ask.act, ask.delegation.body.principal
        taken = life.TAKEN
        prior = self._prior(ask)
        if expired and (not prior or life.repeat(prior) != "restore"):
            return key
        if prior and prior.intent.run_id == run_id:
            self._existing(ask, prior)
            return key
        if prior or ask.cap.preview is not None:
            self._precheck_policy(ask)
        if prior is None:
            noes = self._store.denials(intent)
            if any(not self._approvals.case_visible(old, principal) for old, _ in noes):
                raise PolicyDenied(taken)
            ask.preview = self._preview(ask)
            asked = self._written_request(ask)
            ask.case_content = self._signer.tag("idempotency", canonical_json([asked, ask.preview]))
            if denied := refused_request(intent, ask.case_content, noes):
                raise denied_by_person(denied.intent.action_id)
            return key
        visible = self._approvals.case_visible(prior, principal)
        if visible and not self._matches(ask, prior):
            raise KeyConflict(life.CASE_CONFLICT)
        detail = {"case_part": intent.idempotency_key}
        if visible:
            detail["original_action_id"] = prior.intent.action_id
        self._store.append(self._event(intent, events.ACTION_DUPLICATE, detail))
        if life.repeat(prior) == "resume":
            raise OutcomeUnknown(taken, action_id=prior.intent.action_id if visible else "")
        try:
            receipt = self._settled(prior, run_id=run_id, whole=False)
        except OutcomeUnknown:
            if visible:
                raise
            raise OutcomeUnknown(taken, action_id="") from None
        if visible and record_answer(prior, self._audience, caller=(run_id, principal), keyed=True):
            ask.receipt = receipt
        else:
            ask.receipt = life.limited_receipt(
                receipt, run_id, intent, ask.cap.risk_tier, visible, taken,
            )
        return key

    def _holder(self, attempt: Attempt) -> ActionRecord | None:
        body = attempt.delegation.body
        for name in self._registry.family(attempt.cap.id):
            # A repeat containing an expired token comes here before there is an intent.
            if attempt.intent is None:
                key = self._scoped_key(replace(attempt, capability_id=name))
                tag = None
            elif name == attempt.cap.id:
                key, tag = attempt.act.idempotency_key, attempt.request_tag
            else:
                key, tag = attempt.former_tags[name]
            if key is None:
                return None
            held = self._store.action_by_key(
                tenant=body.tenant, capability=name, principal_id=body.principal.id, key=key,
                history=True,
            )
            if held and not can_retry(held, None if tag is None else (name, tag)):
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
        if not life.erased(prior):
            return same_subject(prior.intent.subject, intent.subject)
        return prior.subject_tag == self._subject_tag(intent)

    def _answer_repeat(self, attempt: Attempt) -> None:
        """The same key again means the same action again, never a second effect."""
        if attempt.part:
            self._case_place(attempt.act.run_id, None, attempt.part, ask=attempt)
        elif prior := self._prior(attempt):
            self._existing(attempt, prior)

    def _prior(self, attempt: Attempt) -> ActionRecord | None:
        intent = attempt.act
        prior = self._holder(attempt)
        if (prior and not attempt.part and prior.intent.build != self._build
                and (route := life.form_route(prior)) != "keep"
                and not self._matches(attempt, prior)
                and same_subject(prior.intent.subject, intent.subject)
                and prior.intent.purpose == intent.purpose):
            # A new release may require a field that the earlier form could not
            # express. Expiry and a previous caller can both have closed it.
            try:
                attempt.cap.normalise(prior.intent.arguments)
            except ValidationFailed:
                if self._release:
                    require_release(installed(self._store, self._release[0]), self._release)
                closed = deny(self, prior, "changed_form") if route == "close" else prior
                # Look for the replacement under any key, from the old question onward.
                query = replace(closed, written=attempt.written,
                                written_tag=self._written_tag_for(intent.tenant, attempt.written))
                retried = self._store.action_history(query).retried
                raise life.changed_form(closed, self._holder(attempt), retried) from None
        if prior is not None and (
            self._is_stranded(prior)
            # In this run ``resume`` says what became of it.
            or (prior.intent.run_id != intent.run_id and self._ran_out(prior, attempt.now))
        ):
            self._expire(prior)
            # Look again: someone else may have taken the key, or moved that action on.
            prior = self._holder(attempt)
        if attempt.part or (
            prior and life.review(prior) != "vote"
        ):
            return prior
        if denied := self._store.refusal(intent, attempt.request_tag):
            return denied
        for name, (key, tag) in attempt.former_tags.items():
            old = replace(intent, capability=name, idempotency_key=key)
            if denied := self._store.refusal(old, tag):
                return denied
        if prior is None and intent.idempotency_key is None:
            prior = self._same_read_waiting(attempt)
        return prior

    def _existing(self, attempt: Attempt, prior: ActionRecord) -> None:
        intent = attempt.act
        if not self._matches(attempt, prior):
            raise KeyConflict(life.CASE_CONFLICT if attempt.part else life.CONFLICT)
        if life.repeat(prior) == "refuse":
            self._note_repeat(intent, prior)
            raise denied_by_person(prior.intent.action_id)
        self._repeat(attempt, prior)

    def _repeat(self, attempt: Attempt, prior: ActionRecord) -> None:
        intent = attempt.act
        # A newer release may have written ``prior`` after this call was first checked.
        self._verifier.authenticate(attempt.delegation, audience=self._audience, resume=True)
        try:
            self._note_repeat(intent, prior)
        except StoreUnavailable:
            # The original is already on file. Never turn a dropped audit into a second effect.
            if life.repeat(prior) not in ("restore", "receipt"):
                raise
        attempt.receipt = self._matched(attempt, prior)

    def _matched(self, attempt: Attempt, prior: ActionRecord) -> ExecutionReceipt:
        """An authenticated repeat or resume. Keep the original bounds for execution."""
        body = attempt.delegation.body
        erased = life.erased(prior)
        beyond = None if erased else self._beyond(attempt, prior)
        answer = record_answer(prior, self._audience, caller=(body.run_id, body.principal),
                               keyed=attempt.row is None, live=beyond is None)
        if answer is None:
            raise ContractViolation("action: different owner: use the proposing run")
        if (attempt.new_until is not None and self._clock() >= attempt.new_until
                and (answer != "waiting" or prior.intent.run_id != body.run_id)):
            return self._status_only(prior)
        if beyond and life.review(prior) == "vote":
            if attempt.row is None:
                raise self._refuse(attempt, beyond)
            raise beyond
        if answer == "waiting":
            return self._continue(prior, attempt.delegation, attempt.board,
                                  new_until=attempt.new_until, now=attempt.now)
        whole = answer == "whole"
        # A statement with a live source may be rendered again for this run.
        render = attempt.statement is not None and beyond is None
        if render:
            render = "text" in self._releases(attempt)
            if render:
                try:
                    self._precheck_policy(attempt)
                except PolicyDenied:
                    render = False
            whole = whole and render
        receipt = self._settled(prior, run_id=body.run_id, whole=whole)
        intent = attempt.act
        if render and (text := life.rendering(prior, intent)) is not None:
            vault = self.vault(intent.run_id)
            held = prior.intent.labels | intent.labels
            labels = {"text": held} if held else {}
            output = vault.protect_tree({"text": text}, labels)
            mark_subject_read(self._store, intent.run_id)
            receipt = replace(receipt, output=output)
        return receipt

    def _beyond(self, attempt: Attempt, prior: ActionRecord) -> PolicyDenied | None:
        """Why this caller may not have what ``prior`` asked for, or ``None`` if they may.

        A helper that holds less must not finish what a wider one asked for. Whoever holds
        at least as much may, and so may anyone who could have asked for it themselves.
        """
        body, held = attempt.delegation.body, prior.delegation.body
        who, original = body.principal, held.principal
        if (who.kind != original.kind
                or who.auth_strength < original.auth_strength
                or who.session_risk > original.session_risk
                or body.workload != held.workload or body.break_glass != held.break_glass):
            return PolicyDenied("resume: authority changed: request a new review")
        if who.roles != original.roles:
            # Compare what the rules require for this request. A second grant of
            # the same rights changes neither the work nor its approval.
            def terms(
                intent: ActionIntent, caller: SignedDelegation, at: datetime,
            ) -> tuple[Any, ...]:
                state = self._policy._begin(intent, caller, attempt.cap, at, prior.read_labels)
                self._policy._deterministic(state, at)
                return (state.conditions, state.skipped, state.obligations,
                        state.permitted_fields, state.retention_class)

            try:
                original_terms = terms(prior.intent, prior.delegation, prior.created_at)
                if terms(attempt.act, attempt.delegation, attempt.now) != original_terms:
                    return PolicyDenied("resume: different terms apply: request a new review")
            except _Denied:
                return PolicyDenied("resume: rights changed: request a new review")
        if held.constraints.narrows(body.constraints) and (
            body.subject is None or same_subject(body.subject, held.subject)
        ):
            return None
        early = self._early_decision(attempt)
        return None if early is None else _denied(early)

    def _note_repeat(self, intent: ActionIntent, prior: ActionRecord) -> None:
        self._store.append(
            self._event(
                intent, events.ACTION_DUPLICATE, {"original_action_id": prior.intent.action_id}
            )
        )

    def _same_read_waiting(self, attempt: Attempt) -> ActionRecord | None:
        """Only a read under the original bounds may finish its outstanding approval."""
        if attempt.cap.risk_tier.has_side_effect:
            return None
        body = attempt.delegation.body
        return self.known(body.run_id, body.principal, (attempt.cap, None, attempt.written),
                          live=attempt)

    def _open_action(self, attempt: Attempt) -> None:
        """Spend the nonce, answering a race for the same key as a repeat."""
        if attempt.repeat_only:
            raise PolicyDenied(life.TIME_OVER, reason_code="run_time_over")
        if attempt.act.idempotency_key is None:
            self._propose(attempt)
            return
        for _ in range(KEY_ATTEMPTS):
            with suppress(KeyConflict):
                self._propose(attempt)
                return
            self._answer_repeat(attempt)
            if attempt.receipt is not None:
                return
            # The winner released the key before we read it.
        raise StoreUnavailable("others keep taking this key")

    def _undo_tags(self, intent: ActionIntent, raw: object) -> frozenset[str]:
        if value := id_text(raw):
            tag = events.undo_tag(self._signer.tag, intent.tenant, intent.party, value)
            return frozenset({tag})
        return frozenset()

    def _created_tags(self, record: ActionRecord, attempt: Attempt | None) -> frozenset[str]:
        if not attempt or not attempt.result or attempt.wrong_record:
            return record.created_tags
        # A later release can add an undo for a write. Keep ordinary reads out.
        if not record.compensation and not attempt.cap.risk_tier.has_side_effect:
            return record.created_tags
        # Compare the actual declared values, even when the caller gets a masked view.
        result = attempt.result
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
            if len(str(ref)) <= 4300 and canonical_json(ref):
                return None
        except (TypeError, ValueError):
            pass  # The interpreter can set a lower limit on decimal conversion.
        return "id too long: supply a shorter text or integer id"

    def _reply(self, attempt: Attempt, result: CapabilityResult) -> None:
        """Only plain values reach a receipt. A bad field cannot undo a payment."""
        ref = result.external_ref
        if ref is not None:
            attempt.lost_ref = self._reference_problem(ref)
            if attempt.lost_ref:
                ref = None
        report = result.disclosed
        if report is not None:
            # A set or a list names fields as plainly as a tuple. Text is not a list of names.
            try:
                if not isinstance(report, (tuple, list, set, frozenset)):
                    raise TypeError
                report = tuple(sorted(strict.text(name, "disclosed") for name in report))
            except (TypeError, ConfigurationError):
                attempt.invalid_output = True
                report = None
        output: Any = result.output
        kept: dict[str, Any] = {}
        bad: set[str] = set()
        if isinstance(output, dict):
            for key, value in output.items():
                try:
                    name = strict.text(key, "field")
                except ConfigurationError:
                    attempt.invalid_output = True
                    continue
                try:
                    if name in kept or name in bad:
                        raise ValueError
                    kept[name] = strict.output(value, "output")
                except (ValueError, ConfigurationError):
                    kept.pop(name, None)
                    bad.add(name)
        else:
            attempt.invalid_output = True
        attempt.invalid_output |= bool(bad)
        attempt.omitted = tuple(sorted(bad.intersection(s.name for s in attempt.cap.outputs)))
        attempt.result = CapabilityResult(
            kept, ref, report, result.subject, result.tenant,
        )

    def _observe(self, record: ActionRecord, attempt: Attempt, *, lookup: bool) -> ActionRecord:
        """Keep one report, even if the verifier or the process never comes back."""
        if not (attempt.wrong_record or (lookup and attempt.cap.compiled)):
            self._filter_output(attempt, record.permitted or frozenset(), record.obligations)
        result = attempt.result
        assert result is not None
        landed = True if lookup else None
        fields = life.resume_fields(record)
        prior = fields.get("output_tags", {})
        disclosed = result.disclosed
        reference = result.external_ref
        event = reply_event(self, record, attempt, lookup=lookup)
        if life.after_reply(record) in ("reject", "compare"):
            if (attempt.wrong_record or (reference is not None and record.given_ref is not None
                                         and reference != record.given_ref)
                    or (disclosed is not None and record.released is not None
                        and frozenset(disclosed) != record.released)
                    or any(prior[k] != self._output_tag(k, result.output[k])
                           for k in prior.keys() & result.output)):
                conflict(self._store, record, event)
            return report(self._store, record, event=event, landed=landed)
        if fields.get("lost_ref") and reference is None and not attempt.lost_ref:
            return report(self._store, record, event=event, landed=landed)
        attempt.pending_fields.update(
            subject=result.subject if not attempt.wrong_record else None,
            tenant=result.tenant if not attempt.wrong_record else None,
            disclosed=disclosed, lost_ref=attempt.lost_ref, output=attempt.output,
            clear=attempt.clear_labels, wrong_record=attempt.wrong_record,
        )
        gone = None
        if not attempt.wrong_record:
            if disclosed is not None:
                gone = frozenset(disclosed)
            elif not lookup and not attempt.cap.risk_tier.has_side_effect:
                gone = frozenset(attempt.output)
        return report(
            self._store, record, released=gone, pending_fields=attempt.pending_fields,
            event=event if lookup or attempt.wrong_record or attempt.invalid_output else None,
            landed=landed, late_event=event,
            given_ref=record.given_ref if reference is None else reference,
        )

    def _propose(self, attempt: Attempt) -> None:
        intent = attempt.act
        retention = self._kept_for(attempt)
        proposal = ActionRecord(
                intent=intent,
                delegation=attempt.delegation,
                created_at=attempt.now,
                updated_at=attempt.now,
                agent_note=attempt.agent_note,
                board=attempt.board,
                request_tag=attempt.request_tag, case_content=attempt.case_content,
                former_tags=attempt.former_tags,
                written=attempt.written,
                written_tag=self._written_tag_for(intent.tenant, attempt.written),
                read_labels=attempt.read,
                retention_class=retention,
                summary=attempt.cap.summary,
                switches=self._switches(attempt),
                release=self._release,
                touches=attempt.cap.touches,
                subject_tag=self._subject_tag(intent),
                party_tag=events.party_tag(self._signer.tag, intent.tenant, intent.party)
                if intent.party is not None else None,
                writes_address=not attempt.cap.address_arguments.isdisjoint(intent.arguments),
                checks_address=self._checks_address(attempt),
                requirement=attempt.cap.approval or FALLBACK_REQUIREMENT,
                tier=attempt.cap.risk_tier,
                lookup_required=attempt.cap.reconciler is not None,
                verifier_required=attempt.cap.verifier is not None,
                compensation=attempt.cap.compensation_capability,
                undoes=self._registry.undoes(attempt.cap.id),
                return_of=intent.arguments.get(RETURN_OF.name),
                resource_argument=attempt.cap.bindings.resource,
                output_names=frozenset(o.name for o in attempt.cap.outputs),
                undo_tags=self._undo_tags(intent, intent.resource),
                resource_tag=events.resource_tag(self._signer.tag, intent.tenant, intent.resource)
                if intent.resource is not None else "",
        )
        self._store.create_action(
            proposal, [
                self._event(
                    intent,
                    events.ACTION_PROPOSED,
                    {
                        "capability": intent.capability,
                        "capability_version": intent.capability_version,
                        "risk_tier": attempt.cap.risk_tier.value,
                        "parties": sorted({events.hold_target(form) for form in
                                           events.party_forms(self._signer.tag, intent)}),
                        "purpose": intent.purpose,
                    },
                    protected={"arguments": intent.arguments, "agent_note": attempt.agent_note},
                    retention_class=retention,
                )
            ],
        )
        attempt.row = proposal

    def _early_decision(self, attempt: Attempt) -> PolicyDecision | None:
        return self._policy.precheck(
            intent=attempt.act,
            delegation=attempt.delegation,
            capability=attempt.cap,
            read=attempt.read,
            authority_at=attempt.authority_at or attempt.now,
        )

    def _precheck_policy(self, attempt: Attempt) -> None:
        """Prohibitions and scope, before any system or model is asked anything."""
        early = self._early_decision(attempt)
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
        self._may_know(attempt, signals=None)

    def _ask_guardrail_judge(self, attempt: Attempt) -> None:
        """Look for injection and leakage. The guard asks; the caller cannot skip it."""
        advice = {k: v for k, v in attempt.advice.items() if k in TIGHTENING_ADVICE}
        if attempt.board is not None:
            advice.update(board_concern=attempt.board.concern,
                          board_confidence=attempt.board.confidence)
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
                caller=attempt.delegation, release=self._release,
                run_id=intent.run_id,
                tenant=intent.tenant,
                actor=attempt.delegation.body.workload.service,
                principal_id=intent.principal_id,
                purpose=intent.purpose,
                risk_tier=attempt.cap.risk_tier,
                subject=attempt.delegation.body.subject,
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
            egress_permitted_class=(
                attempt.cap.class_for(intent.destination).value
                if intent.destination is not None else ""
            ),
            propose_risk_tier=True,
        )
        attempt.signals = {**advice, **reading.signals}

    def _decide_with_signals(self, attempt: Attempt) -> None:
        """The full decision. Signals can turn a yes into a review or a no."""
        self._may_know(attempt, signals=attempt.signals)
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
            or (attempt.part and any(same_part(attempt.act, old)
                                     for old, _ in self._store.denials(attempt.act)))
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
            preview=attempt.preview if attempt.preview is not None else self._preview(attempt),
            releases=self._releases(attempt),
            excluded=self._conflicted(attempt),
            address_changes=changes,
            read_before=self.read_before(attempt.act.run_id, attempt.act.tenant),
            emergency=self._emergency(attempt),
        )
        assert attempt.row is not None
        self._store.move_action(
            attempt.action_id, revision=attempt.row.revision, events=[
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
        ):
            raise PolicyDenied(
                life.BUILD_CHANGED,
                reason_code="stale_code",
            )

    def _recheck_approval(self, attempt: Attempt) -> None:
        """Count the votes again, now, just before spending them."""
        if attempt.approval_id is None:
            return
        tally = count_votes(self._store, self._signer, attempt.approval_id, now=attempt.now)
        if tally.item.action_digest != attempt.act.digest:
            raise PolicyDenied("the approval is for another action", reason_code="digest_mismatch")
        questions.require(tally, self._conflicted(attempt))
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
                    "statement: words changed: close the old request before a new vote",
                    reason_code="stale_preview",
                )
            attempt.preview = preview
        self._gather_facts(attempt)
        self._may_know(attempt, signals=attempt.signals)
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
        if attempt.row is None:
            raise ContractViolation("an action must be stored before it starts")
        released = self._releases(attempt)
        if ruling.permitted_fields is not None:
            released &= ruling.permitted_fields
        # A grant can narrow the fetch without changing the approved send.
        outbound = released if attempt.cap.risk_tier.has_side_effect else None
        if attempt.grant is not None and attempt.grant.fields is not None:
            released &= attempt.grant.fields
        expires, through = self._fact_deadlines(attempt)
        preview = attempt.preview or {}
        budget = WORKING.get()
        if budget is None:
            raise ContractViolation("start: missing budget: enter through submit or resume")
        budget.check_time()  # paid up to here, should the handler never come back
        conditions = StartConditions(
            clock=self._clock,
            switches=self._switches(attempt),
            conflicts_with=self._conflicts(attempt.cap),
            limits=tuple(self._limit_checks(attempt.cap, attempt.act)),
            grant_expires_at=attempt.grant.expires_at if attempt.grant else None,
            facts_expire_at=expires,
            facts_through=through,
            build=self._build,
            release=self._release,
            waiver_ends_at=attempt.ruling.waiver_ends_at,
            undo_names=self._registry.undo_names,
            address_undos=self._registry.address_undos,
            caller_until=attempt.new_until,
            caller=attempt.caller or attempt.delegation,
            check_time=budget.check_time,
            premise=attempt.premise,
            rendering=preview.get("text") if attempt.cap.compiled else None,
            rendering_tag=statement_tag(self._signer.tag, preview["text"])
            if attempt.premise and "text" in preview else None,
        )
        record = self._store.begin_action(
            attempt.action_id, revision=attempt.row.revision,
            approval_id=attempt.approval_id,
            conditions=conditions,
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
            released=released, outbound=outbound if outbound != released else None,
        )
        attempt.row = record
        attempt.now = record.updated_at
        attempt.approvers = record.approvers
        if attempt.grant is not None:
            attempt.grant = replace(attempt.grant, approvers=record.approvers)

    def _fact_deadlines(self, attempt: Attempt) -> tuple[datetime | None, datetime | None]:
        """Expiry excludes its instant. Maximum age includes the last instant."""
        ends = [utc(f.expires_at) for f in attempt.references if f.expires_at is not None]
        through = []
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
                ends.append(utc(fact.expires_at))
            if condition.max_age is not None:
                through.append(utc(fact.observed_at) + condition.max_age)
        return min(ends, default=None), min(through, default=None)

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
        now = attempt.now
        ruling = attempt.ruling
        fields = frozenset(spec.name for spec in attempt.cap.outputs)
        fields &= ruling.effective.fields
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
        attempt.grant = replace(grant, preview=attempt.preview, approvers=attempt.approvers)

    def _run_handler(self, attempt: Attempt) -> None:
        """Do it. Anything but a clean answer leaves the outcome unknown."""
        if attempt.grant is None:
            raise ContractViolation("no credential was minted")
        if attempt.cap.handler is None:
            raise ContractViolation("a prohibited capability has nothing to run")
        if self._clock() >= attempt.grant.expires_at:
            # The start is on file and nothing was sent, so this much is certain.
            self._did_not_run(attempt, CredentialUnavailable("the credential ran out"))
        refusal: NotExecuted | None = None
        returned = False
        begun = time.monotonic()  # the wall clock can be set while the handler works
        try:
            try:
                result = attempt.cap.handler(attempt.act, attempt.grant)
                returned = True
            finally:
                attempt.duration_ms = max(1, math.ceil((time.monotonic() - begun) * 1000))
            result = strict.record(result, CapabilityResult, "handler")
        except NotExecuted as exc:
            refusal = exc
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
            return
        # Close outside the except block so the private message is not in __context__.
        if refusal is not None:
            self._did_not_run(attempt, refusal)
        raise OutcomeUnknown(PublicCode.OUTCOME_UNKNOWN.value, action_id=attempt.action_id)

    def _check_result(self, attempt: Attempt) -> None:
        """A wrong read releases nothing. A wrong write may already have landed."""
        result = attempt.result
        assert result is not None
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
            if read and life.interruption(attempt.row)[0] == "interrupt":
                fields = ", ".join(f"{name}=record.{name}" for name in wrong)
                self._did_not_run(attempt, PolicyDenied(
                    f"record: {' and '.join(wrong)} missing or different: "
                    f"return CapabilityResult({fields})",
                    reason_code="wrong_record",
                ))
            attempt.wrong_record = True
            attempt.verdict = life.check_answer(False)

    def _verify_effect(self, attempt: Attempt) -> None:
        """Ask whether it landed. "No error" is not the same as "it happened"."""
        assert attempt.result is not None
        if attempt.wrong_record or attempt.cap.verifier is None:
            return
        try:
            answer = attempt.cap.verifier(attempt.act, attempt.result)
            answer = strict.optional(strict.boolean)(answer, "verifier")
        except Exception:
            answer = None
        attempt.verdict = life.check_answer(answer, attempt.lost_ref)

    def _release_output(self, attempt: Attempt) -> None:
        """Keep the permitted answer before asking for a verdict."""
        assert attempt.result is not None
        record = attempt.row
        assert record is not None
        attempt.row = retry(
            self._store, record, lambda: self._observe(record, attempt, lookup=False)
        )

    def _output_tag(self, name: str, value: Any) -> str:
        """Compare a later reply even when only a masked value was kept."""
        return self._signer.tag("idempotency", canonical_json(["reply", name, value]))

    def _filter_output(
        self, attempt: Attempt, fields: frozenset[str] | None, obligations: frozenset[str],
    ) -> None:
        assert attempt.result is not None
        released, _ = project_output(
            attempt.cap, attempt.result.output,
            fields, attempt.act.requested_fields,
        )
        attempt.pending_fields["output_tags"] = {
            key: self._output_tag(key, value) for key, value in released.items()
        }
        released, attempt.hidden_removed = visible(released)
        by_field = {s.name: s.label for s in attempt.cap.outputs if s.label and s.name in released}
        clear = self.agent_clear_labels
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

    def _record_outcome(self, attempt: Attempt) -> None:
        """Close the action and write the receipt, with any disclosure entry."""
        store, intent, ruling = self._store, attempt.act, attempt.ruling
        kind, confirmed, reason = life.completion(attempt.verdict, attempt.wrong_record)
        record = attempt.row
        assert record is not None
        receipt = issue(self, record, confirmed, attempt)
        retain = Obligation.RETAIN_AS_RECORD in ruling.obligations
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
        verdict = life.verdict(attempt.verdict)
        payload: dict[str, Any] = {"capability": intent.capability, "verified": verdict}
        if reason:
            detail["reason_code"] = reason
        closing = [self._event(intent, kind, {**payload, **_took(attempt)}, protected=detail,
                               retention_class=ruling.retention_class if retain else None)]
        closing += events.disclosure(record, record.released, certain=confirmed)
        retry(store, record, lambda: store.move_action(
            attempt.action_id, revision=record.revision, events=closing, receipt=receipt,
            pending_fields=life.remaining(record, attempt.verdict),
            created_tags=self._created_tags(record, attempt),
            clear_labels=attempt.clear_labels, reason_code=reason,
        ), verdict)
        if reason == "not_checked":
            life.not_checked(attempt.action_id, life.resume_fields(record))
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

    def _may_know(self, attempt: Attempt, *, signals: Mapping[str, float] | None) -> None:
        """Run the engine and stop on a denial."""
        attempt.decision = self._policy.evaluate(
            intent=attempt.act,
            delegation=attempt.delegation,
            capability=attempt.cap,
            read=attempt.read,
            facts=attempt.facts,
            board=attempt.board,
            signals=signals,
            now=attempt.now,
            authority_at=attempt.authority_at or attempt.now,
        )
        if (signals is not None and attempt.decision.effect is not Effect.DENY
                and not attempt.decision.complete):
            raise PolicyDenied("decision: incomplete: supply all signals", reason_code="incomplete")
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
        assert attempt.row is not None
        self._store.move_action(
            attempt.action_id, revision=attempt.row.revision, events=[
                self._event(
                    attempt.act,
                    events.ACTION_NOT_EXECUTED,
                    _took(attempt),
                    protected={"reason_code": reason, "detail": str(cause)},
                )
            ],
            reason_code=reason,
            given_ref=attempt.result.external_ref if attempt.result else None,
        )
        raise NotExecuted("the action did not run")

    def _limits(self, cap: Capability) -> Iterator[Limit]:
        """A return can put back the same units even without a limit of its own."""
        yield from cap.limits
        if RETURN_OF not in cap.arguments:
            return
        units = {limit.of for limit in cap.limits}
        for original in self._registry.all():
            if original.compensation_capability != cap.id:
                continue
            for limit in original.limits:
                if limit.of and limit.of not in units:
                    units.add(limit.of)
                    # Only what is still out bounds this one. Its own limits come from above.
                    # A return can only meet what this subject got, so read no one else's.
                    scope = LimitScope.SUBJECT if cap.bindings.subject else LimitScope.TENANT
                    yield replace(limit, scope=scope, max_count=None,
                                  max_total=sys.maxsize)

    def _limit_checks(self, capability: Capability, intent: ActionIntent) -> list[LimitCheck]:
        keys = {
            LimitScope.PRINCIPAL: intent.principal_id,
            LimitScope.SUBJECT: intent.subject,
            LimitScope.RESOURCE: intent.resource,
            LimitScope.TENANT: intent.tenant,
        }
        checks = []
        for limit in self._limits(capability):
            if limit.of and limit.of not in intent.arguments:
                continue
            if limit.currency is not None and Identity.currency(limit.currency) != intent.currency:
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
            projected = replace(attempt.act, requested_fields=self._releases(attempt))
            preview = attempt.cap.preview(projected)
            shown = strict.mapping(preview, "preview", strict.optional_text)
        except Exception as exc:
            fault = type(exc).__name__
        if fault:
            raise FactUnavailable(f"preview: unavailable ({fault}): provide text names and values")
        for name, text in shown.items():
            if problem := format_problem(name) or format_problem(text):
                raise PolicyDenied(f"preview: {problem}", reason_code="hidden_character")
        return dict(shown)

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

    @staticmethod
    def _uncertain(record: ActionRecord, fields: frozenset[str] | None) -> list[EventDraft]:
        return events.disclosure(record, fields, certain=False)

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
            if questions.review(earlier) and earlier.action_id == attempt.action_id:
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
        clear = frozenset() if redact else self.agent_clear_labels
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
            shown = vault.view(
                rest, by_field, clear=clear, typed=vault.typed_in(record.written),
                fields=rest.keys(),
            )
            if shown.clear:
                self._store.add_run_labels(record.intent.run_id, shown.clear)
            return {name: done.get(name, shown.data.get(name)) for name in kept}
        except Exception:
            return {}

    def _settled(
        self, record: ActionRecord, *, run_id: str, whole: bool = True
    ) -> ExecutionReceipt:
        """A repeat can release output only to the original run with full access."""
        if (record.approval_id and life.repeat(record) == "refuse"
                and questions.vetoes(self._store.approval(record.approval_id)[1])):
            raise denied_by_person(record.intent.action_id)
        duplicate, original = life.previous(record, whole)
        if original and whole and record.intent.run_id == run_id:
            return replace(duplicate, output=self._answer(record, original))
        return duplicate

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
        "board": ruling.board,
        "facts": [
            {"name": f.name, "holds": f.holds, "source": f.source, "ref": f.ref}
            for f in ruling.facts
        ],
        "waived_facts": sorted(ruling.waived_facts),
        "rules": ruling.matched_rules,
    }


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


def release(store: Store, record: ActionRecord, *, abandoned: bool = False,
            claim: datetime | None = None, event: EventDraft | None = None) -> ActionRecord:
    if claim and life.claim(record) != claim:
        return record
    return report(store, record, checking=None, abandoned=abandoned, event=event)


def _local(store: Store, audience: str, purpose: str) -> tuple[ActionRecord, ...]:
    return tuple(r for query in life.filters(purpose) for r in store.actions(**query)
                 if r.delegation.body.audience == audience)


def recovery(store: Store, audience: str) -> tuple[tuple[ActionRecord, ...], ...]:
    return (_local(store, audience, "dispatch"), _local(store, audience, "proposed"),
            tuple(r for r in _local(store, audience, "lookup") if life.claim(r)))


def _resume(guard: TransactionGuard, record: ActionRecord, attempt: Attempt) -> ExecutionReceipt:
    """Resume from the saved reply. Only ask for evidence that is still missing."""
    store = guard._store
    intent, action = attempt.act, attempt.action_id
    ask, pending, verdict = life.resume(record)
    result = attempt.answer = (
        None if not ask else guard._ask_reconciler(attempt.cap, intent))
    if result is None and not pending and verdict is None:
        raise OutcomeUnknown(
            life.NO_REPLY,
            action_id=action,
        )
    if isinstance(result, CapabilityResult):
        guard._reply(attempt, result)
        guard._check_result(attempt)
        record = retry(store, record, lambda: guard._observe(record, attempt, lookup=True))
    elif result is not None:
        record = retry(store, record, lambda: report(
            store, record, landed=result,
            event=reply_event(guard, record, attempt, lookup=True),
        ))
    response = life.after_reply(record, result is False)
    if response == "absent":
        return finish_lookup(guard, record, None, True)
    rejected = response == "reject"
    fields = life.resume_fields(record)
    if "output" in fields and "output" not in attempt.pending_fields:
        attempt.output = fields["output"]
        attempt.clear_labels = fields["clear"]
        attempt.wrong_record = fields["wrong_record"]
        attempt.lost_ref = fields["lost_ref"]
        attempt.result = CapabilityResult(
            attempt.output, record.given_ref, fields["disclosed"], fields["subject"],
            fields["tenant"],
        )
    elif attempt.result is None:
        attempt.result = CapabilityResult()
        guard._check_result(attempt)
    if rejected or attempt.wrong_record:
        attempt.verdict = life.check_answer(False)
    elif verdict is not None:
        attempt.verdict = life.check_answer(verdict)
    else:
        guard._verify_effect(attempt)
    choice, landed, reason = life.after_check(
        record, attempt.verdict, attempt.wrong_record, attempt.answer)
    if choice == "conflict":
        conflict(store, record, reply_event(guard, record, attempt, lookup=True))
    if choice == "confirm" and attempt.cap.compiled:
        attempt.output = guard._delivered_words(record)
    return finish_lookup(guard, record, attempt, choice in ("read", "confirm"),
                         landed, reason, rejected)


def finish_lookup(
    guard: TransactionGuard, record: ActionRecord, attempt: Attempt | None, complete: bool,
    landed: bool = False, reason: str = "", rejected: bool = False,
) -> ExecutionReceipt:
    action = record.intent.action_id
    result = attempt.answer if attempt else None
    verdict = life.verdict(attempt.verdict) if attempt else None
    proof: list[EventDraft] = []
    detail: dict[str, Any] | None = None
    receipt = None
    if complete:
        landed = attempt is not None
        if attempt:
            receipt = issue(guard, record, True, attempt)
    else:
        assert attempt
        receipt = issue(guard, record, False, attempt, rejected)
        notes = ("landed",) if landed else ("reconciler found nothing",) if result is False else ()
        receipt = replace(receipt, notes=notes)
        detail = {"reason_code": reason, "lookup": result and True}
    if (landed and attempt and record.released is not None
            and life.disclosure_due(record, attempt.verdict, attempt.wrong_record)):
        proof = events.disclosure(record, record.released, certain=True)
    store = guard._store
    event = guard._event(record.intent, life.RECONCILED,
                         {"landed": landed if complete or landed else None}, protected=detail)
    settled = retry(store, record, lambda: store.move_action(
        action, revision=record.revision, checking=life.claim(record),
        reason_code=reason, events=[event, *proof], receipt=receipt,
        pending_fields=life.remaining(record, attempt.verdict) if attempt and not complete else {},
        created_tags=guard._created_tags(record, attempt),
        clear_labels=attempt.clear_labels if attempt else record.clear_labels,
    ), verdict)
    if receipt is None:
        raise NotExecuted("reconciliation confirmed that nothing happened")
    if complete:
        return replace(receipt, output=guard._answer(settled, receipt))
    if result is False:
        raise OutcomeUnknown(
            life.NO_DELIVERY,
            action_id=action,
        )
    if reason == "not_checked":
        life.not_checked(action, life.resume_fields(record))
    if not landed:
        raise OutcomeUnknown(
            life.NO_CHECK,
            action_id=action,
        )
    life.still_unverified(action, missing_result=result is True and reason != "wrong_record"
                           and not receipt.external_ref)


def conflict(store: Store, record: ActionRecord, event: EventDraft) -> Never:
    retry(store, record, lambda: report(
        store, record, event=event, conflict=True, landed=True,
    ))
    raise OutcomeUnknown(
        life.DISPUTE,
        action_id=record.intent.action_id,
    )


def reply_event(guard: TransactionGuard, record: ActionRecord, attempt: Attempt,
                *, lookup: bool) -> EventDraft:
    detail: dict[str, Any] = {}
    if isinstance(attempt.answer, bool):
        detail |= {"landed": attempt.answer, "verifier": life.verdict(attempt.verdict)}
    elif (result := attempt.result) is not None:
        detail |= dict(reference=result.external_ref, disclosed=result.disclosed,
                       wrong_record=attempt.wrong_record,
                       invalid_output=attempt.invalid_output,
                       output=attempt.output, lookup=lookup)
    if attempt.omitted:
        detail.update(omitted=attempt.omitted, advice="Return these fields as plain text.")
    return guard._event(record.intent, events.REPLY_OBSERVED, {}, protected=detail)


def issue(guard: TransactionGuard, record: ActionRecord, confirmed: bool,
          attempt: Attempt, rejected: bool = False) -> ExecutionReceipt:
    base, reused = life.receipt_for(record, attempt.verdict, confirmed, rejected)
    if reused:
        return base
    return replace(
        base,
        output=attempt.output,
        external_ref=guard._shown_ref(
            record.intent.run_id, id_text(attempt.result.external_ref)
            if attempt.result and not attempt.wrong_record else None
        ),
    )


def retry(
    store: Store, record: ActionRecord, save: Callable[[], Any], verdict: bool | None = None,
) -> Any:
    """Repeat only the same write. Never run the effect or verifier again."""
    try:
        return save()
    except (ContractViolation, StoreUnavailable) as error:
        current = store.action(record.intent.action_id)
        if isinstance(error, StoreUnavailable) and current == record:
            try:
                save()
            except (ContractViolation, StoreUnavailable):
                current = store.action(record.intent.action_id)
                if verdict is not None and current == record:
                    report(store, record, released=record.released,
                           pending_fields={**life.resume_fields(record), "verdict": verdict})
        if verdict is not None and current != record:
            report(store, record, verdict=verdict)
        raise


def _refusal(store: Store, key: str) -> Literal["unknown", "retry", "refused"]:
    try:
        record = store.action(key)
    except Exception:
        return "unknown"
    return life.refusal(record)


def deny(guard: TransactionGuard, record: ActionRecord, code: str,
         event: EventDraft | None = None) -> ActionRecord:
    kind = life.closing_event(record, code)
    if event is None:
        retryable = code in life.NEVER_STARTED
        public = PublicCode.UNAVAILABLE if retryable else PublicCode.NOT_PERMITTED
        event = guard._event(record.intent, kind, {"public_code": public.value,
                             "retryable": retryable}, protected={"reason_code": code})
    elif kind != event.event_type:
        event = guard._event(record.intent, kind, event.payload, protected=event.protected)
    return guard._store.move_action(record.intent.action_id, revision=record.revision,
                                    events=[event], reason_code=code)

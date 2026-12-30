"""``AgentRun``: what a team writes against.

Everything here goes through a control. There is no ``http()``, no raw model call and
no way to read a credential. A team that can only do governed things does not have to
remember which ones those are.

``act`` takes a capability name and arguments. It does not take an amount, a purpose
or a destination next to them, because in 0.1 it did, and the policy checked those
while the handler used the arguments.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import InitVar, dataclass, field, replace
from datetime import datetime, timedelta
from functools import wraps
from typing import TYPE_CHECKING, Any, Concatenate, ParamSpec, TypeVar

from ..canonical import CanonicalEncodingError, digest, one_spelling, readable, utc
from ..contracts.action import ExecutionReceipt
from ..contracts.delegation import Constraints, SignedDelegation
from ..contracts.evidence import EventDomain
from ..contracts.identity import Principal
from ..contracts.judgment import JudgmentResult, Question, State, SystemOne
from ..contracts.risk import RiskTier
from ..contracts.store import EventDraft
from ..errors import (
    ApprovalRequired,
    AttenuationViolation,
    BudgetExhausted,
    CausewayError,
    ConfigurationError,
    ContractViolation,
    KeyConflict,
    NotExecuted,
    OutcomeUnknown,
    PolicyDenied,
    PublicCode,
    StoreUnavailable,
    ValidationFailed,
)
from ..evidence import events
from ..gateway.model_budget import ModelUse
from ..gateway.model_gateway import ModelClient, ModelReply, RunContext
from ..gateway.transaction_guard import _Continuation, public_code
from ..judgment.counting import CountingJudge
from ..judgment.questions import GUARDRAIL_QUESTIONS_VERSION
from ..knowledge.memory import MemoryEntry, MemoryScope
from ..knowledge.retrieval import RetrievalResult, is_query
from ..life import action as life
from ..life import model as calls
from ..life import run as runs
from ..life import signin as sessions
from ..protect.vault import WITHHELD
from ..runtime.budgets import BudgetLedger, _timed
from ..runtime.workflow import (
    STEP_SCOPE,
    Checkpoints,
    RunState,
    active_step,
    check_step,
    ended_after,
)
from ..verify.falsify import FalsificationReport, FalsificationSuite
from ..verify.supervisors import BoardDecision, ReviewCase, Supervisor, SupervisorBoard
from .report import RunReport, report_for
from .speech import Said

if TYPE_CHECKING:  # pragma: no cover
    from .platform import Platform


_P = ParamSpec("_P")
_R = TypeVar("_R")


def _active(
    call: Callable[Concatenate[AgentRun, _P], _R],
) -> Callable[Concatenate[AgentRun, _P], _R]:
    """Check before starting the clock. Even a failed call would write usage."""
    timed = _timed(call, charged=False)

    @wraps(call)
    def checked(run: AgentRun, /, *args: _P.args, **kwargs: _P.kwargs) -> _R:
        run._unless_ended()
        run._refresh()
        return timed(run, *args, **kwargs)

    return checked


def _as_plain(bounds: Constraints) -> dict[str, Any]:
    """The bounds of a run, as they are stored with it.

    Letter for letter. Written in another way, an accent would let the run reach another
    resource after a restart than before, or not its own.
    """

    def listed(values: frozenset[str] | None) -> list[str] | None:
        return None if values is None else sorted(values)

    amount, tier = bounds.max_amount, bounds.max_risk_tier
    return {
        "max_amount": None if amount is None else str(amount),
        "currencies": listed(bounds.currencies),
        "destinations": listed(bounds.destinations),
        "resources": listed(bounds.resources),
        "data_classes": listed(bounds.data_classes),
        "max_risk_tier": None if tier is None else tier.value,
    }


@dataclass(slots=True)
class _RunHandle:
    """Keep the supplied envelope separate from what the run presents at resume."""

    platform: Platform = field(repr=False)
    delegation: InitVar[SignedDelegation]
    _delegation: SignedDelegation = field(init=False)
    _until: datetime | None = field(default=None, init=False, repr=False)
    _deadline: datetime = field(init=False, repr=False)
    """New work ends at the first expiry unless the app supplies a sign-in deadline."""
    budget: BudgetLedger
    parent_run_id: str | None = None
    pending: dict[str, Any] | None = None
    """The action this run waits for. Set by ``act`` and stored by the workflow."""
    _done: list[str] = field(default_factory=list, repr=False)
    """What the current step already asked for and got. A step that continues starts from
    the top, and may ask for these again."""
    _paused: bool = field(default=False, init=False, repr=False)
    _step_capabilities: frozenset[str] | None = field(default=None, repr=False)
    _parent: AgentRun | None = field(default=None, repr=False)
    _effect: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def __post_init__(self, delegation: SignedDelegation) -> None:
        self._delegation = delegation
        self._deadline = delegation.body.expires_at
        # A new handle made from a delegation must share the same counters too.
        self.budget._bind(self.platform._store, delegation.body.run_id)


class AgentRun(_RunHandle):
    """One run, for one person, for one purpose."""

    __slots__ = ()

    @property
    def delegation(self) -> SignedDelegation:
        """Pass the run's current authority when resuming a waiting action."""
        return self._renew(resume=True)

    def _refresh(self) -> None:
        if self._deadline == self._until and self.platform.clock() < self._deadline:
            self._delegation = self._renew()

    def _renew(
        self, *, resume: bool = False, proposal: bool = False,
    ) -> SignedDelegation:
        """Only begin and spawn give a handle the right to renew."""
        signed = self._delegation
        if self._until is None:
            return signed
        now = self.platform.clock()
        if not self.platform.guard._session_live(signed, now) or now >= self._until:
            if resume or proposal:
                return signed
            action_id = self._pending_id() if self.pending else None
            raise self.platform.guard._sign_in_for(self.run_id, self.principal, action_id)
        issued = signed.body.issued_at
        if now < issued + (signed.body.expires_at - issued) / 2:
            return signed
        if ((resume or proposal) and self._deadline != self._until
                and not self._waiting()):
            return signed
        if resume and self.platform.guard._has_ended(self.run_id):
            return signed
        self._unless_ended()
        self.platform.verifier.authenticate(signed, audience=self.platform.audience)
        continuation = resume and self._deadline != self._until
        fresh = self.platform.issuer._renew(signed, now, self._until, continuation)
        if continuation and now < self._deadline:
            return _Continuation(signed.body, signed.signature, signed.key_id,
                                 signed.algorithm, fresh)
        return fresh

    @property
    def run_id(self) -> str:
        """This run's id."""
        return self._delegation.body.run_id

    @property
    def principal(self) -> Principal:
        """The person the run acts for."""
        return self._delegation.body.principal

    @property
    def tenant(self) -> str:
        """The tenant the run belongs to."""
        return self._delegation.body.tenant

    @property
    def model_use(self) -> ModelUse:
        """The model calls and tokens this run may use and has used. Its subagents, the
        guard's own judge and every other process with this run count here too."""
        return self.platform.models.budget_of(self.run_id, tenant=self.tenant)

    def identity(self) -> dict[str, Any]:
        """Who and what this run is for. A resumed run must match."""
        body = self._delegation.body
        return {
            "audience": body.audience,
            "tenant": body.tenant,
            "principal_id": body.principal.id,
            "purpose": body.purpose,
            "subject": body.subject,
            "capabilities": sorted(body.capabilities),
            "constraints": _as_plain(body.constraints),
        }

    # -- acting ---------------------------------------------------------------

    @_active
    def say(
        self, statement: str, *, action: str | None = None, channel: str = "reply",
        key: str | None = None, part: str | None = None,
    ) -> Said:
        """Deliver a registered statement about one action or with fixed words."""
        name = f"say.{statement}"
        with self._noted(name):
            if not self.platform.registry.has(name):
                self._charge_tool_call()
            cap = self.platform.registry.get(name)
        arguments: dict[str, Any] = {"channel": channel}
        if cap.bindings.subject:
            arguments[cap.bindings.subject] = self._delegation.body.subject
        if action is not None:
            arguments["action"] = action
        receipt = self.act(name, arguments, key=key, part=part)
        return self._said(receipt, statement, (action,) if action else ())

    def _said(
        self, receipt: ExecutionReceipt, statement: str, sources: tuple[str, ...],
    ) -> Said:
        plan, shown = life.statement(receipt)
        # A replay after a build change or loss of the vault can confirm delivery
        # without releasing the old words. Never invite a second delivery.
        if plan == "show":
            with suppress(ContractViolation, ValidationFailed):
                vault = self.platform.guard.vault(self.run_id)
                text = vault.resolve_tree({"text": shown})[0]["text"]
                return Said(str(text), shown, receipt.action_id, statement, sources)
        if plan != "refuse":
            return Said(WITHHELD, WITHHELD, receipt.action_id, statement, sources)
        raise PolicyDenied(
            "statement: answer unavailable: consult the original receipt",
            reason_code="value_missing",
        )

    @_active
    def quote(
        self, citation: str, *, channel: str = "reply", key: str | None = None,
        part: str | None = None,
    ) -> Said:
        """Quote a reviewed document as it stands."""
        request = {"citation": citation, "channel": channel}
        receipt = self.act("say.quote", request, key=key, part=part)
        return self._said(receipt, "quote", (citation,))

    def report(self, *, reader: Principal | None = None) -> RunReport:
        """Read this run's actions and outcomes from the store."""
        store = self.platform.store
        history = store.events(run_id=self.run_id)
        report = report_for(
            self.run_id, store, history, self.tenant,
            self.platform.registry.undo_names,
        )

        if reader is not None:
            return replace(report, custody=self.platform.custody(run_id=self.run_id, reader=reader))
        return report

    def _charge_tool_call(self) -> None:
        self.budget.charge_tool_call()

    @_timed
    def act(
        self,
        capability_id: str,
        arguments: Mapping[str, Any],
        *,
        key: str | None = None, part: str | None = None,
        note: str = "",
        board: BoardDecision | None = None,
    ) -> ExecutionReceipt:
        """Propose one action, or one governed read.

        Give effects a stable ``part`` inside workflows and a ``key`` outside. Reviewers see
        ``note`` as the agent's words. ``board`` can only make the decision stricter.
        """
        with self._noted(capability_id):
            capability_id = self.platform.registry.proposal_name(
                capability_id, self._charge_tool_call
            )
            registry = self.platform.registry
            if part is not None or (registry.has(capability_id)
                                    and registry.get(capability_id).risk_tier.has_side_effect):
                key = self.platform.guard._case_place(self.run_id, key, part)
            try:
                self._charge_tool_call()
            except (BudgetExhausted, PolicyDenied) as stop:
                if isinstance(stop, BudgetExhausted) or stop.recovery() == "run_ended":
                    prior = self._recorded(capability_id, arguments, key, spent=True)
                    if prior is not None:
                        return prior
                raise
            self._check_step(capability_id)
            if key and self.platform.guard._has_ended(self.run_id):
                prior = self._recorded(capability_id, arguments, key)
                if prior is not None:
                    return prior
            if not isinstance(arguments, Mapping):
                raise PolicyDenied("arguments: not an object: use a mapping",
                                   reason_code="invalid_request")
            try:
                asked = self._asked(capability_id, arguments, key)
            except CanonicalEncodingError:
                raise PolicyDenied(
                    "arguments: cannot encode: use Unicode text and finite numbers",
                    reason_code="invalid_request",
                ) from None
        step = self._step()
        effect = registry.has(capability_id) and not registry.get(capability_id)._while_waiting
        # A helper can enter while the first call is still asking for its approval.
        if effect and not step._effect.acquire(blocking=False):
            with self._noted(capability_id):
                raise ContractViolation(
                    "run: two effects at once: finish the current action first"
                )
        try:
            return self._act(step, asked, capability_id, arguments, key, part, note, board)
        finally:
            if effect:
                step._effect.release()

    def _recorded(
        self, name: str, arguments: Mapping[str, Any], key: str | None, *, spent: bool = False,
    ) -> ExecutionReceipt | None:
        body = self._delegation.body
        if name not in body.capabilities or not isinstance(arguments, Mapping):
            return None
        cap = self.platform.registry.get(name)
        now = self.platform.clock()
        expired = ((self._until is not None and now >= self._until)
                   or not self.platform.guard._session_live(self._delegation, now))
        if cap.risk_tier.has_side_effect:
            if not (key or cap.compiled):
                return None
        elif not expired:
            return None
        self._check_step(name)
        self.platform.verifier.authenticate(self._delegation, audience=self.platform.audience)
        guard = self.platform.guard
        try:
            prior = guard.known(self.run_id, self.principal, (cap, key, cap.as_written(arguments)),
                                body.subject, body.purpose, resolve=not expired)
        except KeyConflict as exc:
            raise PolicyDenied(str(exc), reason_code=KeyConflict.reason_code) from None
        if prior is None:
            return None
        if not expired and life.repeat(prior) == "resume":
            if not spent:
                return None
            refusal = PolicyDenied("run: action still waits: no calls remain")
            refusal.public_code = PublicCode.LIMIT_REACHED
            refusal.action_id = prior.intent.action_id
            raise refusal
        return guard._status_only(prior)

    def _act(
        self, step: AgentRun, asked: str, capability_id: str, arguments: Mapping[str, Any],
        key: str | None, part: str | None, note: str, board: BoardDecision | None,
    ) -> ExecutionReceipt:
        if step.pending and (previous := self.platform.guard._read(step._pending_id())):
            same = step.pending["asked"] == asked
            if same and previous.intent.run_id != self.run_id:
                step.pending = None  # A colleague must present the key again.
            elif not same and life.finished(previous):
                step.pending = None
        if step.pending is not None and step.pending["asked"] == asked:
            # A helper may still hold the answer after its parent ended the run.
            # A finished action would return it without another start check.
            self._unless_ended()
            unsure = bool(step.pending.get("unknown"))
            try:
                return step._attempt(asked, lambda: self.budget._paid(
                    self._deadline, self.platform.guard.resume, step._pending_id(),
                    run_id=self.run_id, caller=self.delegation,
                    board=board.advice() if board else None,
                ))
            except NotExecuted:
                if not unsure:
                    raise
            # It was in doubt, and now it is certain that nothing happened. So the step may
            # ask once more. That is a new action, with every check and approval of its own.
        with self._noted(capability_id):
            if (step.pending is not None and asked not in step._done
                    and not self.platform.registry.get(capability_id)._while_waiting):
                if part and step._paused and "approval_id" in step.pending:
                    raise ApprovalRequired(
                        "one part waits: return from the step", action_id=step._pending_id(),
                        approval_id=step.pending["approval_id"], run_id=step.run_id,
                    )
                raise ContractViolation(
                    "run: request differs: finish the pending action first"
                )

            now = self.platform.clock()
            repeat = now >= self._deadline or not self.platform.guard._session_live(
                self._delegation, now
            )
            if repeat:
                answer = self._recorded(capability_id, arguments, key)
                if answer is not None:
                    return answer
            parent = self._renew(proposal=True)
            if self._until is not None and now >= parent.body.expires_at:
                raise PolicyDenied(life.TIME_OVER, reason_code="run_time_over")
            direct = None if part is not None else key
            scoped = self.platform.issuer.attenuate(
                parent, capabilities=frozenset({capability_id}), idempotency_key=direct, now=now,
            )

        def submit() -> ExecutionReceipt:
            return self.budget._paid(
                self._deadline, self.platform.guard.submit, capability_id=capability_id,
                arguments=arguments, delegation=scoped, repeat_only=repeat, part=part,
                idempotency_key=direct, agent_note=note, board=board.advice() if board else None,
            )

        # Something this step already did, asked again on the way to what it waits for.
        # The guard answers a repeat from the store, and the wait is not over.
        return submit() if step.pending is not None else step._attempt(asked, submit)

    def _asked(self, capability_id: str, arguments: Mapping[str, Any], key: str | None) -> str:
        """What a call asks for, so that a step can be held to it. 40 and 40.00 are one."""
        registry = self.platform.registry
        if registry.has(capability_id):
            arguments = registry.get(capability_id).as_written(arguments)
        if isinstance(key, str):
            key = one_spelling(key)
        return digest({"capability": capability_id, "arguments": arguments, "key": key})

    def _pending_id(self) -> str:
        if self.pending is None:
            raise ContractViolation("nothing is pending")
        return str(self.pending["action_id"])

    def _attempt(self, asked: str, call: Any) -> ExecutionReceipt:
        """Run a guard call, and remember what to wait for if it does not finish."""
        try:
            receipt: ExecutionReceipt = call()
        except (ApprovalRequired, OutcomeUnknown) as pause:
            if not pause.action_id:  # A private action in another run. Retry by case only.
                self.pending = None
                raise
            self.pending = {"action_id": pause.action_id, "asked": asked, "done": list(self._done)}
            if isinstance(pause, ApprovalRequired):
                self._paused = True
                self.pending["approval_id"] = pause.approval_id
            else:
                self.pending["unknown"] = True
            raise
        except (PolicyDenied, NotExecuted) as refusal:
            if isinstance(refusal, NotExecuted) or not refusal.retryable:
                self.pending = None
            raise
        self.pending = None
        self._done.append(asked)
        return receipt

    @contextmanager
    def limited_to(self, capabilities: frozenset[str]) -> Iterator[None]:
        """Hold this run to what the current workflow step declared."""
        self._unless_ended()
        before = self._step_capabilities
        current = self._declared()
        self._step_capabilities = capabilities if current is None else capabilities & current
        self._paused = False
        token = STEP_SCOPE.set(self)
        self._done = list(self.pending["done"]) if self.pending else []
        try:
            yield
        finally:
            STEP_SCOPE.reset(token)
            self._step_capabilities = before

    @contextmanager
    def _noted(self, *capabilities: str, counts: str = "tool_calls") -> Iterator[None]:
        """Put a refusal on record that the guard never gets to see. ``counts`` names what
        the call is charged as."""
        try:
            yield
        except CausewayError as refusal:
            self._reject(
                refusal.reason_code,
                *capabilities,
                code=public_code(refusal),
                detail=str(refusal),
                counts=counts,
            )
            raise

    def _reject(
        self,
        reason_code: str,
        *asked: str,
        code: PublicCode,
        detail: str = "",
        counts: str = "tool_calls",
    ) -> None:
        """Record that something was refused before it reached the guard.

        For an adapter that turns a call away itself. If the store is down the refusal
        still stands, and only its record is missing.
        """
        over = getattr(self.budget, counts) - getattr(self.budget.budget, f"max_{counts}")
        if reason_code == BudgetExhausted.reason_code and (
            over > 1 or getattr(self.budget._call, "repeated", False)
        ):
            return  # Said once. After that, a loop would fill the store and nothing else.
        with suppress(StoreUnavailable):
            self._record(
                events.DELEGATION_REJECTED,
                {"public_code": code.value},
                protected={
                    "reason_code": reason_code,
                    "detail": detail,
                    "capabilities": self.platform.registry.refused_names(asked),
                },
                domain=EventDomain.IDENTITY,
            )

    def _check_step(self, capability: str) -> None:
        check_step(self.run_id, capability, self._declared())

    def _step(self) -> AgentRun:
        step = active_step(self.run_id) or self
        while step._parent and step._declared() is not None:
            step = step._parent
        return step

    def _declared(self) -> frozenset[str] | None:
        """A helper keeps the ceiling it inherited when the parent changes steps."""
        step = active_step(self.run_id)
        limits = (self._step_capabilities, step._step_capabilities if step else None,
                  self._parent._declared() if self._parent else None)
        held = [limit for limit in limits if limit is not None]
        return frozenset.intersection(*held) if held else None

    # -- ending ---------------------------------------------------------------

    def _waiting(self) -> bool:
        return bool(self.platform.store.actions(
            run_id=self.run_id, tenant=self.tenant, **life.waiting_filter(False)
        ))

    def end(self, *, reason: str = "") -> RunState:
        """End once for every handle. Work already started can finish or be reconciled."""
        store = self.platform._store
        cancel = self._waiting()
        while True:
            raw = store.load_run(self.run_id)
            if raw and runs.next_work(raw) == "closed":
                return self._closed(RunState.from_json(raw, run_id=self.run_id))
            before = raw or self._without_workflow().as_json()
            event, snapshot = runs.close(before, self.run_id, cancel)
            state = RunState.from_json(snapshot)
            state.budget = self.budget.snapshot()
            try:
                if store.swap_run(
                    self.run_id, runs.request(state.as_json()), was=raw,
                    event=self._end_event(state, reason, event, requester=True),
                ):
                    return self._closed(state)
            except PolicyDenied as exc:
                if exc.reason_code != "work_open":
                    raise
                cancel = True
            except ContractViolation as exc:
                return self._closed(ended_after(self, exc))

    def keep_budget(self) -> None:
        """Store what this run uses as it goes, for a run without a workflow that must
        survive a restart. Picks up what an earlier process used under the same run id, and
        shares one ceiling with any other process that holds it now."""
        store = self.platform._store
        raw = store.load_run(self.run_id)
        if raw is not None:
            if runs.next_work(raw) == "closed":
                return  # A restarted server still needs to answer that its session ended.
            if raw.get("workflow_id"):
                raise ContractViolation("budget: workflow owns this run: resume its saved step")
            self.budget.restore(raw["budget"])

        def keep() -> None:
            while True:
                raw = self._unless_ended()
                state = self._without_workflow() if raw is None else RunState.from_json(
                    raw, run_id=self.run_id
                )
                state.budget = self.budget.snapshot()
                try:
                    if store.swap_run(self.run_id, runs.request(state.as_json()), was=raw):
                        return
                except ContractViolation:
                    self._unless_ended()
                    raise

        self.budget.keep = keep
        if raw is None:
            keep()

    def _unless_ended(self) -> Mapping[str, Any] | None:
        """What is on file for this run. An ended run is refused like any other action of
        one: nothing was tried, so nobody has to look whether it happened."""
        raw = self.platform._store.load_run(self.run_id)
        if raw is not None and runs.next_work(raw) == "closed":
            raise PolicyDenied("run: has ended: begin a new run", reason_code="run_ended")
        return raw

    def _without_workflow(self) -> RunState:
        return runs.enter(self.run_id, None, self.identity())

    def _close(self, state: RunState, *, record: Checkpoints, detail: str = "") -> RunState:
        """Save the final step or block it until outstanding work is settled."""
        pending, state.pending = state.pending, None
        self.budget.pause()
        state.budget = self.budget.snapshot()
        if not state.error:
            try:
                self.budget._check_elapsed()
            except BudgetExhausted as spent:
                state.error, detail = spent.reason_code, str(spent)
        event = runs.outcome(state)
        try:
            state = record.finish(runs.change(state, event), self._end_event(state, detail, event))
        except PolicyDenied as exc:
            if exc.reason_code != "work_open":
                raise
            state.pending, state.data = pending, record.given()
            state = runs.change(state, runs.BLOCK, error=exc.reason_code)
            state = record.finish(state, self._draft(runs.BLOCK, self.standing(state)))
        return self._closed(state) if runs.next_work(state.as_json()) == "closed" else state

    def _end_event(self, state: RunState, detail: str, event: str, *,
                   requester: bool = False) -> EventDraft:
        """The one event for the end of this run. It is written with the end itself, so of
        two workers that end a run only the first one gives the reason."""
        proof: dict[str, Any] = {
            "error": state.error, "detail": readable(detail), "budget": state.budget,
        }
        if requester:
            proof.update(signin=sessions.sign_in_time(self.principal.authenticated_at),
                         automatic=False)
        return self._draft(event, self.standing(state), protected=proof)

    def versions(self, state: RunState | None = None) -> dict[str, Any]:
        """Which version of everything that decides what a run does, for its open events."""
        body = self._delegation.body
        flow = {}
        if state is not None and state.workflow_id:
            flow = {"workflow": state.workflow_id, "workflow_version": state.workflow_version}
        return {
            **flow,
            "agent_version": body.agent_version,
            "policy_version": self.platform.policy.version,
            "question_set_version": GUARDRAIL_QUESTIONS_VERSION,
        }

    def standing(self, state: RunState) -> dict[str, Any]:
        """Where a run is and what it has used, for the event at a pause or at the end.

        ``None`` means that nobody counted it, and is not zero. ``active_seconds`` is time
        spent working. How long the run took with all its waiting is the time between its
        first and its last event.
        """
        used: Mapping[str, Any] = state.budget
        models = self.platform.models.use(self.run_id)
        return {
            **self.versions(state),
            "step": state.current_step or None,
            "steps": len(state.history),
            "tool_calls": used.get("tool_calls"),
            "active_seconds": used.get("active_seconds"),
            **calls.display(models),
        }

    def _closed(self, state: RunState) -> RunState:
        """What follows once the end is on file, and only then.

        What waited was closed in the same write. This drops the values this process holds.
        If it stops halfway, calling ``end`` again does the rest.
        """
        self.budget.keep = None
        self.pending = None
        with suppress(StoreUnavailable):
            self.budget.pause()
        self.platform._cleanup(self.run_id, self.tenant, self._delegation)
        return state

    # -- judging --------------------------------------------------------------

    def judge(
        self, labels: Mapping[str, frozenset[str]] | None = None, *,
        risk_tier: RiskTier,
    ) -> SystemOne:
        """The judgment model, behind the model gateway. Every call is charged to this run
        before it is made, whoever makes it.

        ``labels`` says which protected data sits in which part of the state, so the
        gateway can mask what the model is not cleared for.
        """
        if not isinstance(risk_tier, RiskTier):
            raise ConfigurationError("risk_tier: unknown: use a RiskTier")
        def current() -> SystemOne:
            self._refresh()
            return self.platform.models.judge_for(
                self._context(risk_tier),
                self.platform.guard.vault(self.run_id),
                labels or {},
            )

        budget = self.budget
        check = self._unless_ended

        class TimedJudge(CountingJudge):
            def ask(self, state: State, questions: dict[str, Question]) -> JudgmentResult:
                check()
                self.inner = current()
                with budget._working():
                    return super().ask(state, questions)

        return TimedJudge(current(), charge=lambda questions: budget.check_in())

    def _context(self, risk_tier: RiskTier) -> RunContext:
        body = self._delegation.body
        return RunContext(
            caller=self._delegation,
            release=self.platform.guard._release,
            run_id=body.run_id,
            tenant=body.tenant,
            actor=body.workload.service,
            principal_id=body.principal.id,
            purpose=body.purpose,
            risk_tier=risk_tier,
            subject=body.subject,
        )

    @_active
    def complete(
        self,
        model_id: str,
        client: ModelClient,
        messages: Sequence[Mapping[str, Any]],
        *,
        labels: Mapping[str, frozenset[str]] | None = None,
        risk_tier: RiskTier = RiskTier.R1_INTERNAL_READ,
    ) -> ModelReply:
        """Send messages to a model of the catalogue. The reply is untrusted text.

        ``labels`` says which protected data sits under which field name, so the gateway can
        mask what the model is not cleared for. ``risk_tier`` is that of the decision the
        answer will inform. The call and its tokens are charged to this run, which its
        subagents share.
        """
        self.budget.check_in()
        return self.platform.models.complete(
            self._context(risk_tier), self.platform.guard.vault(self.run_id),
            model_id, client, messages, labels or {},
        )

    @_active
    def ask(
        self,
        state: State,
        questions: Mapping[str, Question],
        *,
        risk_tier: RiskTier,
        labels: Mapping[str, frozenset[str]] | None = None,
    ) -> JudgmentResult:
        """Ask a batch of typed questions."""
        return self.judge(labels, risk_tier=risk_tier).ask(state, dict(questions))

    @_active
    def falsify(
        self,
        suite: FalsificationSuite,
        state: State,
        *,
        risk_tier: RiskTier,
        subject: str = "",
        labels: Mapping[str, frozenset[str]] | None = None,
    ) -> FalsificationReport:
        """Try to break a claim, and record what survived."""
        report = suite.run(self.judge(labels, risk_tier=risk_tier), state, subject=subject)
        self._record(
            events.FALSIFICATION_RUN,
            {
                "suite": report.suite_id,
                "verdict": report.verdict.value,
                "refuted": len(report.refutations),
            },
            protected={"refutations": [finding.falsifier_id for finding in report.refutations]},
            domain=EventDomain.JUDGMENT,
        )
        return report

    @_active
    def deliberate(
        self,
        case: ReviewCase,
        supervisors: Sequence[Supervisor],
        *,
        labels: Mapping[str, frozenset[str]] | None = None,
    ) -> BoardDecision:
        """Ask a board of model supervisors, each with a narrow charter."""
        decision = SupervisorBoard(list(supervisors)).deliberate(
            case, self.judge(labels, risk_tier=case.risk_tier)
        )
        self._record(
            events.BOARD_DELIBERATED,
            {"outcome": decision.outcome.value, "members": len(decision.verdicts)},
            protected={
                "rationale": decision.rationale,
                "verdicts": [
                    {
                        "supervisor": verdict.supervisor_id,
                        "position": verdict.position.value,
                        "findings": [finding.code for finding in verdict.findings],
                    }
                    for verdict in decision.verdicts
                ],
            },
            domain=EventDomain.JUDGMENT,
        )
        return decision

    # -- knowledge ------------------------------------------------------------

    def _check_switches(self, asked: str) -> None:
        """Documents and notes pass neither the guard nor the model gateway, so the
        switches that stop everything are read here."""
        off = self.platform._store.switched_off(["all", f"tenant:{self.tenant}"])
        if off is None:
            return
        refusal = PolicyDenied(f"{off} is switched off", reason_code="kill_switch")
        self._record(
            events.POLICY_DENIED,
            {"public_code": refusal.public_code.value, "retryable": False},
            protected={"reason_code": refusal.reason_code, "detail": str(refusal), "asked": asked},
            domain=EventDomain.POLICY,
        )
        raise refusal

    @_active
    def retrieve(
        self, query: str, *, limit: int = 5, allowed_labels: frozenset[str] = frozenset()
    ) -> RetrievalResult:
        """Search documents this person may see, for this run's purpose.

        Labelled documents are left out unless their label is named here. The text comes
        back in clear, so a label is refused unless the agent's model is cleared for it,
        and the run is marked as having read it. To read protected data that the model may
        not see, use a capability. Read clear values, copy tokens exactly and never
        pass on the marker [withheld].

        A document whose class is not on the card of the app's ``agent_model`` is left out.
        Without an ``agent_model`` your own code is the reader. Either way the run has read
        that class from here on, and no model with a lower card gets anything from it.
        """
        self._check_switches("retrieve")
        vault = self.platform.guard.vault(self.run_id)
        # For the record. A card code in it may not be kept there either.
        shown = vault.view(
            {"query": query}, {}, written=is_query, to_agent=False, fields={"query"}
        )
        asked = shown.data["query"]
        if matched := vault.take_silent_matches():
            self.platform._store.append(
                events.hidden_value_written(self.platform.signer, self._delegation.body, matched)
            )
        agent_model = self.platform.spec.agent_model
        reader = self.platform.models.card(agent_model) if agent_model else None
        reader_day = utc(self.platform.clock()).date()
        if reader and not self.platform.models.may_read(reader, reader_day):
            raise PolicyDenied(
                "reader: inactive: use a current model", reason_code="reader_inactive"
            )
        refused = sorted(allowed_labels - self.platform.guard.agent_clear_labels)
        if refused:
            self._record(
                events.RETRIEVAL_PERFORMED,
                {"returned": 0},
                protected={"query": asked, "refused_labels": refused},
                domain=EventDomain.RETRIEVAL,
            )
            raise PolicyDenied(
                "the agent's model is not cleared for that label",
                reason_code="label_not_cleared",
            )
        # Ranking must leave no subject mark. Commit it with the read below.
        result = self.platform.retrieval._prepare(
            query, delegation=self._delegation, allowed_labels=allowed_labels,
            declared=self._declared(),
            limit=limit, now=self.platform.clock(), reader=reader,
        )
        pages = [
            events.page_tag(self.platform.signer.tag, self.tenant, citation)
            for citation in result.citations
        ]
        reads = {c.read_via for c in result.chunks if c.read_via}
        switches = sorted({s for name in reads for s in self.platform.guard._read_switches(name)})
        event = self._draft(
            events.RETRIEVAL_PERFORMED,
            {"returned": len(pages), "withheld": result.withheld, "pages": pages,
             "switches": switches},
            protected={"query": asked, "citations": list(result.citations)},
            domain=EventDomain.RETRIEVAL,
        )
        try:
            self.budget.check_in()
            self.platform._store.commit_read(
                (self._delegation, self.platform.guard._release), event,
                labels=frozenset(c.label for c in result.chunks if c.label is not None),
                level=self.platform.retrieval._read_class(result.chunks),
                personal=any(
                    c.subject is not None or c.resource is not None for c in result.chunks
                ),
                reader=agent_model, reader_day=reader_day if reader else None,
            )
            self.budget._sync()
        except BudgetExhausted as spent:
            self._record(
                events.RETRIEVAL_PERFORMED,
                {"returned": 0},
                protected={"query": asked, "reason_code": spent.reason_code},
                domain=EventDomain.RETRIEVAL,
            )
            raise
        vault.view(*result.labelled_state(), clear=allowed_labels)
        for chunk in result.chunks:
            vault.note_shown(chunk.text)
        return result

    @_active
    def remember(
        self,
        key: str,
        value: str,
        *,
        scope: MemoryScope = MemoryScope.TASK,
        provenance: str = "agent",
        case_id: str | None = None,
        ttl: timedelta | None = None,
    ) -> MemoryEntry:
        """Write an untrusted working note with the labels of what this run saw."""
        self._check_switches("remember")
        return self.platform.memory.write(
            delegation=self._delegation, vault=self.platform.guard.vault(self.run_id),
            key=key, value=value, scope=scope, provenance=provenance, case_id=case_id,
            ttl=ttl, now=self.platform.clock(),
        )

    def recall(
        self, key: str, *, scope: MemoryScope = MemoryScope.TASK, case_id: str | None = None
    ) -> MemoryEntry | None:
        """Read an untrusted working note from this run."""
        # The vault drops its tokens if another process ended this run.
        vault = self.platform.guard.vault(self.run_id)
        with self.budget._working():
            self._refresh()
            self._check_switches("recall")
            return self.platform.memory.read(
                delegation=self._delegation,
                vault=vault,
                scope=scope,
                key=key,
                case_id=case_id,
                now=self.platform.clock(),
            )

    # -- evidence -------------------------------------------------------------

    @_active
    def record(self, event_type: str, *, protected: Mapping[str, Any] | None = None) -> None:
        """Write an event of your own into the run's evidence.

        Its name starts with ``app.`` and what it says belongs in ``protected``. The names
        of the platform are refused: an application could otherwise put on record that
        something happened, was approved or was answered, when it was not.
        """
        events.check_app_type(event_type)
        self._record(event_type, protected=protected)

    def _record(
        self,
        event_type: str,
        payload: Mapping[str, Any] | None = None,
        *,
        protected: Mapping[str, Any] | None = None,
        domain: EventDomain = EventDomain.AGENT,
        by_principal: bool = False,
    ) -> None:
        self.platform._store.append(
            self._draft(
                event_type, payload, protected=protected, domain=domain, by_principal=by_principal
            ),
        )

    def _draft(
        self,
        event_type: str,
        payload: Mapping[str, Any] | None = None,
        *,
        protected: Mapping[str, Any] | None = None,
        domain: EventDomain = EventDomain.AGENT,
        by_principal: bool = False,
    ) -> EventDraft:
        body = self._delegation.body
        return EventDraft(
            domain=domain,
            event_type=event_type,
            run_id=self.run_id,
            tenant=self.tenant,
            actor=body.principal.id if by_principal else body.workload.service,
            payload=payload or {},
            protected=protected,
            subject_ref=(
                events.subject_ref(self.platform.signer, tenant=body.tenant, subject=body.subject)
                if body.subject
                else None
            ),
        )

    # -- subagents ------------------------------------------------------------

    @_active
    def spawn(
        self,
        *,
        capabilities: frozenset[str],
        purpose: str | None = None,
        constraints: Constraints | None = None,
        max_risk_tier: RiskTier | None = None,
        lifetime: timedelta | None = None,
    ) -> AgentRun:
        """Spawn a helper within this run's authority, step and shared budget.

        Name resources, destinations and data classes in Platform.begin to pass them on.
        """
        with self._noted(*capabilities, counts="subagents"):
            declared = self._declared()
            if declared is not None and capabilities <= self._delegation.body.capabilities:
                capabilities = capabilities & declared
            self.budget.charge_subagent()
            held, asked = self._delegation.body.constraints, constraints or Constraints()
            narrowed = held.meet(asked)
            for name in ("resources", "destinations", "data_classes"):
                if getattr(held, name) is None and getattr(asked, name):
                    raise AttenuationViolation(
                        f"this run names no {name}, so it has none to hand on; "
                        "name them in begin()"
                    )
            if max_risk_tier is not None:
                narrowed = narrowed.meet(Constraints(max_risk_tier=max_risk_tier))
            now = self.platform.clock()
            child = self.platform.issuer.attenuate(
                self._delegation, capabilities=capabilities, constraints=narrowed,
                purpose=purpose, lifetime=lifetime, now=now,
            )
        self._record(
            events.DELEGATION_ATTENUATED,
            {"depth": child.body.depth, "capabilities": sorted(capabilities)},
            domain=EventDomain.IDENTITY,
        )
        helper = AgentRun(
            platform=self.platform, delegation=child, budget=self.budget,
            parent_run_id=self.run_id, _step_capabilities=declared, _parent=self,
        )
        helper._until = self._until
        if lifetime is not None and self._until is not None and lifetime < self._until - now:
            helper._until = now + lifetime
        if helper._until is not None:
            helper._deadline = min(self._deadline, helper._until)
        return helper

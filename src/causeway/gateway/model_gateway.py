"""Every model call goes through here, including the platform's own judge.

A model endpoint is a destination. Asking a judge "is this wire suspicious?" sends
the wire to whoever runs the judge. In 0.1 the raw arguments went out before policy
ran and the model catalog was never read. Now each call does the same things in the
same order:

1. The run has not read, in clear, anything this model may not see. If it has, the
   text about to be sent may restate it in words no pattern finds, so nothing goes.
2. The card allows this model for this data and this risk tier, and in production it
   meets the profile. No operator has switched the model off.
3. Values the model is not cleared for become tokens, in the data and the questions.
4. The run's high-water mark records what the model is about to see in clear.
5. The most this call can use is taken from the run's budget, and ``model.called`` is
   written with it. Only then does the payload leave, so a crash cannot hide that
   something was sent, and no call is made that was not paid for. See ``model_budget``.
6. The answer is checked against the question, and what was used replaces what was
   reserved. The call has a time, also when it failed.

A run that is out of budget raises ``BudgetExhausted``. Any other refusal raises
``ModelRefused``. Both send nothing. A failure to answer raises ``JudgmentUnavailable`` or
``ModelUnavailable``. None returns a default.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, Final, Protocol, runtime_checkable

from .. import strict
from ..authority.signer import Signer
from ..authority.verifier import DelegationVerifier
from ..canonical import canonical_json, utc
from ..contracts.delegation import SignedDelegation
from ..contracts.evidence import EventDomain
from ..contracts.identity import DataClass, same_subject
from ..contracts.judgment import (
    Choice,
    JudgmentResult,
    Noul,
    Question,
    Score,
    State,
    SystemOne,
    Usage,
)
from ..contracts.labels import LabelScheme
from ..contracts.policy import PublicCode
from ..contracts.risk import RiskTier
from ..contracts.store import EventDraft, ModelReservation, Store
from ..errors import (
    BudgetExhausted,
    CausewayError,
    ConfigurationError,
    ContractViolation,
    JudgmentUnavailable,
    LimitReached,
    NotSent,
    PolicyDenied,
)
from ..evidence.events import subject_ref
from ..ids import new_id
from ..judgment.questions import GroundingState
from ..judgment.validation import (
    ReplyFault,
    checked_usage,
    known_usage,
    validate_answers,
)
from ..life import model as calls
from ..life import run as runs
from ..protect.egress import outbound_marks
from ..protect.vault import FieldLabels, Path, TokenVault, View, _as_set
from ..registry.models import ModelCard, ModelCatalog, ModelKind, ModelRefused
from ..required import UNSET
from ..runtime.budgets import RunBudget
from .model_budget import ModelBudgets, ModelUse

if TYPE_CHECKING:
    from ..sdk.app import Daily



FAILURES_BEFORE_REST: Final = 3
REST_SECONDS: Final = 60
"""A call that fails is charged in full, because nobody knows what it used. So a model that
failed three times in a row is passed over for a minute, if another one can answer."""


class ModelUnavailable(CausewayError):
    """An ordinary model did not answer, or answered in the wrong shape."""

    reason_code = "model_unavailable"

    def __init__(self, message: str, *, detail: str = "") -> None:
        super().__init__(message)
        self.detail = detail


class _MissingModel(ConfigurationError):
    """Only the reply constructor can supply this fixed advice."""

    detail = "model reply: say which model answered: served_by='...'"

    def __init__(self, usage: Usage) -> None:
        super().__init__(self.detail)
        self.usage = known_usage(usage)


_Who = tuple[str, str, str]
"""Whose failures count together: tenant and type of client."""


class _Failed(Exception):
    """One model failed. The next one may be asked."""

    def __init__(self, model_id: str, error: ModelUnavailable) -> None:
        super().__init__(model_id)
        self.model_id, self.error = model_id, error


@dataclass(frozen=True, slots=True)
class RunContext:
    """Whose call this is, taken from the run's signed envelope."""

    run_id: str
    tenant: str
    actor: str
    purpose: str
    risk_tier: RiskTier
    """The tier of the decision the answer will inform."""
    subject: str | None
    """The person the run or the action is about. No default: a call that forgets it is
    missing from that person's history, and nothing would show it."""
    principal_id: str | None = None
    """The signed-in person when the actor is a workload."""
    caller: SignedDelegation | None = field(default=None, repr=False)
    release: tuple[str, str] | None = None


@dataclass(frozen=True, slots=True)
class ModelReply:
    """What an ordinary model said. Untrusted text, whoever runs the model."""

    text: str
    input_tokens: int | None = None
    """Leave it out if the provider did not say. ``None`` is unknown, which is not zero:
    the run is then charged at least its reservation and the known count."""
    output_tokens: int | None = None
    if TYPE_CHECKING:
        served_by: str = field(kw_only=True)
    else:
        served_by: str = field(default=UNSET, kw_only=True)

    def __post_init__(self) -> None:
        # Missing and malformed names have different accounting. Check the
        # spelling with the card, after recovering any credible token counts.
        name = strict.plain(self.served_by)
        if not isinstance(name, str) or not name.strip():
            raise _MissingModel(Usage(self.input_tokens, self.output_tokens))
        object.__setattr__(self, "served_by", name)
        object.__setattr__(self, "text", strict.plain(self.text))


@runtime_checkable
class ModelClient(Protocol):
    """The adapter a deployment writes for its model provider."""

    def complete(
        self, model_id: str, messages: Sequence[Mapping[str, Any]], *, max_tokens: int
    ) -> ModelReply:
        """Send within the reservation. Raise NotSent only if no attempt left."""
        ...


@dataclass(frozen=True, slots=True)
class _Outbound:
    """A payload that passed every check, ready to send."""

    card: ModelCard
    reservation: ModelReservation
    data: Any
    unlabelled: Any = None
    facts: dict[str, Any] = field(default_factory=dict)
    """Open facts about the payload."""


@dataclass(frozen=True, slots=True)
class _Call:
    """One call with a reservation, ready to send."""

    id: str
    """Joins the end of a call to its start. A start without an end is a call that is still
    going, or was lost with its process."""
    card: ModelCard
    reserved: int
    began: float


_BASELINE: Final = DataClass.INTERNAL
"""Unlabelled business text is internal, not public, until someone says otherwise."""


class ModelGateway:
    """The single route from a run to any model."""

    def __init__(
        self,
        catalog: ModelCatalog,
        store: Store,
        labels: LabelScheme,
        *,
        signer: Signer,
        judge: SystemOne,
        judge_model_id: str,
        agent_model: str | None = None,
        approved: Callable[[ModelCard], bool] = lambda _: True,
        daily: Daily | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        timer: Callable[[], float] = time.monotonic,
        release: tuple[str, str] | None = None,
        audience: str = "tool-gateway",
    ) -> None:
        """``signer`` makes the keyed reference to the person each call is about.
        ``approved`` says whether a card meets what the deployment demands of every model.
        It is asked at each call. ``timer`` measures how long a call takes, in seconds. A
        wall clock can be set back in the middle of one."""
        self._catalog = catalog
        self._store = store
        self._labels = labels
        self._signer = signer
        self._judge = judge
        self._judge_model_id = judge_model_id
        self._agent_model = agent_model
        self._release, self._audience = release, audience
        self._approved = approved
        from ..sdk.app import Daily

        self._budgets = ModelBudgets(store, daily or Daily(), clock)
        self._clock = clock
        self._timer = timer
        self._failures: dict[tuple[str, ...], tuple[int, float]] = {}
        """Failures in a row for each model, and when the last was. For this process only."""

    def open_budget(
        self, run_id: str, *, tenant: str, budget: RunBudget, principal_id: str | None = None
    ) -> None:
        """Give a run its model budget. ``Platform.begin`` does this. No call is made for a
        run without one, and a second budget can only lower the first."""
        self._budgets.open(
            run_id,
            tenant=tenant,
            principal_id=principal_id,
            max_calls=budget.max_model_calls,
            max_tokens=budget.max_model_tokens,
        )

    def budget_of(self, run_id: str, *, tenant: str) -> ModelUse:
        """``use`` for a run that was begun. Refuses for any other."""
        return self._budgets.held(run_id, tenant=tenant)

    def use(self, run_id: str) -> ModelUse | None:
        """What a run may use and has used, in every process that holds it, or ``None`` if it
        was never begun."""
        return self._budgets.use(run_id)

    @property
    def judge_model_id(self) -> str:
        """The catalog id of the judge."""
        return self._judge_model_id

    def card(self, model_id: str) -> ModelCard:
        """The terms one approved model may be used under."""
        return self._catalog.get(model_id)

    def may_read(self, card: ModelCard, day: date) -> bool:
        return self._approved(card) and card.informs(RiskTier.R1_INTERNAL_READ, day=day)

    def agent_available(self) -> bool:
        """Tool results may reach the reader long after the platform starts."""
        if self._agent_model is None:
            return True
        card = self.card(self._agent_model)
        return self.may_read(card, self._clock().astimezone(UTC).date()) and (
            self._store.switched_off([f"model:{card.id}"]) is None
        )

    def judge_for(
        self,
        run: RunContext,
        vault: TokenVault,
        data_labels: FieldLabels,
        *,
        written_by_agent: bool = False,
    ) -> GatewayJudge:
        """The judgment model, as one run may use it.

        ``data_labels`` maps a field name, at any depth of the state, to the labels its
        value carries. ``TokenVault.resolve_tree`` returns this for an action's
        arguments. Say ``written_by_agent`` when the state is what an agent proposed, so
        that a value it guessed is not told apart from one it made up.
        """
        _same_run(run, vault)
        return GatewayJudge(self, run, vault, data_labels, written_by_agent)

    def complete(
        self,
        run: RunContext,
        vault: TokenVault,
        model_id: str,
        client: ModelClient,
        messages: Sequence[Mapping[str, Any]],
        data_labels: FieldLabels,
    ) -> ModelReply:
        """Send messages to an ordinary model.

        If the model is switched off, does not answer or answers in the wrong shape, the
        next declared fallback is asked. Every attempt is a call of its own: it is checked,
        masked for that model, paid and recorded. ``client`` receives the id of the model
        actually chosen, so it can pick the provider. The reply is returned as the model
        wrote it, tokens included. A message with the role ``assistant`` is what the model
        wrote itself.
        A value in it that the model guessed goes back to it as it was, because a token
        would tell it that the guess was right.

        The run pays for it, like for every call. See ``model_budget``.
        """
        _same_run(run, vault)
        tried: frozenset[str] = frozenset()
        failed: ModelUnavailable | None = None
        # A client that is set up badly fails for its own application and for nobody else.
        client_type = type(client)
        who: _Who | None = (run.tenant, client_type.__module__, client_type.__qualname__)
        while True:
            # Raised outside "except", or the first failure would hang on to the second.
            again: ModelUnavailable | None = None
            try:
                return self._attempt(
                    run, vault, model_id, client, messages, data_labels, tried, who)
            except _Failed as exc:
                again, tried = exc.error, tried | {exc.model_id}
            except ModelRefused as exc:
                # Only "nobody is left to ask" makes the failure the answer.
                if failed is None or exc.reason_code != "no_approved_model":
                    raise
            if again is None:
                assert failed is not None
                raise failed
            failed = again

    def _attempt(
        self,
        run: RunContext,
        vault: TokenVault,
        model_id: str,
        client: ModelClient,
        messages: Sequence[Mapping[str, Any]],
        data_labels: FieldLabels,
        tried: frozenset[str],
        who: _Who | None,
    ) -> ModelReply:
        """One call to one model: the one that was asked for, or the next after ``tried``."""
        own = {n for n, message in enumerate(messages) if message.get("role") == "assistant"}
        while True:
            outbound = self._prepare(
                run,
                vault,
                model_id,
                [dict(m) for m in messages],
                data_labels,
                fallback=True,
                tried=tried,
                who=who,
                written=lambda path: bool(path) and path[0] in own,
                to_agent=True,
            )
            try:
                call = self._pay(run, outbound, {"messages": outbound.data}, tentative=bool(tried))
                break
            except (BudgetExhausted, LimitReached):
                if not tried:
                    raise
                tried = tried | {outbound.card.id}
        usage = Usage()
        error: Exception | None = None
        try:
            raw = client.complete(outbound.card.id, outbound.data, max_tokens=call.reserved)
            reply = strict.record(raw, ModelReply, "model")
            usage = checked_usage(Usage(reply.input_tokens, reply.output_tokens))
            words = strict.optional_text(reply.text, "reply.text")
            reply = ModelReply(words, usage.input_tokens, usage.output_tokens,
                               served_by=reply.served_by)
        except (ReplyFault, _MissingModel) as exc:
            usage, error = exc.usage, exc
        except Exception as exc:
            error = exc
        if error is not None:
            # Provider errors often quote the request. Raised out here, because "from
            # None" inside "except" would still leave the original on ``__context__``.
            detail = self._record_failure(run, call, error, usage)
            if isinstance(error, _MissingModel):  # our own mistake, and a stand-in repeats it
                raise ModelUnavailable("the model call failed (ConfigurationError)", detail=detail)
            raise self._failed(
                who, call, ModelUnavailable(f"the model call failed ({detail})", detail=detail))
        self._check_model(run, call, reply.served_by, usage)
        if who is not None:
            self._failures.pop((*who, call.card.id), None)
        self._end_call(run, call, calls.ANSWERED, {}, {"text": reply.text}, usage=usage)
        return reply

    def _failed(self, who: _Who | None, call: _Call, error: ModelUnavailable) -> _Failed:
        if who is not None:
            count, _ = self._failures.get((*who, call.card.id), (0, 0.0))
            self._failures[(*who, call.card.id)] = count + 1, self._timer()
        return _Failed(call.card.id, error)

    def _resting(self, who: _Who, model_id: str) -> bool:
        """Whether it failed so often just now that a call would only cost its reservation."""
        count, last = self._failures.get((*who, model_id), (0, 0.0))
        return count >= FAILURES_BEFORE_REST and self._timer() - last < REST_SECONDS

    # -- shared steps ---------------------------------------------------------

    def _ask_judge(
        self,
        run: RunContext,
        vault: TokenVault,
        data_labels: FieldLabels,
        state: State,
        questions: dict[str, Question],
        *,
        written_by_agent: bool,
    ) -> JudgmentResult:
        if not questions:
            raise ContractViolation("a judge must be asked at least one question")
        # The questions travel to the model as well, and a question built from a claim
        # can hold a name. They go second, once the vault has seen the state.
        if isinstance(state, GroundingState):
            # Keep both the original label and any label for the wrapped path.
            labels = {path: _as_set(value) for path, value in data_labels.items()}
            for path, value in data_labels.items():
                if "." in path:
                    nested = f"proposal.{path}"
                    labels[nested] = labels.get(nested, frozenset()) | _as_set(value)
            data_labels = labels
        wording = {key: _wording(question) for key, question in questions.items()}
        outbound = self._prepare(
            run,
            vault,
            self._judge_model_id,
            state,
            data_labels,
            unlabelled=wording,
            written=lambda _: written_by_agent,
            # A judge answers with numbers and with options it was given. It has no way
            # to repeat what it read, and the run's mark is raised all the same.
            to_agent=False,
        )
        safe = _reword(questions, outbound.unlabelled)
        if safe is None:
            # Renaming a key would break the match between question and answer.
            raise self._refuse(run, outbound.card, "protected_value_in_question_key")
        outbound.facts["question_count"] = len(safe)
        call = self._pay(
            run, outbound, {"state": outbound.data, "questions": outbound.unlabelled}
        )
        usage = Usage()
        error: str | Exception | None = None
        try:
            try:
                result = self._judge.ask(outbound.data, safe)
            except NotSent as exc:
                error = exc
            else:
                usage = checked_usage(result.usage)
                result = validate_answers(safe, result)
                answer = {"served_by": result.model, "answers": _plain(result.answers)}
                canonical_json(answer).encode("utf-8")
        except ReplyFault as exc:
            error, usage = "malformed_reply", exc.usage
        except Exception as exc:
            error = type(exc).__name__
        if error is not None:
            detail = self._record_failure(run, call, error, usage)
            raise JudgmentUnavailable(f"the judge failed ({detail})")
        self._check_model(run, call, result.model, usage)
        self._end_call(run, call, calls.ANSWERED, {}, answer, usage=usage)
        # What the provider calls itself is text as well. The caller gets our name for it.
        return replace(result, model=self._judge_model_id)

    def _check_model(self, run: RunContext, call: _Call, name: str, usage: Usage) -> None:
        try:
            served: str | None = strict.text(name, "served_by")
        except ConfigurationError:
            served = None
        if served in call.card.serves:
            return
        detail = f"model {call.card.id!r}: another model answered: check the card's serves"
        self._end_call(
            run, call, calls.REFUSED, {"public_code": PublicCode.NOT_PERMITTED.value},
            {"reason_code": "model_changed", "detail": detail,
             "served_by": served}, usage=usage,
        )
        raise ModelRefused(detail, reason_code="model_changed")

    def _prepare(
        self,
        run: RunContext,
        vault: TokenVault,
        model_id: str,
        data: Any,
        data_labels: FieldLabels,
        *,
        unlabelled: Any = None,
        fallback: bool = False,
        tried: frozenset[str] = frozenset(),
        who: _Who | None = None,
        written: Callable[[Path], bool],
        to_agent: bool,
    ) -> _Outbound:
        """Steps 1 to 4: check, mask, and raise the mark. Raises without sending."""
        if not tried:
            self._budgets.check_calls(
                run.run_id, tenant=run.tenant, refused=self._no_budget(run, model_id)
            )
        if self._release is not None and (run.caller is None or run.release != self._release):
            raise PolicyDenied("model: wrong caller: use this signed run", reason_code="stale_code")
        if run.caller is not None:
            DelegationVerifier(self._signer).authenticate(run.caller, audience=self._audience)
            body = run.caller.body
            if (run.run_id, run.tenant, run.actor, run.principal_id, run.purpose) != (
                body.run_id, body.tenant, body.workload.service, body.principal.id, body.purpose
            ) or not same_subject(body.subject, run.subject):
                raise ContractViolation("model: caller mismatch: use the signed run context")
        seen, level = outbound_marks(
            self._store, run.run_id, run.tenant, run.principal_id or run.actor,
            run.subject and subject_ref(self._signer, tenant=run.tenant, subject=run.subject),
            self._clock(),
        )
        day = utc(self._clock()).date()
        try:
            card = self._choose(
                run, model_id, fallback=fallback, tried=tried, who=who, seen=seen, read=level,
                day=day)
        except ModelRefused as exc:
            if tried:  # nobody is left to ask, and the failure itself is on record
                raise
            self._record_refusal(run, model_id, exc.reason_code, exc.detail)
            raise
        role = ModelKind.SYSTEM_TWO if fallback else ModelKind.SYSTEM_ONE
        if not card.serves or card.kind is not role:
            raise self._refuse(
                run, card, "model_role",
                f"model {card.id!r}: unusable card: set serves and use kind=ModelKind.{role.name}",
            )
        clear = self._catalog.cleared_labels(card, self._labels)
        if seen - clear:
            raise self._refuse(run, card, "run_label_not_cleared", sorted(seen - clear))

        view: View = vault.view(
            data, data_labels, clear=clear, written=written, to_agent=to_agent
        )
        # Kept apart from ``data``: a label on an argument called "criteria" must not
        # match the criteria of a question.
        rest: View = vault.view(
            unlabelled, {}, clear=clear, written=written, to_agent=False, unkept=view.unkept,
            fields={(key, name) for key in unlabelled or {} for name in unlabelled[key]},
        )
        shown = view.clear | rest.clear
        data_class = max(self._labels.data_class(shown), _BASELINE, key=lambda item: item.rank)
        if not card.permits(data_class=data_class, risk_tier=run.risk_tier, labels=shown, day=day):
            raise self._refuse(run, card, "data_class_not_allowed", data_class.value)
        return _Outbound(
            card=card,
            reservation=ModelReservation(
                admission=(run.caller, run.release) if run.caller is not None else None,
                day=day, labels=shown, cleared=clear,
                personal=bool(view.tokenised or view.withheld or rest.tokenised or rest.withheld),
                classes=frozenset(c for c in DataClass if card.allows_class(c, frozenset())),
            ),
            data=_plain(view.data),
            unlabelled=_plain(rest.data),
            facts={
                "validation_state": card.status_on(day).value,
                "tokenised_count": view.tokenised + rest.tokenised,
                "withheld_count": view.withheld + rest.withheld,
                "clear_label_count": len(shown),
                **({"instead_of": model_id} if card.id != model_id else {}),
            },
        )

    def _choose(
        self, run: RunContext, model_id: str, *, fallback: bool, tried: frozenset[str],
        who: _Who | None, seen: frozenset[str], read: DataClass, day: date,
    ) -> ModelCard:
        """``read`` is the class of the documents the run has read. Whatever it sends now
        may restate them, so the model has to be allowed that class."""
        floor = max(read, _BASELINE, key=lambda item: item.rank)
        state = self._store.load_run(run.run_id)
        if runs.next_work(state) == "closed":
            raise ModelRefused("this run has ended", reason_code="run_ended")
        off = self._store.switched_off(["all", f"tenant:{run.tenant}"])
        if off is not None:
            raise ModelRefused(f"{off} is switched off", reason_code="kill_switch")

        def available(candidate: str) -> bool:
            return (
                self._approved(self._catalog.get(candidate))
                and self._store.switched_off([f"model:{candidate}"]) is None
            )

        card = self._catalog.get(model_id)
        if fallback:
            def ready(candidate: str) -> bool:
                """A stand-in has to be cleared for what the run has read."""
                return candidate not in tried and available(candidate) and (
                    candidate == model_id
                    or seen <= self._catalog.cleared_labels(
                        self._catalog.get(candidate), self._labels)
                )

            def choose(ready: Callable[[str], bool]) -> ModelCard:
                return self._catalog.resolve(
                    model_id, data_class=floor, risk_tier=run.risk_tier, available=ready, day=day
                )

            down = {
                name for name in (model_id, *card.fallbacks)
                if who is not None and self._resting(who, name)
            }
            use = self._budgets.held(run.run_id, tenant=run.tenant)

            def fits(name: str) -> bool:
                if not ready(name):
                    return False
                try:
                    self._budgets.check_fit(use, self._catalog.get(name).max_call_tokens)
                except (BudgetExhausted, LimitReached):
                    return False
                return True

            with suppress(ModelRefused):
                return choose(lambda name: name not in down and fits(name))
            if tried:
                raise ModelRefused("no stand-in fits", reason_code="no_approved_model")
            if down:
                with suppress(ModelRefused):
                    return choose(fits)
            return choose(ready)  # the actual refusal belongs to the reservation
        # The judge is one client for one model, so there is nothing to fall back to.
        if not self._approved(card):
            raise ModelRefused(
                f"model {card.id!r} does not meet the profile", reason_code="no_approved_model"
            )
        if not available(card.id):
            raise ModelRefused(f"model {card.id!r} is switched off", reason_code="kill_switch")
        if not card.informs(run.risk_tier, day=day):
            raise ModelRefused(
                f"model {card.id!r} is {card.status_on(day).value} and may not inform "
                f"{run.risk_tier.label}",
                reason_code="model_not_fit_for_tier",
            )
        if floor is not _BASELINE and not card.allows_class(floor, frozenset()):
            raise ModelRefused(
                f"model: class refused: choose a model cleared for {floor.value}",
                reason_code="data_class_not_allowed",
            )
        return card

    # -- evidence -------------------------------------------------------------

    def _refuse(
        self, run: RunContext, card: ModelCard, reason_code: str, detail: Any = ""
    ) -> ModelRefused:
        self._record_refusal(run, card.id, reason_code, detail)
        return ModelRefused(f"model {card.id!r}: {detail}", reason_code=reason_code)

    def _record_refusal(
        self, run: RunContext, model_id: str, reason_code: str, detail: Any
    ) -> None:
        self._budgets.settle(
            run.run_id,
            event=self._refusal(run, model_id, PublicCode.NOT_PERMITTED, reason_code, detail),
        )

    def _no_budget(self, run: RunContext, model_id: str) -> EventDraft:
        return self._refusal(
            run, model_id, PublicCode.LIMIT_REACHED, BudgetExhausted.reason_code, "model budget"
        )

    def _refusal(
        self, run: RunContext, model_id: str, code: PublicCode, reason_code: str, detail: Any
    ) -> EventDraft:
        return self._draft(
            run,
            calls.REFUSED,
            {"model_id": model_id, "public_code": code.value},
            {"reason_code": reason_code, "detail": detail},
        )

    def _pay(
        self, run: RunContext, outbound: _Outbound, sent: Mapping[str, Any], *,
        tentative: bool = False,
    ) -> _Call:
        """Step 5: reserve and record, in one transaction. After this the payload may leave."""
        card, call_id = outbound.card, new_id("call")
        reserved = self._budgets.reserve(
            run.run_id,
            tenant=run.tenant,
            most=card.max_call_tokens,
            model=outbound.reservation, tentative=tentative,
            called=lambda tokens: self._draft(
                run,
                calls.CALLED,
                {
                    "model_id": card.id,
                    "model_version": card.version,
                    "provider": card.provider,
                    "call_id": call_id,
                    "reserved_tokens": tokens,
                    **outbound.facts,
                },
                {"sent": sent},
            ),
            refused=self._no_budget(run, card.id),
        )
        return _Call(call_id, card, reserved, self._timer())

    def _record_failure(
        self, run: RunContext, call: _Call, fault: str | Exception, usage: Usage,
    ) -> str:
        """Only the client's explicit promise releases the token reservation."""
        unsent = isinstance(fault, NotSent)
        detail = fault if isinstance(fault, str) else type(fault).__name__
        if unsent:
            detail = "NotSent: check the model endpoint and retry"
        elif isinstance(fault, _MissingModel):
            detail = _MissingModel.detail
        self._end_call(
            run,
            call,
            calls.REFUSED,
            {"public_code": PublicCode.UNAVAILABLE.value},
            {"reason_code": NotSent.reason_code if unsent else "no_usable_answer",
             "detail": detail},
            usage=usage,
        )
        return detail

    def _end_call(
        self,
        run: RunContext,
        call: _Call,
        event_type: str,
        payload: Mapping[str, Any],
        protected: Mapping[str, Any],
        *,
        usage: Usage,
    ) -> None:
        counts = {"input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens}
        took = max(0, round((self._timer() - call.began) * 1000))
        event = self._draft(run, event_type, {
            "model_id": call.card.id, "call_id": call.id, "latency_ms": took, **payload,
        }, protected)
        self._budgets.settle(run.run_id, event=calls.measured(event, counts))

    def _draft(
        self,
        run: RunContext,
        event_type: str,
        payload: Mapping[str, Any],
        protected: Mapping[str, Any],
    ) -> EventDraft:
        return EventDraft(
            domain=EventDomain.MODEL,
            event_type=event_type,
            run_id=run.run_id,
            tenant=run.tenant,
            actor=run.actor,
            payload={"purpose": run.purpose, **payload},
            protected=protected,
            subject_ref=(
                subject_ref(self._signer, tenant=run.tenant, subject=run.subject)
                if run.subject
                else None
            ),
        )


class GatewayJudge:
    """A ``SystemOne`` for one run. Every question goes through the gateway."""

    def __init__(
        self,
        gateway: ModelGateway,
        run: RunContext,
        vault: TokenVault,
        data_labels: FieldLabels,
        written_by_agent: bool = False,
    ) -> None:
        self._written_by_agent = written_by_agent
        self._gateway = gateway
        self._run = run
        self._vault = vault
        self._data_labels = data_labels

    @property
    def model_id(self) -> str:
        """The catalog id of the judge."""
        return self._gateway.judge_model_id

    def ask(self, state: State, questions: dict[str, Question]) -> JudgmentResult:
        """Check, mask, record, ask, and check the answer."""
        return self._gateway._ask_judge(
            self._run,
            self._vault,
            self._data_labels,
            state,
            questions,
            written_by_agent=self._written_by_agent,
        )


def _same_run(run: RunContext, vault: TokenVault) -> None:
    if vault.run_id != run.run_id:
        raise ContractViolation("the token vault belongs to a different run")


def _plain(value: Any) -> Any:
    """Plain JSON values, so what is recorded is exactly what was sent."""
    return json.loads(canonical_json(value))


def _wording(question: Question) -> dict[str, Any]:
    """The parts of a question that are text."""
    return {"instructions": question.instructions, "criteria": question.criteria}


def _reword(
    questions: Mapping[str, Question], masked: Mapping[str, Any]
) -> dict[str, Question] | None:
    """The same questions with masked wording, or ``None`` if a key had to change."""
    if set(masked) != set(questions):
        return None
    reworded: dict[str, Question] = {}
    for key, question in questions.items():
        text, criteria = masked[key]["instructions"], masked[key]["criteria"]
        if isinstance(question, Score):
            reworded[key] = Score(text, list(criteria))
            continue
        if question.criteria is None:
            reworded[key] = Noul(text)
            continue
        if set(criteria) != set(question.criteria):
            return None
        # Keep the author's order: some judges break a tie by it.
        ordered = {option: criteria[option] for option in question.criteria}
        reworded[key] = (
            Choice(text, ordered) if isinstance(question, Choice) else Noul(text, ordered)
        )
    return reworded

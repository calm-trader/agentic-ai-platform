"""Every model call goes through here, including the platform's own judge.

A model endpoint is a destination. Asking a judge "is this wire suspicious?" sends
the wire to whoever runs the judge. In 0.1 the raw arguments went out before policy
ran and the model catalog was never read. Now each call does the same things in the
same order:

1. The run has not read, in clear, anything this model may not see. If it has, the
   text about to be sent may restate it in words no pattern finds, so nothing goes.
2. The card allows this model for this data and this risk tier, and no operator has
   switched the model off.
3. Values the model is not cleared for become tokens, in the data and the questions.
4. The run's high-water mark records what the model is about to see in clear.
5. ``model.called`` is written. Only then does the payload leave, so a crash cannot
   hide that something was sent.
6. The answer is checked against the question.

A refusal raises ``ModelRefused`` and sends nothing. A failure to answer raises
``JudgmentUnavailable`` or ``ModelUnavailable``. Neither returns a default.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Protocol, runtime_checkable

from ..canonical import canonical_json
from ..contracts.evidence import EventDomain
from ..contracts.identity import DataClass
from ..contracts.judgment import (
    Choice,
    JudgmentResult,
    Noul,
    Question,
    Score,
    State,
    SystemOne,
)
from ..contracts.labels import LabelScheme
from ..contracts.policy import PublicCode
from ..contracts.risk import RiskTier
from ..contracts.store import EventDraft, Store
from ..errors import CausewayError, ContractViolation, JudgmentUnavailable
from ..judgment.validation import validate_answers
from ..protect.vault import FieldLabels, TokenVault, View
from ..registry.models import ModelCard, ModelCatalog, ModelRefused

MODEL_CALLED: Final = "model.called"
MODEL_ANSWERED: Final = "model.answered"
MODEL_REFUSED: Final = "model.refused"


class ModelUnavailable(CausewayError):
    """An ordinary model did not answer, or answered in the wrong shape."""

    reason_code = "model_unavailable"


@dataclass(frozen=True, slots=True)
class RunContext:
    """Whose call this is, taken from the run's signed envelope."""

    run_id: str
    tenant: str
    actor: str
    purpose: str
    risk_tier: RiskTier
    """The tier of the decision the answer will inform."""


@dataclass(frozen=True, slots=True)
class ModelReply:
    """What an ordinary model said. Untrusted text, whoever runs the model."""

    text: str
    input_tokens: int = 0
    output_tokens: int = 0


@runtime_checkable
class ModelClient(Protocol):
    """The adapter a deployment writes for its model provider."""

    def complete(self, model_id: str, messages: Sequence[Mapping[str, Any]]) -> ModelReply:
        """Send ``messages`` to ``model_id``. It may be a fallback, so honour it."""
        ...


@dataclass(frozen=True, slots=True)
class _Outbound:
    """A payload that passed every check, ready to send."""

    card: ModelCard
    data: Any
    unlabelled: Any = None
    facts: dict[str, Any] = field(default_factory=dict)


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
        judge: SystemOne,
        judge_model_id: str,
    ) -> None:
        self._catalog = catalog
        self._store = store
        self._labels = labels
        self._judge = judge
        self._judge_model_id = judge_model_id

    @property
    def judge_model_id(self) -> str:
        """The catalog id of the judge."""
        return self._judge_model_id

    def judge_for(
        self, run: RunContext, vault: TokenVault, data_labels: FieldLabels
    ) -> GatewayJudge:
        """The judgment model, as one run may use it.

        ``data_labels`` maps a field name, at any depth of the state, to the labels its
        value carries. ``TokenVault.resolve_tree`` returns this for an action's
        arguments.
        """
        _same_run(run, vault)
        return GatewayJudge(self, run, vault, data_labels)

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

        ``client`` receives the id of the model actually chosen, which may be a
        declared fallback. The reply is returned as the model wrote it, tokens
        included.
        """
        _same_run(run, vault)
        outbound = self._prepare(
            run, vault, model_id, [dict(m) for m in messages], data_labels, fallback=True
        )
        self._record_call(run, outbound, {"messages": outbound.data})
        try:
            reply: Any = client.complete(outbound.card.id, outbound.data)
        except Exception as exc:
            self._record_failure(run, outbound, type(exc).__name__)
            # Provider errors often quote the request, so the original is not chained.
            raise ModelUnavailable(f"the model call failed ({type(exc).__name__})") from None
        if not isinstance(reply, ModelReply) or not isinstance(reply.text, str):
            self._record_failure(run, outbound, "malformed_reply")
            raise ModelUnavailable("the model client returned something other than a ModelReply")
        answer: ModelReply = reply
        self._record_answer(
            run, outbound, answer.input_tokens, answer.output_tokens, {"text": answer.text}
        )
        return answer

    # -- shared steps ---------------------------------------------------------

    def _ask_judge(
        self,
        run: RunContext,
        vault: TokenVault,
        data_labels: FieldLabels,
        state: State,
        questions: dict[str, Question],
    ) -> JudgmentResult:
        if not questions:
            raise ContractViolation("a judge must be asked at least one question")
        # The questions travel to the model as well, and a question built from a claim
        # can hold a name. They go second, once the vault has seen the state.
        wording = {key: _wording(question) for key, question in questions.items()}
        outbound = self._prepare(
            run, vault, self._judge_model_id, state, data_labels, unlabelled=wording
        )
        safe = _reword(questions, outbound.unlabelled)
        if safe is None:
            # Renaming a key would break the match between question and answer.
            raise self._refuse(run, outbound.card, "protected_value_in_question_key")
        outbound.facts["question_count"] = len(safe)
        self._record_call(
            run, outbound, {"state": outbound.data, "questions": outbound.unlabelled}
        )
        try:
            result = self._judge.ask(outbound.data, safe)
            validate_answers(safe, result)
        except JudgmentUnavailable:
            self._record_failure(run, outbound, "judgment_unavailable")
            raise
        except Exception as exc:
            self._record_failure(run, outbound, type(exc).__name__)
            raise JudgmentUnavailable(f"the judge failed ({type(exc).__name__})") from None
        self._record_answer(
            run,
            outbound,
            result.usage.input_tokens,
            result.usage.output_tokens,
            {"served_by": result.model, "answers": _plain(result.answers)},
        )
        return result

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
    ) -> _Outbound:
        """Steps 1 to 4: check, mask, and raise the mark. Raises without sending."""
        try:
            card = self._choose(run, model_id, fallback=fallback)
        except ModelRefused as exc:
            self._record_refusal(run, model_id, exc.reason_code, exc.detail)
            raise
        clear = self._catalog.cleared_labels(card, self._labels)
        seen = self._store.add_run_labels(run.run_id, frozenset())
        if seen - clear:
            raise self._refuse(run, card, "run_label_not_cleared", sorted(seen - clear))

        view: View = vault.view(data, data_labels, clear=clear)
        # Kept apart from ``data``: a label on an argument called "criteria" must not
        # match the criteria of a question.
        rest: View = vault.view(unlabelled, {}, clear=clear)
        shown = view.clear | rest.clear
        data_class = max(
            self._labels.data_class(shown), _BASELINE, key=lambda item: item.rank
        )
        if not card.permits(
            data_class=data_class, risk_tier=run.risk_tier, labels=shown
        ):
            raise self._refuse(run, card, "data_class_not_allowed", data_class.value)
        if shown:
            self._store.add_run_labels(run.run_id, shown)
        return _Outbound(
            card=card,
            data=_plain(view.data),
            unlabelled=_plain(rest.data),
            facts={
                "tokenised_count": view.tokenised + rest.tokenised,
                "withheld_count": view.withheld + rest.withheld,
                "clear_label_count": len(shown),
            },
        )

    def _choose(self, run: RunContext, model_id: str, *, fallback: bool) -> ModelCard:
        off = self._store.switched_off(["all", f"tenant:{run.tenant}"])
        if off is not None:
            raise ModelRefused(f"{off} is switched off", reason_code="kill_switch")

        def available(candidate: str) -> bool:
            return self._store.switched_off([f"model:{candidate}"]) is None

        card = self._catalog.get(model_id)
        if fallback:
            return self._catalog.resolve(
                model_id, data_class=_BASELINE, risk_tier=run.risk_tier, available=available
            )
        # The judge is one client for one model, so there is nothing to fall back to.
        if not available(card.id):
            raise ModelRefused(f"model {card.id!r} is switched off", reason_code="kill_switch")
        if not card.informs(run.risk_tier):
            raise ModelRefused(
                f"model {card.id!r} is {card.status.value} and may not inform "
                f"{run.risk_tier.label}",
                reason_code="model_not_fit_for_tier",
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
        self._append(
            run,
            MODEL_REFUSED,
            {"model_id": model_id, "public_code": PublicCode.NOT_PERMITTED.value},
            {"reason_code": reason_code, "detail": detail},
        )

    def _record_failure(self, run: RunContext, outbound: _Outbound, fault: str) -> None:
        self._append(
            run,
            MODEL_REFUSED,
            {"model_id": outbound.card.id, "public_code": PublicCode.UNAVAILABLE.value},
            {"reason_code": "no_usable_answer", "detail": fault},
        )

    def _record_call(
        self, run: RunContext, outbound: _Outbound, sent: Mapping[str, Any]
    ) -> None:
        card = outbound.card
        self._append(
            run,
            MODEL_CALLED,
            {
                "model_id": card.id,
                "model_version": card.version,
                "provider": card.provider,
                "validation_state": card.status.value,
                **outbound.facts,
            },
            {"sent": sent},
        )

    def _record_answer(
        self,
        run: RunContext,
        outbound: _Outbound,
        input_tokens: int,
        output_tokens: int,
        answer: Mapping[str, Any],
    ) -> None:
        self._append(
            run,
            MODEL_ANSWERED,
            {
                "model_id": outbound.card.id,
                "input_tokens": int(input_tokens),
                "output_tokens": int(output_tokens),
            },
            answer,
        )

    def _append(
        self,
        run: RunContext,
        event_type: str,
        payload: Mapping[str, Any],
        protected: Mapping[str, Any],
    ) -> None:
        self._store.append(
            EventDraft(
                domain=EventDomain.MODEL,
                event_type=event_type,
                run_id=run.run_id,
                tenant=run.tenant,
                actor=run.actor,
                payload={"purpose": run.purpose, **payload},
                protected=protected,
            )
        )


class GatewayJudge:
    """A ``SystemOne`` for one run. Every question goes through the gateway."""

    def __init__(
        self, gateway: ModelGateway, run: RunContext, vault: TokenVault, data_labels: FieldLabels
    ) -> None:
        self._gateway = gateway
        self._run = run
        self._vault = vault
        self._data_labels = data_labels
        self.calls = 0
        """Calls attempted through this judge, for the run's budget."""

    @property
    def model_id(self) -> str:
        """The catalog id of the judge."""
        return self._gateway.judge_model_id

    def ask(self, state: State, questions: dict[str, Question]) -> JudgmentResult:
        """Check, mask, record, ask, and check the answer."""
        self.calls += 1
        return self._gateway._ask_judge(
            self._run, self._vault, self._data_labels, state, questions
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

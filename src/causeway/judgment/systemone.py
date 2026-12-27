"""Adapter for a hosted System One model.

The platform depends only on the ``SystemOne`` protocol, so this adapter is the
single place that knows about a provider. It is deliberately thin: it renders
the platform's question objects onto the wire format, calls the SDK, and maps
answers back. Anything cleverer than that belongs on the platform side of the
boundary, where it can be tested without a network.

Two behaviours here are platform requirements rather than adapter details:

* A judgment plane that cannot answer raises ``JudgmentUnavailable``. It never
  returns a default, a zero or a "probably fine", because every caller in this
  platform treats an unavailable judgment as a reason to fail closed. A reply with
  a missing field, an extra answer or a number out of range counts as no answer.
* Every call is recorded with its model id, so evidence can answer which model
  version informed a decision months later.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..contracts.judgment import (
    Answer,
    ChoiceAnswer,
    JudgmentResult,
    NoulAnswer,
    Question,
    ScoreAnswer,
    State,
    Usage,
)
from ..errors import ConfigurationError, JudgmentUnavailable, NotSent
from .validation import in_our_words, validate_answers

DEFAULT_MODEL = "jev"


def _get(source: Any, key: str, default: Any = None) -> Any:
    """Read ``key`` from an object or a mapping, whichever the SDK returned."""
    if isinstance(source, Mapping):
        return source.get(key, default)
    return getattr(source, key, default)


def _number(key: str, raw: Any, name: str) -> float:
    """A required number. A missing confidence is a fault, not a confidence of zero."""
    value = _get(raw, name)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise JudgmentUnavailable(f"question {key!r}: a number is missing or malformed")
    return float(value)


def _distribution(key: str, raw: Any) -> dict[str, float]:
    value = _get(raw, "probabilities")
    if not isinstance(value, Mapping):
        raise JudgmentUnavailable(f"question {key!r}: the probabilities are missing")
    return {str(option): _number(key, value, option) for option in value}


def _count(raw: Any, name: str) -> int | None:
    """What the provider counted, or ``None`` if it did not say. Never zero for that."""
    value = _get(raw, name)
    whole = isinstance(value, int) and not isinstance(value, bool)
    return value if whole and value >= 0 else None


def _parse_answer(key: str, raw: Any) -> Answer:
    """Map one wire answer onto the platform's typed answer."""
    kind = _get(raw, "type")
    match kind:
        case "noul":
            return NoulAnswer(noul=_number(key, raw, "noul"))
        case "choice":
            return ChoiceAnswer(
                choice=str(_get(raw, "choice")),
                probabilities=_distribution(key, raw),
                confidence=_number(key, raw, "confidence"),
            )
        case "score":
            return ScoreAnswer(
                score=_number(key, raw, "score"),
                probabilities=_distribution(key, raw),
                legend={},  # filled in from the question, not from what the judge says
                confidence=_number(key, raw, "confidence"),
            )
    raise JudgmentUnavailable(f"question {key!r} returned an unrecognised answer type")


class HostedSystemOne:
    """Calls a hosted System One endpoint through the TypeSafe Python SDK.

    Install with the ``systemone`` extra and construct this explicitly. Nothing in
    the platform chooses it because a key happens to be set.
    """

    def __init__(self, *, model: str = DEFAULT_MODEL, client: Any = None) -> None:
        self._model = model
        if client is not None:
            self._client = client
            return
        try:
            from typesafe_sdk import TypeSafeClient  # type: ignore[import-not-found]
        except ImportError as exc:  # pragma: no cover - exercised only without the extra
            raise ConfigurationError(
                "the hosted judgment plane needs the 'systemone' extra. In your copy of the "
                "Causeway repository: pip install -e '.[systemone]'"
            ) from exc
        self._client = TypeSafeClient(model=model)

    @property
    def model_id(self) -> str:
        """The identifier recorded in evidence for every judgment."""
        return self._model

    def ask(self, state: State, questions: dict[str, Question]) -> JudgmentResult:
        """Evaluate every question against ``state`` in a single call.

        Questions are sent as raw wire dictionaries rather than SDK objects, so
        that a field the platform adds ahead of an SDK release still reaches
        the endpoint instead of being dropped on the floor.
        """
        wire = {key: question.to_wire() for key, question in questions.items()}
        fault = ""
        failure = JudgmentUnavailable
        try:
            response = self._client.system_one(state=state, questions=wire)
        except Exception as exc:
            fault = type(exc).__name__
            # A refusal on a retry tells us nothing about the first attempt.
            if isinstance(exc, NotSent):
                failure = NotSent
        if fault:
            # A provider's error text often quotes the request. Raised outside "except",
            # so that it does not reach a log through ``__context__`` either.
            raise failure(f"hosted judge: call failed ({fault}): check the endpoint and retry")

        raw_answers = _get(response, "answers")
        if not raw_answers:
            raise JudgmentUnavailable("system one returned no answers")
        if isinstance(raw_answers, Mapping) and set(raw_answers) - set(questions):
            raise JudgmentUnavailable("system one answered questions nobody asked")

        answers: dict[str, Answer] = {}
        for key in questions:
            raw = _get(raw_answers, key)
            if raw is None:
                raise JudgmentUnavailable(f"system one did not answer question {key!r}")
            answers[key] = _parse_answer(key, raw)

        usage_raw = _get(response, "usage") or {}
        result = JudgmentResult(
            model=str(_get(response, "model", self._model)),
            answers=answers,
            usage=Usage(
                input_tokens=_count(usage_raw, "input_tokens"),
                output_tokens=_count(usage_raw, "output_tokens"),
            ),
        )
        validate_answers(questions, result)
        return in_our_words(questions, result)

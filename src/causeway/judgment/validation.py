"""Checking that a judge answered the question it was asked.

A typed answer is only safe if somebody checks the type. A probability of NaN is
neither above nor below any threshold, so every comparison with it is false and the
guardrail that uses it says nothing. An option that was never offered, or an answer
to a question nobody asked, means the reply cannot be trusted at all. So any fault
rejects the whole reply as ``JudgmentUnavailable`` and the caller fails closed.
"""

from __future__ import annotations

import inspect
import math
from collections.abc import Mapping
from decimal import Decimal
from typing import Any, NoReturn

from .. import strict
from ..contracts.judgment import (
    Answer,
    Choice,
    ChoiceAnswer,
    JudgmentResult,
    Noul,
    NoulAnswer,
    Question,
    Score,
    ScoreAnswer,
    State,
    SystemOne,
    Usage,
)
from ..errors import ConfigurationError, JudgmentUnavailable

_SUM_TOLERANCE = 0.05
"""Providers round each probability, so a distribution rarely sums to exactly 1."""


class ReplyFault(JudgmentUnavailable):
    """Carry credible counts from a bad hosted reply back to the gateway."""

    def __init__(self, usage: Usage) -> None:
        super().__init__("judge reply: invalid or incomplete: check the provider response")
        self.usage = usage


def _count(value: object, least: int) -> int | None:
    try:
        count = strict.integer(least)(value, "usage")
        return count if count <= 1_000_000_000 else None
    except ConfigurationError:
        return None


def known_usage(usage: Usage) -> Usage:
    """Keep each credible count even when the reply must be refused."""
    return Usage(_count(usage.input_tokens, 1), _count(usage.output_tokens, 0))


def checked_usage(usage: Usage) -> Usage:
    if type(usage) is not Usage:
        parsed = _read_usage(usage)
        if isinstance(usage, Usage):
            return parsed
        raise ReplyFault(parsed)
    known = known_usage(usage)
    read, wrote = known.input_tokens, known.output_tokens
    if ((read is None and usage.input_tokens is not None)
            or (wrote is None and usage.output_tokens is not None)):
        raise ReplyFault(known)
    return known


def _get(source: Any, key: str, default: Any = None) -> Any:
    """Read ``key`` from an object or a mapping, whichever the SDK returned."""
    if isinstance(source, Mapping):
        return source.get(key, default)
    return getattr(source, key, default)


def _parse_answer(key: str, raw: Any) -> Answer:
    """Map one wire answer onto the platform's typed answer."""
    kind = strict.text(_get(raw, "type"), "judge.type")
    match kind:
        case "noul":
            return NoulAnswer(noul=_get(raw, "noul"))
        case "choice":
            return ChoiceAnswer(
                choice=_get(raw, "choice"),
                probabilities=_get(raw, "probabilities"),
                confidence=_get(raw, "confidence"),
            )
        case "score":
            return ScoreAnswer(
                score=_get(raw, "score"),
                probabilities=_get(raw, "probabilities"),
                legend={},  # filled in from the question, not from what the judge says
                confidence=_get(raw, "confidence"),
            )
    raise JudgmentUnavailable(f"question {key!r} returned an unrecognised answer type")


def _read_usage(raw: Any) -> Usage:
    """Read counts independently so a bad field cannot hide the other count."""
    if raw is None:
        return Usage()
    if not (isinstance(raw, Mapping) or hasattr(raw, "__dict__")
            or hasattr(type(raw), "__slots__")):
        raise ReplyFault(Usage())

    def count(name: str) -> Any:
        try:
            return _get(raw, name)
        except Exception:
            return object()  # unreadable, so checked_usage will refuse it

    return checked_usage(Usage(count("input_tokens"), count("output_tokens")))


def _answers(raw: Any) -> Mapping[str, Any]:
    """A reply must expose exactly the requested answers as data fields."""
    if isinstance(raw, Mapping):
        return raw
    names = set(getattr(raw, "__dict__", {}))
    for cls in type(raw).__mro__:
        for name, value in vars(cls).items():
            if name in ("__dict__", "__weakref__"):
                continue
            stored = inspect.ismemberdescriptor(value) and hasattr(raw, name)
            if stored or (not name.startswith("_") and not inspect.isroutine(value)):
                names.add(name)
    return {name: getattr(raw, name) for name in names}


def read_reply(raw: object, questions: Mapping[str, Question]) -> JudgmentResult:
    """Read a hosted SDK object or mapping without substituting requested values."""
    usage = Usage()
    try:
        usage = _read_usage(_get(raw, "usage"))
        answers = _answers(_get(raw, "answers"))
        if not answers or set(answers) != set(questions):
            raise ReplyFault(usage)
        result = JudgmentResult(
            model=_get(raw, "model"),
            answers={key: _parse_answer(key, answers[key]) for key in questions},
            usage=usage,
        )
        return validate_answers(questions, result)
    except ReplyFault:
        raise
    except Exception:
        # Do not retain the provider's error text, even through __context__.
        pass
    raise ReplyFault(usage)


def ask(judge: SystemOne, state: State, questions: dict[str, Question]) -> JudgmentResult:
    """Outside the model gateway, callers use the same reader."""
    return validate_answers(questions, judge.ask(state, questions))


def validate_answers(questions: Mapping[str, Question], result: JudgmentResult) -> JudgmentResult:
    """Copy a typed or hosted answer, retaining only the legends we supplied."""
    try:
        strict.record(result, JudgmentResult, "judge")
        model = strict.text(result.model, "judge.model")
        usage = checked_usage(result.usage)
        supplied: dict[str, Any] = strict.mapping(result.answers, "judge.answers")
        if supplied.keys() != questions.keys():
            raise JudgmentUnavailable("judge reply: wrong questions: answer exactly those asked")
        answers: dict[str, Answer] = {}
        for key, question in questions.items():
            answer = supplied[key]
            match question, answer:
                case Noul(), NoulAnswer():
                    answers[key] = NoulAnswer(strict.share(answer.noul, "noul"))
                case Choice(), ChoiceAnswer():
                    choice = strict.choice(answer.choice, "choice", question.criteria)
                    probs = _distribution(key, answer.probabilities, set(question.criteria))
                    if abs(sum(probs.values()) - 1.0) > _SUM_TOLERANCE:
                        _reject(key, "gave probabilities that do not add up to one")
                    if probs[choice] <= 0:
                        _reject(key, "chose an option with zero probability")
                    answers[key] = ChoiceAnswer(choice, probs, strict.share(answer.confidence, key))
                case Score(), ScoreAnswer():
                    legend = {str(i): word for i, word in enumerate(question.criteria)}
                    levels = len(legend)
                    answer = ScoreAnswer(
                        score=strict.finite(answer.score, key, low=0, high=levels-1,
                                            open_low=False),
                        probabilities=_distribution(key, answer.probabilities, set(legend)),
                        confidence=strict.share(answer.confidence, key), legend=legend,
                    )
                    if not _consistent(answer, levels):
                        _reject(key, "gave a score inconsistent with its distribution")
                    answers[key] = answer
                case _:
                    _reject(key, "answered with the wrong type")
        return JudgmentResult(model, answers, usage)
    except ConfigurationError as exc:
        raise JudgmentUnavailable(str(exc)) from None


def _consistent(answer: ScoreAnswer, levels: int) -> bool:
    """Can one distribution round to this row, including its score?

    Floats lose trailing zeroes. Use the finest place in the distribution
    and the score's own precision. Fill spare mass from each end in turn.
    """
    values = [answer.probabilities[str(i)] for i in range(levels)]

    def rounding(x: float) -> float:
        return 0.5 * math.pow(10, min(-1, int(Decimal(str(x)).as_tuple().exponent)))

    half = min(map(rounding, values))
    low = [max(0.0, p - half) for p in values]
    room = [min(1.0, p + half) - base for p, base in zip(values, low, strict=True)]
    spare = 1.0 - math.fsum(low)
    if spare < -1e-14 or spare > math.fsum(room) + 1e-14:
        return False

    def mean(order: range) -> float:
        mass = low.copy()
        left = max(0.0, spare)
        for i in order:
            add = min(left, room[i])
            mass[i] += add
            left -= add
        return math.fsum(i * p for i, p in enumerate(mass))

    margin = rounding(answer.score) + levels * 1e-14
    return mean(range(levels)) - margin <= answer.score <= mean(range(levels - 1, -1, -1)) + margin


def _distribution(key: str, probabilities: Mapping[str, float],
                  options: set[str]) -> dict[str, float]:
    parsed = strict.mapping(probabilities, "probabilities", strict.share)
    if parsed.keys() != options:
        _reject(key, "gave a distribution over other options than those offered")
    return parsed


def _reject(key: str, fault: str) -> NoReturn:
    raise JudgmentUnavailable(f"question {key!r}: the judge {fault}: answer the question again")

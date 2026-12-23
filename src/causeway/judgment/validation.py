"""Checking that a judge answered the question it was asked.

A typed answer is only safe if somebody checks the type. A probability of NaN is
neither above nor below any threshold, so every comparison with it is false and the
guardrail that uses it says nothing. An option that was never offered, or an answer
to a question nobody asked, means the reply cannot be trusted at all. So any fault
rejects the whole reply as ``JudgmentUnavailable`` and the caller fails closed.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import replace
from typing import Any, NoReturn

from ..contracts.judgment import (
    Choice,
    ChoiceAnswer,
    JudgmentResult,
    Noul,
    NoulAnswer,
    Question,
    Score,
    ScoreAnswer,
)
from ..errors import JudgmentUnavailable

_SUM_TOLERANCE = 0.05
"""Providers round each probability, so a distribution rarely sums to exactly 1."""


def validate_answers(questions: Mapping[str, Question], result: JudgmentResult) -> None:
    """Raise ``JudgmentUnavailable`` unless ``result`` answers exactly ``questions``.

    Messages name the question and the fault. They do not repeat the bad answer,
    which is text a model chose.
    """
    if set(result.answers) != set(questions):
        missing = len(set(questions) - set(result.answers))
        extra = len(set(result.answers) - set(questions))
        raise JudgmentUnavailable(
            f"the judge left {missing} questions unanswered and answered {extra} nobody asked"
        )
    for key, question in questions.items():
        answer = result.answers[key]
        match question, answer:
            case Noul(), NoulAnswer():
                _within(key, "probability", answer.noul, 0.0, 1.0)
            case Choice(), ChoiceAnswer():
                if answer.choice not in question.criteria:
                    _reject(key, "chose an option that was not offered")
                _distribution(key, answer.probabilities, set(question.criteria))
                _within(key, "confidence", answer.confidence, 0.0, 1.0)
            case Score(), ScoreAnswer():
                levels = len(question.criteria)
                _within(key, "score", answer.score, 0.0, float(levels - 1))
                _distribution(key, answer.probabilities, {str(i) for i in range(levels)})
                _within(key, "confidence", answer.confidence, 0.0, 1.0)
            case _:
                _reject(key, "answered with the wrong type")


def in_our_words(questions: Mapping[str, Question], result: JudgmentResult) -> JudgmentResult:
    """A valid result with every legend taken from the question that was asked.

    The legend is the only free text in an answer. A judge that was fooled by what it read
    could put it there, and whoever asked may not be cleared for it.
    """
    answers = dict(result.answers)
    for key, question in questions.items():
        answer = answers[key]
        if isinstance(question, Score) and isinstance(answer, ScoreAnswer):
            legend = {str(level): text for level, text in enumerate(question.criteria)}
            answers[key] = replace(answer, legend=legend)
    return replace(result, answers=answers)


def _distribution(key: str, probabilities: Mapping[str, float], options: set[str]) -> None:
    if set(probabilities) != options:
        _reject(key, "gave a distribution over other options than those offered")
    for value in probabilities.values():
        _within(key, "probability", value, 0.0, 1.0)
    if abs(sum(probabilities.values()) - 1.0) > _SUM_TOLERANCE:
        _reject(key, "gave probabilities that do not add up to one")


def _within(key: str, name: str, value: Any, low: float, high: float) -> None:
    # ``bool`` is an ``int`` in Python, and ``True`` is not a calibrated probability.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _reject(key, f"gave a {name} that is not a number")
    if not math.isfinite(value) or not low <= value <= high:
        _reject(key, f"gave a {name} outside {low:g} to {high:g}")


def _reject(key: str, fault: str) -> NoReturn:
    raise JudgmentUnavailable(f"question {key!r}: the judge {fault}")

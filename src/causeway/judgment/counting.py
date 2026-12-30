"""Counting judge calls, so a run's budget can charge for all of them.

A board with six members makes about six calls and a suite makes one. In 0.1 the run
charged one call for either. The count is taken where the call is made, so a new
supervisor cannot be forgotten.
"""

from __future__ import annotations

from collections.abc import Callable

from ..contracts.judgment import JudgmentResult, Question, State, SystemOne
from .validation import ask


class CountingJudge:
    """A ``SystemOne`` that counts what passes through it."""

    def __init__(self, inner: SystemOne, *, charge: Callable[[int], None] | None = None) -> None:
        """``charge`` is told the number of questions before each call is made. If it
        raises, for example because the budget is spent, the call does not happen."""
        self.inner = inner
        self._charge = charge
        self.calls = 0
        """Calls attempted, including any that failed. A failed call still cost."""
        self.questions = 0

    @property
    def model_id(self) -> str:
        """The wrapped judge's model identifier."""
        return self.inner.model_id

    def ask(self, state: State, questions: dict[str, Question]) -> JudgmentResult:
        """Charge for the call, count it, then make it."""
        if self._charge is not None:
            self._charge(len(questions))
        self.calls += 1
        self.questions += len(questions)
        return ask(self.inner, state, questions)

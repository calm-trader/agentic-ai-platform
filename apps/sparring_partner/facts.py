"""What the validation register says about a model, asked by the guard itself."""

from __future__ import annotations

from typing import Final

from causeway.contracts.facts import Fact, FactRequest
from causeway.gateway.facts import answer

from .records import ReviewDesk

VALIDATION_STANDS: Final = "validation_stands"


class ValidationRegister:
    """Answers whether an independent validation of this model stands today.

    The proposal may say "validation-id: VAL-2291" as often as it likes. That is text.
    This is the register.
    """

    def __init__(self, desk: ReviewDesk) -> None:
        self._desk = desk

    @property
    def names(self) -> frozenset[str]:
        """The one fact this register answers."""
        return frozenset({VALIDATION_STANDS})

    def fetch(self, request: FactRequest) -> Fact | None:
        """Look the model up. No record means no answer, and policy then refuses."""
        record = self._desk.validations.get(request.resource or "")
        if record is None:
            return None
        return answer(request, holds=True, source="validation register", ref=record)

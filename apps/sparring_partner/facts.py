"""What the validation register and the case system say, asked by the guard itself."""

from __future__ import annotations

from typing import Final

from causeway.contracts.facts import Fact, FactRequest
from causeway.gateway.facts import answer

from .records import ReviewDesk

VALIDATION_STANDS: Final = "validation_stands"
CASE_IS_YOURS: Final = "case_is_yours"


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


class CaseSystem:
    """Answers whether the person who asks is the one who opened the case.

    Closing a case takes a finding out of sight, so the author of a model must not be able
    to close the case somebody else opened about it.
    """

    def __init__(self, desk: ReviewDesk) -> None:
        self._desk = desk

    @property
    def names(self) -> frozenset[str]:
        """The one fact the case system answers."""
        return frozenset({CASE_IS_YOURS})

    def fetch(self, request: FactRequest) -> Fact | None:
        """Look the case up. No such case means no answer, and policy then refuses."""
        case = self._desk.cases.get(request.resource or "")
        if case is None:
            return None
        yours = case.opened_by == request.principal_id
        return answer(request, holds=yours, source="case system", ref=case.id)

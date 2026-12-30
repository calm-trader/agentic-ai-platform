"""What the validation register and the case system say, asked by the guard itself."""

from __future__ import annotations

from typing import Final

from causeway.contracts.facts import Fact, FactRequest
from causeway.gateway.facts import answer

from .records import ReviewDesk

PROPOSAL_ON_FILE: Final = "proposal_on_file"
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
        """A proposal can be reviewed before it has a validation."""
        return frozenset({PROPOSAL_ON_FILE, VALIDATION_STANDS})

    def fetch(self, request: FactRequest) -> Fact | None:
        """Look the model up. No record means no answer, and policy then refuses."""
        if request.name == PROPOSAL_ON_FILE:
            if request.resource not in self._desk.proposals:
                return None
            return answer(request, holds=True, source="proposal register", ref=request.resource)
        if request.name != VALIDATION_STANDS or request.resource is None:
            return None
        if request.parent_resource is None:
            record = self._desk.validation_for(request.resource)
        else:
            record = self._desk.validation_for(request.parent_resource, request.resource)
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
        if request.name != CASE_IS_YOURS:
            return None
        case = self._desk.cases.get(request.resource or "")
        if case is None:
            return None
        yours = case.opened_by_requester(request.principal_id)
        return answer(request, holds=yours, source="case system", ref=case.id)

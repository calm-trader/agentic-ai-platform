"""What the claims and consent systems can confirm."""

from __future__ import annotations

from causeway.contracts.facts import Fact, FactRequest
from causeway.gateway.facts import answer

from .office import Office


class OfficeRecords:
    """Answers from the claims system and the consent register."""

    names = frozenset({"claim_is_approved", "claimant_matches", "share_consent_on_file"})

    def __init__(self, office: Office) -> None:
        self._office = office

    def fetch(self, request: FactRequest) -> Fact | None:
        """Answer one closed question, or nothing when there is no such claim."""
        claim = self._office.claims.get(str(request.resource))
        if claim is None:
            return None
        if request.name == "share_consent_on_file":
            holds = (claim.claimant_id, str(request.counterparty)) in self._office.consents
        elif request.name == "claimant_matches":
            holds = claim.claimant_id == request.subject
        else:
            holds = claim.status == "approved"
        return answer(request, holds=holds, source="claims", ref=f"claim:{request.resource}")

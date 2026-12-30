"""What the clinic's systems of record can answer.

A provider gets a closed question: which patient, which recipient, which request, which
sections from a fixed list. It never sees the agent's words, so nothing a model writes can
turn into a consent. No record means no answer, and no answer means a refusal.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from causeway.contracts.facts import Fact, FactRequest
from causeway.gateway.facts import answer

from .records import ClinicRecords, Consent, Source

PART2_SECTIONS = ("medications", "treatment_plan")

Answer = tuple[bool, str]
"""Whether it holds, and the record that shows it."""


def _fetch(
    questions: dict[str, Callable[[FactRequest], Answer | None]], request: FactRequest, source: str,
) -> Fact | None:
    if request.name not in questions:
        return None
    found = questions[request.name](request)
    if found is None:
        return None
    return answer(request, holds=found[0], source=source, ref=found[1])


@dataclass(frozen=True, slots=True)
class ConsentRegistry:
    """Signed forms: authorizations, Part 2 consents, and their withdrawals."""

    records: ClinicRecords

    @property
    def names(self) -> frozenset[str]:
        """The facts this registry answers."""
        return frozenset(self._questions())

    def fetch(self, request: FactRequest) -> Fact | None:
        """Look the form up now. A withdrawal counts from the moment it is recorded."""
        if self.records.consent_registry_down:
            raise ConnectionError("the consent registry cannot be reached")
        return _fetch(self._questions(), request, "consent-registry")

    def _questions(self) -> dict[str, Callable[[FactRequest], Answer | None]]:
        return {
            "authorization.valid": self._authorization,
            "consent.part2": self._part2,
            # The clinic holds no form of these two kinds, so it always answers "no
            # record". Leaving them out would stop the platform from starting: the
            # profile wants someone to answer for every rule it ships.
            "consent.part2_counseling_notes": lambda request: None,
            "authorization.psychotherapy_notes": lambda request: None,
        }

    def _authorization(self, request: FactRequest) -> Answer | None:
        """A form must cover this patient, this recipient, and every section asked for."""
        asked = self.records.release_for(request.resource, request.subject, request.counterparty)
        if asked is None or request.fields != asked.sections:
            return None
        return self._covers(request, self.records.authorizations)

    def _part2(self, request: FactRequest) -> Answer | None:
        # The viewer opens the whole record. No smaller view is offered.
        return self._covers(
            replace(request, fields=frozenset(PART2_SECTIONS)), self.records.part2_consents
        )

    @staticmethod
    def _covers(request: FactRequest, forms: list[Consent]) -> Answer | None:
        for form in forms:
            if (form.patient != request.subject or form.recipient != request.counterparty
                    or request.purpose not in form.purposes):
                continue
            if form.live(request.at) and request.fields <= form.sections:
                return True, form.ref
        return None


@dataclass(frozen=True, slots=True)
class ClinicFacts:
    """Care teams, recipients, contact choices and prescriptions."""

    records: ClinicRecords

    @property
    def names(self) -> frozenset[str]:
        """The facts the clinic's own systems answer."""
        return frozenset(self._questions())

    def fetch(self, request: FactRequest) -> Fact | None:
        """Look the record up."""
        return _fetch(self._questions(), request, "clinic-records")

    def _questions(self) -> dict[str, Callable[[FactRequest], Answer | None]]:
        return {
            "relationship.treating": self._treating,
            "recipient.verified": self._recipient,
            "communication.channel_accepted": self._channel,
            "prescription.refillable": self._refillable,
            "release.no_part2_content": self._no_part2,
        }

    def _treating(self, request: FactRequest) -> Answer | None:
        patient = self.records.patients.get(request.subject or "")
        if patient is None:
            return None
        treating = self.records.treating(request.principal_id, request.subject)
        return treating, f"care-team/{patient.id}"

    def _recipient(self, request: FactRequest) -> Answer | None:
        if not self.records.release_for(request.resource, request.subject, request.counterparty):
            return None
        proof = self.records.verified_recipients.get(request.counterparty or "")
        return None if proof is None else (True, proof)

    def _channel(self, request: FactRequest) -> Answer | None:
        patient = self.records.patients.get(request.subject or "")
        if patient is None:
            return None
        holds = self.records.contact_allowed(request.subject, request.counterparty)
        return holds, f"contact-choice/{patient.id}"

    def _refillable(self, request: FactRequest) -> Answer | None:
        order = self.records.prescriptions.get(request.resource or "")
        if order is None or order.id != request.resource:
            return None
        return order.refillable(request.subject), order.id

    def _no_part2(self, request: FactRequest) -> Answer | None:
        """Whether every requested section is free of Part 2 records.

        The source system knows this. The text of a medication line does not say it.
        """
        patient = self.records.patients.get(request.subject or "")
        if patient is None or patient.id != request.subject:
            return None
        found = any(patient.section(name, Source.PART2) for name in request.fields)
        return not found, f"source-check/{patient.id}"

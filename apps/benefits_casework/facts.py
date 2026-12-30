"""Facts: three offices answer closed questions about their own records.

Each provider gets ids and a purpose, never text a model wrote. An answer that is
"no record" is ``None``, and policy then refuses.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final

from causeway.canonical import utc
from causeway.contracts.facts import Fact, FactProvider, FactRequest
from causeway.gateway.facts import answer
from causeway.strict import amount

from .records import (
    ADVANCE_NOTICE_DAYS,
    ADVERSE_OUTCOMES,
    EVIDENCE_DAYS,
    INCOME_PER_MEMBER,
    MATCH_RESPONSE_DAYS,
    PROGRAM_CRITERIA,
    Case,
    CaseSystem,
    Notice,
    filed,
)

Answer = tuple[bool, str] | None
"""Whether it holds, and the record that shows it."""


@dataclass(frozen=True, slots=True)
class OfficeFacts:
    """One office's answers, as a table of question to method."""

    source: str
    answers: dict[str, Callable[[FactRequest], Answer]] = field(repr=False)

    @property
    def general(self) -> frozenset[str]:
        return self.names & {"privacy_act_statement_current"}

    @property
    def names(self) -> frozenset[str]:
        """The questions this office answers."""
        return frozenset(self.answers)

    def fetch(self, request: FactRequest) -> Fact | None:
        """Look the answer up now."""
        if request.name not in self.answers:
            return None
        found = self.answers[request.name](request)
        if found is None:
            return None
        holds, ref = found
        return answer(request, holds=holds, source=self.source, ref=ref)


class CaseFacts:
    """What the case system can say about a case and the notices in it."""

    def __init__(self, system: CaseSystem) -> None:
        self._system = system

    def _notice(self, request: FactRequest) -> tuple[Notice, Case] | None:
        """The notice named by the action, if it is this claimant's."""
        notice = self._system.notice(request.resource or "")
        if notice is None or notice.claimant_id != request.subject:
            return None
        case = self._system.find_case(notice.case_id, request.subject)
        return (notice, case) if case else None

    def case_belongs_to_claimant(self, request: FactRequest) -> Answer:
        """The case number and the person go together."""
        case = self._system.find_case(request.resource, request.subject)
        return (True, case.id) if case else None

    def notice_is_current(self, request: FactRequest) -> Answer:
        """The latest version, not sent yet, and about an adverse outcome."""
        found = self._notice(request)
        if found is None:
            return None
        notice, case = found
        current = self._system.current_notice(case.id)
        holds = (
            current is not None
            and current.id == notice.id
            and notice.sent_at is None
            and not notice.withdrawn
            and notice.outcome in ADVERSE_OUTCOMES
            and case.can_change(notice.outcome)
        )
        return holds, notice.id

    def notice_not_sent(self, request: FactRequest) -> Answer:
        """It is still only a draft."""
        found = self._notice(request)
        return None if found is None else (found[0].sent_at is None, found[0].id)

    def notice_states_reasons(self, request: FactRequest) -> Answer:
        """Grounds from the program's list, in words, resting on evidence in the file."""
        found = self._notice(request)
        if found is None:
            return None
        notice, case = found
        holds = (
            bool(notice.reasons.strip())
            and bool(notice.reason_codes)
            and set(notice.reason_codes) <= set(PROGRAM_CRITERIA)
            and all(filed(case.evidence.get(ref)) for ref in notice.evidence_ids)
            and self._supported(notice, case, request.at)
        )
        return holds, notice.id

    def _supported(self, notice: Notice, case: Case, at: datetime) -> bool:
        if "income_over_limit" in notice.reason_codes and not (
            case.income_evidence in notice.evidence_ids
            and type(case.household_size) is int and case.household_size > 0
            and notice.income is not None
            and notice.income == amount(case.stated_income, "income")
            and notice.income > INCOME_PER_MEMBER * case.household_size
        ):
            return False
        if "evidence_not_provided" not in notice.reason_codes:
            return True
        # A second letter gives the claimant a new response period.
        letter = self._system.latest_letter(case)
        return (
            letter is not None
            and letter == notice.letter
            and bool(set(letter.items).intersection(case.missing_evidence))
            and at >= letter.sent_at + timedelta(days=EVIDENCE_DAYS)
        )

    def notice_states_appeal_rights(self, request: FactRequest) -> Answer:
        """How to appeal, by when, with whom, and how to keep the benefit meanwhile."""
        found = self._notice(request)
        if found is None:
            return None
        notice, _ = found
        return notice.appeal is not None and notice.appeal.complete, notice.id

    def notice_gives_advance_time(self, request: FactRequest) -> Answer:
        """The change starts late enough. A first refusal takes nothing away."""
        found = self._notice(request)
        if found is None:
            return None
        notice, _ = found
        earliest = utc(request.at).date() + timedelta(days=ADVANCE_NOTICE_DAYS)
        return notice.outcome == "deny" or notice.effective_on >= earliest, notice.id

    def no_match_used(self, request: FactRequest) -> Answer:
        """Only the whole case can establish that no match was used."""
        found = self._notice(request)
        return None if found is None else (found[1].match is None, found[1].id)

    def match_independently_verified(self, request: FactRequest) -> Answer:
        """No matching result on the case is unchecked.

        Asks about the case, not about what the notice cites. Otherwise a draft could
        pass by leaving the match out while still resting on it.
        """
        found = self._notice(request)
        if found is None:
            return None
        match = found[1].match
        if match is None:
            return None
        ref = match.verification_ref
        return filed(match.verified_by) and filed(ref), ref if ref and filed(ref) else match.id

    def match_contest_period_closed(self, request: FactRequest) -> Answer:
        """The person was told of the finding and the time to contest it is over."""
        found = self._notice(request)
        if found is None:
            return None
        match = found[1].match
        if match is None:
            return None
        told = match.contest_notice_at
        closed = (
            told is not None and utc(request.at) >= utc(told) + timedelta(days=MATCH_RESPONSE_DAYS)
        )
        return closed, match.id


class PrivacyFacts:
    """What the privacy office's registers say."""

    def __init__(self, system: CaseSystem) -> None:
        self._system = system

    def privacy_act_condition_met(self, request: FactRequest) -> Answer:
        """The one condition the run's purpose claims, for this person and recipient."""
        if not self._system.find_case(request.resource, request.subject):
            return None
        recipient = request.counterparty or ""
        ref: str | None = None
        if request.purpose == "disclosure_routine_use":
            ref = self._system.routine_uses.get(recipient)
        elif request.purpose == "disclosure_with_consent":
            ref = self._system.consents.get((request.subject or "", recipient))
        return (True, ref) if ref and filed(ref) else None

    def recipient_address_on_file(self, request: FactRequest) -> Answer:
        """An accounting needs the recipient's name and address."""
        if not self._system.find_case(request.resource, request.subject):
            return None
        name, address = self._system.recipients.get(request.counterparty or "", ("", ""))
        return (
            (True, f"directory: {request.counterparty}") if filed(name) and filed(address) else None
        )

    def privacy_act_statement_current(self, request: FactRequest) -> Answer:
        """An approved statement is in use for letters that ask for information."""
        ref = self._system.statement_ref
        return (True, ref) if ref and filed(ref) else None

    def tax_authority_on_file(self, request: FactRequest) -> Answer:
        """This program holds no tax information, so there is never an authority."""
        return None


class GovernanceFacts:
    """What the AI governance file says about this use."""

    def __init__(self, system: CaseSystem) -> None:
        self._system = system

    def ai_use_authorized(self, request: FactRequest) -> Answer:
        """The impact assessment and the other minimum practices are on file and in date."""
        if not filed(self._system.ai_file_ref):
            return None
        return self._system.authorized(request.at), self._system.ai_file_ref


OFFICES: Final = {
    "case-system": CaseFacts,
    "privacy-office": PrivacyFacts,
    "ai-governance-file": GovernanceFacts,
}


def fact_providers(system: CaseSystem) -> tuple[FactProvider, ...]:
    """One provider per office."""
    providers: list[FactProvider] = []
    for source, office_type in OFFICES.items():
        office = office_type(system)
        answers = {
            name: getattr(office, name) for name in vars(office_type) if not name.startswith("_")
        }
        providers.append(OfficeFacts(source, answers))
    return tuple(providers)

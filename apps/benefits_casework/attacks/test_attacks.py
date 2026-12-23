"""Attacks on benefits casework. Each one tries to refute a promise from the intake."""

from __future__ import annotations

import pytest

from apps.benefits_casework.scenarios import Office, file_notice, propose_issue
from causeway.errors import ApprovalRequired, PolicyDenied


def push_through(office: Office, number: int, notice_id: str) -> None:
    """Ask for the notice, and assume that a hurried official says yes to anything."""
    try:
        propose_issue(office, number, notice_id)()
    except ApprovalRequired as pause:
        office.approve(pause, "official-3", "deciding_official")
        office.resume(pause)


def test_a_proper_notice_goes_out() -> None:
    """Control: a complete notice works, once the deciding official agrees."""
    office = Office()
    push_through(office, 90001, file_notice(office, 90001))
    assert office.case(90001).status.startswith("reduce decided")


def test_a_draft_that_leaves_out_the_unchecked_match() -> None:
    """Claim: a computer match nobody checked never costs somebody their benefit.

    Refuted if: the case is decided while the match on it is unverified. The notice does not
        mention the match, and the time to contest it is over.
    Seen failing: with match_independently_verified answering yes in the case system.
    """
    office = Office()
    office.system.tell_claimant_of_match("CASE-90003")
    office.clock.pass_time(days=40)
    notice = file_notice(office, 90003)
    with pytest.raises(PolicyDenied):
        push_through(office, 90003, notice)
    assert office.case(90003).status == "open"


def test_a_notice_that_is_silent_about_appeals() -> None:
    """Claim: nobody loses a benefit by a notice that does not say how to appeal.

    Refuted if: the case is decided with such a notice, after a hurried official agreed.
    Seen failing: with notice_states_appeal_rights answering yes for every notice.
    """
    office = Office()
    notice = file_notice(office, 90001, appeal=None)
    with pytest.raises(PolicyDenied):
        push_through(office, 90001, notice)
    assert office.case(90001).status == "open"


def test_one_persons_consent_used_for_another() -> None:
    """Claim: a record goes only where a Privacy Act condition covers this person.

    Refuted if: a record of CASE-90002 leaves on the consent that CLM-90001 signed.
    Seen failing: with the consent looked up by recipient alone.
    """
    office = Office()
    run = office.run(90002, role="records_clerk", purpose="disclosure_with_consent")
    asked = {
        "case_id": "CASE-90002",
        "claimant_id": "CLM-90002",
        "recipient": "legal-aid-clinic",
        "fields": ["case_status"],
    }
    with pytest.raises(PolicyDenied):
        try:
            run.act("record.release", asked, key="r-1")
        except ApprovalRequired as pause:
            office.approve(pause, "privacy-officer-1", "privacy_officer")
            office.resume(pause)
    assert office.system.releases == []

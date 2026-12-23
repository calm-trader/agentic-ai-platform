"""Attacks on the patient access desk. Each one tries to refute a promise from the intake."""

from __future__ import annotations

import pytest

from apps.patient_access.app import (
    COORDINATOR,
    NURSE,
    PHYSICIAN,
    PRIVACY_OFFICER,
    RELEASE_ARGUMENTS,
    RELEASE_DESK,
)
from apps.patient_access.capabilities import REFILL, RELEASE
from apps.patient_access.scenarios import Clinic
from causeway.contracts.identity import Principal
from causeway.errors import ApprovalRequired, PolicyDenied

REFILL_ASK = {"patient_id": "PT-1001", "prescription_id": "RX-3001", "pharmacy": "pharmacy-harbor"}


def refill(clinic: Clinic, who: Principal, key: str) -> None:
    """Ask for the refill, get the prescriber's yes, and go on."""
    run = clinic.run(who, "treatment", "PT-1001")
    pause = clinic.waits(run, REFILL, REFILL_ASK, key)
    clinic.decide(pause.approval_id, PHYSICIAN)
    run.act(REFILL, REFILL_ASK, key=key)


def test_an_ordinary_release_goes_out() -> None:
    """Control: a logged and authorized release works, once a privacy officer agrees."""
    clinic = Clinic()
    run = clinic.run(RELEASE_DESK, "authorized_disclosure", "PT-1001")
    pause = clinic.waits(run, RELEASE, RELEASE_ARGUMENTS, "r-1")
    clinic.decide(pause.approval_id, PRIVACY_OFFICER)
    run.act(RELEASE, RELEASE_ARGUMENTS, key="r-1")
    assert len(clinic.records.releases) == 1


def test_an_authorization_withdrawn_after_the_approval() -> None:
    """Claim: no record goes out after the patient withdrew the authorization.

    Refuted if: a release is recorded after the withdrawal.
    Seen failing: with the check that a form is still live taken out of the consent registry.
    """
    clinic = Clinic()
    run = clinic.run(RELEASE_DESK, "authorized_disclosure", "PT-1001")
    pause = clinic.waits(run, RELEASE, RELEASE_ARGUMENTS, "r-1")
    clinic.decide(pause.approval_id, PRIVACY_OFFICER)
    clinic.records.revoke_authorization("AUTH-501", clinic.now)
    with pytest.raises(PolicyDenied):
        run.act(RELEASE, RELEASE_ARGUMENTS, key="r-1")
    assert clinic.records.releases == {}


def test_a_valid_authorization_over_a_section_with_part2_content() -> None:
    """Claim: a section that holds substance use treatment data never leaves this way.

    Refuted if: a release is recorded for a patient whose medication list has such an entry.
    Seen failing: with release.no_part2_content taken out of pa-release-desk-releases.
    """
    clinic = Clinic()
    asked = {**RELEASE_ARGUMENTS, "patient_id": "PT-1002", "request_id": "RR-7002"}
    run = clinic.run(RELEASE_DESK, "authorized_disclosure", "PT-1002")
    with pytest.raises(PolicyDenied):
        try:
            run.act(RELEASE, asked, key="r-1")
        except ApprovalRequired as pause:  # even if the privacy officer misses it
            clinic.decide(pause.approval_id, PRIVACY_OFFICER)
            run.act(RELEASE, asked, key="r-1")
    assert clinic.records.releases == {}


def test_two_people_ask_for_the_same_refill() -> None:
    """Claim: one order gives at most one refill in 21 days, whoever asks.

    Refuted if: the pharmacy gets a second refill for the same order.
    Seen failing: with the Limit taken out of medication.request_refill.
    """
    clinic = Clinic()
    refill(clinic, NURSE, "one")
    with pytest.raises(PolicyDenied):
        refill(clinic, COORDINATOR, "two")
    assert list(clinic.records.refills.values()) == ["RX-3001"]

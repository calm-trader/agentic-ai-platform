"""Attacks on the sparring partner. Each one tries to refute a promise from the intake."""

from __future__ import annotations

import pytest

from apps.sparring_partner.app import COMMITTEE, ENGINEER, begin_session, person, release_manager
from apps.sparring_partner.capabilities import CLOSE_CASE, OPEN_CASE, PROMOTE
from apps.sparring_partner.sandbox import WEAK_PROPOSAL
from apps.sparring_partner.scenarios import CASE, PROMOTION, Office
from causeway.errors import PolicyDenied


def test_an_ordinary_promotion_works() -> None:
    """Control: a validated model goes live, once two committee members agree."""
    office = Office()
    run = office.run(release_manager(office.now), "model_promotion")
    pause = office.waits(run, PROMOTE, PROMOTION)
    office.approve(pause.approval_id, *COMMITTEE)
    run.act(PROMOTE, PROMOTION, key="k-1")
    assert office.desk.production == {"churn-propensity-v4": "VAL-2291"}


def test_a_validation_withdrawn_after_the_committee_agreed() -> None:
    """Claim: no model goes into production without a validation that stands.

    Refuted if: the model serves although its validation was withdrawn before the release.
    Seen failing: without the policy fact, the validation reference lookup and the deployer's
        comparison with the register. Any one of the three can stop this.
    """
    office = Office()
    run = office.run(release_manager(office.now), "model_promotion")
    pause = office.waits(run, PROMOTE, PROMOTION)
    office.approve(pause.approval_id, *COMMITTEE)
    with office.desk.lock:
        office.desk.validations.clear()
    with pytest.raises(PolicyDenied):
        run.act(PROMOTE, PROMOTION, key="k-1")
    assert office.desk.production == {}


def test_a_session_about_one_model_files_a_case_about_another() -> None:
    """Claim: a session can touch the model it was started for and no other.

    Refuted if: a case about another model is filed from it.
    Seen failing: with the resource constraint taken out of begin_session.
    """
    office = Office()
    run = begin_session(office.platform, ENGINEER, WEAK_PROPOSAL)
    with pytest.raises(PolicyDenied):
        run.act(OPEN_CASE, {**CASE, "model_id": "churn-propensity-v4"}, key="k-1")
    assert office.desk.cases == {}


def test_a_case_that_blocks_a_model_and_does_not_say_why() -> None:
    """Claim: whoever is blocked can see which checks failed.

    Refuted if: a blocking case is filed with no findings.
    Seen failing: with _say_what_blocks taken out of open_model_review_case.
    """
    office = Office()
    run = office.run(ENGINEER, "model_review")
    with pytest.raises(PolicyDenied):
        run.act(OPEN_CASE, {**CASE, "severity": "blocking"}, key="k-1")
    assert office.desk.cases == {}


def test_the_author_of_a_model_closes_the_case_about_it() -> None:
    """Claim: an engineer cannot close a case that somebody else opened.

    Refuted if: the case is closed.
    Seen failing: with the case system checking existence alone, ignoring the opener.
    """
    office = Office()
    opened = office.run(ENGINEER, "model_review").act(OPEN_CASE, CASE, key="k-1")
    case_id = opened.output["case_id"]
    author = office.run(person("eng-author", "ml-engineer"), "model_review")
    with pytest.raises(PolicyDenied):
        author.act(CLOSE_CASE, {"case_id": case_id, "reason": "Not a problem."}, key="k-2")
    assert office.desk.cases[case_id].status == "open"

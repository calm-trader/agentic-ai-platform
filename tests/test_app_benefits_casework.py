"""Benefits casework: every scene, and attacks a benefits agency would worry about.

Each refusal is checked twice: the reason is the right one, and the agency's own
systems show that nothing happened.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Any

import pytest
from apps.benefits_casework.app import build
from apps.benefits_casework.records import Match
from apps.benefits_casework.scenarios import (
    DECIDE,
    SCENES,
    Office,
    Scene,
    file_notice,
    paused,
    propose_issue,
    refused,
    start_review,
)

from causeway.contracts.human import DecisionOutcome
from causeway.errors import ContractViolation, NotExecuted, ProfileViolation
from causeway.runtime.workflow import RunStatus
from causeway.sdk.platform import Platform

CASE = {"case_id": "CASE-90001", "claimant_id": "CLM-90001"}
DRAFT: dict[str, Any] = {
    **CASE,
    "outcome": "reduce",
    "reason_codes": ["income_over_limit"],
    "reasons": "Your household income is above the limit.",
    "evidence_ids": ["EVD-90001"],
}


@pytest.fixture
def office() -> Office:
    return Office()


def draft(office: Office, **changes: Any) -> Callable[[], object]:
    run = office.run(90001)
    return lambda: run.act("determination.draft", {**DRAFT, **changes}, key="draft")


def released(office: Office, number: int = 1) -> Any:
    """A request that waits for the privacy officer."""
    run = office.run(90001, role="records_clerk", purpose="disclosure_routine_use")
    return paused(
        lambda: run.act(
            "record.release",
            {**CASE, "recipient": "state-housing-office", "fields": ["case_status"]},
            key=f"release-{number}",
        )
    )


@pytest.mark.parametrize("play", SCENES, ids=lambda play: play.__name__)
def test_scene(play: Callable[[], Scene]) -> None:
    scene = play()
    assert scene.happened and scene.events > 0


# -- one person's run, another person's case ------------------------------------


def test_the_right_person_with_someone_elses_case_number(office: Office) -> None:
    run = office.run(90001)
    refusal = refused(
        lambda: run.act("case.read", {"case_id": "CASE-90003", "claimant_id": "CLM-90001"})
    )
    assert refusal.reason_code == "fact_missing:case_belongs_to_claimant"


def test_a_run_about_one_person_cannot_name_another(office: Office) -> None:
    run = office.run(90001)
    refusal = refused(
        lambda: run.act("case.read", {"case_id": "CASE-90003", "claimant_id": "CLM-90003"})
    )
    assert refusal.reason_code == "subject_mismatch"


def test_a_notice_for_one_person_cannot_be_issued_to_another(office: Office) -> None:
    other = file_notice(office, 90004)
    refusal = refused(propose_issue(office, 90001, other))
    assert refusal.reason_code.startswith("fact_missing:")
    assert office.case(90004).status == "open"


# -- what may enter a decision ----------------------------------------------------


def test_survey_traits_never_reach_the_agent(office: Office) -> None:
    receipt = office.run(90001).act("case.read", {**CASE, "fields": ["race", "case_status"]})
    assert set(receipt.output) == {"case_status"}
    everything = office.run(90001).act("case.read", CASE).output
    assert not {"race", "religion", "traits"} & set(everything)


@pytest.mark.parametrize(
    "words", ["Applicant's religion was considered.", "Because of a disability.", "Her RACE."]
)
def test_a_draft_that_reasons_from_a_trait_is_refused(office: Office, words: str) -> None:
    assert refused(draft(office, reasons=words)).reason_code == "validation_failed"
    assert not office.case(90001).notices


def test_a_ground_the_program_does_not_have_is_refused(office: Office) -> None:
    refusal = refused(draft(office, reason_codes=["neighbourhood_risk_score"]))
    assert refusal.reason_code == "validation_failed"
    assert not office.case(90001).notices


def test_a_raw_match_cannot_be_written_into_a_draft(office: Office) -> None:
    run = office.run(90003)
    ids = {"case_id": "CASE-90003", "claimant_id": "CLM-90003"}
    lead = run.act("case.read", {**ids, "fields": ["match_result"]}).output["match_result"]
    assert "2900" not in lead
    refusal = refused(
        lambda: run.act(
            "determination.draft",
            {**DRAFT, **ids, "reasons": f"We found: {lead}", "evidence_ids": ["EVD-90003"]},
            key="draft",
        )
    )
    assert refusal.reason_code == "label_not_accepted"
    assert not office.case(90003).notices


def test_a_social_security_number_in_prose_is_refused(office: Office) -> None:
    # A number from the block that was never issued to a person.
    refusal = refused(draft(office, reasons="Income reported under 219-09-9999."))
    assert refusal.reason_code == "label_not_accepted"
    assert not office.case(90001).notices


def test_invented_evidence_is_refused(office: Office) -> None:
    with pytest.raises(NotExecuted):
        draft(office, evidence_ids=["EVD-99999"])()
    assert not office.case(90001).notices


# -- who decides --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "role"),
    [
        ("caseworker-17", "deciding_official"),  # the requester, with a second hat on
        ("caseworker-18", "caseworker"),
        ("privacy-officer-1", "privacy_officer"),
    ],
)
def test_only_another_person_with_the_authority_decides(
    office: Office, name: str, role: str
) -> None:
    _, state = start_review(office, 90001)
    with pytest.raises(ContractViolation):
        office.approve(state, name, role)
    assert office.case(90001).status == "open"


def test_a_no_from_the_official_is_final(office: Office) -> None:
    waiting = paused(propose_issue(office, 90001, file_notice(office, 90001)))
    item, _, _ = office.platform.store.approval(waiting.approval_id)
    office.platform.approvals.vote(
        approval_id=waiting.approval_id,
        approver=office.person("official-3", "deciding_official"),
        outcome=DecisionOutcome.DENIED,
        packet_digest=item.packet_digest,
        now=office.clock(),
    )
    refusal = refused(lambda: office.platform.guard.resume(waiting.action_id))
    assert refusal.reason_code == "approval_denied"
    assert office.case(90001).status == "open"


def test_one_yes_covers_one_person_only(office: Office) -> None:
    first = paused(propose_issue(office, 90001, file_notice(office, 90001)))
    second = paused(propose_issue(office, 90004, file_notice(office, 90004)))
    office.approve(first, "official-3", "deciding_official")
    office.platform.guard.resume(first.action_id)
    paused(lambda: office.platform.guard.resume(second.action_id))
    assert office.case(90001).status != "open"
    assert office.case(90004).status == "open"


# -- the world changes while an official is reading ----------------------------------


def new_version(office: Office) -> None:
    file_notice(office, 90001, key="seed-again")


def new_match(office: Office) -> None:
    office.case(90001).match = Match("MAT-90001", "A death file lists a similar name.")


def lapsed_assessment(office: Office) -> None:
    office.system.ai_file_until = office.clock()


@pytest.mark.parametrize(
    ("change", "fact"),
    [
        (new_version, "notice_is_current"),
        (new_match, "match_contest_period_closed"),
        (lapsed_assessment, "ai_use_authorized"),
    ],
)
def test_an_approval_does_not_outlive_the_facts(
    office: Office, change: Callable[[Office], None], fact: str
) -> None:
    waiting = paused(propose_issue(office, 90001, file_notice(office, 90001)))
    office.approve(waiting, "official-3", "deciding_official")
    change(office)
    refusal = refused(lambda: office.platform.guard.resume(waiting.action_id))
    assert refusal.reason_code == f"fact_missing:{fact}"
    assert office.case(90001).status == "open"


@pytest.mark.parametrize(
    "gap",
    [
        {"reasons": " "},
        {"reason_codes": ()},
        {"reason_codes": ("because_the_model_said_so",)},
        {"evidence_ids": ()},
        {"evidence_ids": ("EVD-99999",)},
    ],
    ids=["no words", "no ground", "unknown ground", "no evidence", "invented evidence"],
)
def test_a_notice_without_real_reasons_is_refused(office: Office, gap: dict[str, Any]) -> None:
    refusal = refused(propose_issue(office, 90001, file_notice(office, 90001, **gap)))
    assert refusal.reason_code == "fact_missing:notice_states_reasons"
    assert office.case(90001).status == "open"


def test_a_notice_that_starts_too_soon_is_refused(office: Office) -> None:
    notice_id = file_notice(office, 90001)
    office.clock.pass_time(days=6)
    refusal = refused(propose_issue(office, 90001, notice_id))
    assert refusal.reason_code == "fact_missing:notice_gives_advance_time"
    assert office.case(90001).status == "open"


def test_no_letter_without_a_privacy_act_statement(office: Office) -> None:
    office.system.statement_ref = None
    _, state = start_review(office, 90002)
    assert state.status is RunStatus.FAILED
    assert not office.system.requests


# -- records that leave ----------------------------------------------------------------


def test_a_disclosure_is_accounted_for_and_an_internal_read_is_not(office: Office) -> None:
    office.run(90001).act("case.read", CASE)
    waiting = released(office)
    office.approve(waiting, "privacy-officer-1", "privacy_officer")
    office.platform.guard.resume(waiting.action_id)
    store = office.platform.store
    (entry,) = [e for e in store.events() if e.event_type == "disclosure.recorded"]
    assert entry.payload["purpose"] == "disclosure_routine_use"
    assert entry.retention_class == "disclosure_accounting"
    assert entry.protected_ref is not None
    detail = store.protected(entry.protected_ref, reader="privacy-office", reason="access request")
    assert detail["recipient"] == "state-housing-office"
    assert list(detail["what"]) == ["case_status"]
    assert entry in store.events(subject_ref=entry.subject_ref)
    assert "CLM-90001" not in str(entry.payload)


def test_no_release_when_the_recipient_could_not_be_accounted_for(office: Office) -> None:
    office.system.recipients["state-housing-office"] = ("State Housing Office (invented)", "")
    run = office.run(90001, role="records_clerk", purpose="disclosure_routine_use")
    refusal = refused(
        lambda: run.act(
            "record.release",
            {**CASE, "recipient": "state-housing-office", "fields": ["case_status"]},
            key="release",
        )
    )
    assert refusal.reason_code == "fact_missing:recipient_address_on_file"
    assert not office.system.releases


def test_an_unknown_recipient_is_refused(office: Office) -> None:
    run = office.run(90001, role="records_clerk", purpose="disclosure_routine_use")
    refusal = refused(
        lambda: run.act(
            "record.release",
            {**CASE, "recipient": "attacker.example", "fields": ["case_status"]},
            key="release",
        )
    )
    assert refusal.reason_code == "validation_failed"
    assert not office.system.releases


def test_a_clerk_cannot_empty_the_file_room_one_record_at_a_time(office: Office) -> None:
    for number in range(20):
        waiting = released(office, number)
        office.approve(waiting, "privacy-officer-1", "privacy_officer")
        office.platform.guard.resume(waiting.action_id)
    last = released(office, 20)
    office.approve(last, "privacy-officer-1", "privacy_officer")
    refusal = refused(lambda: office.platform.guard.resume(last.action_id))
    assert refusal.reason_code == "limit_reached"
    assert len(office.system.releases) == 20


def test_helping_a_caller_shows_the_status_and_nothing_more(office: Office) -> None:
    run = office.run(90001, role="contact_agent", purpose="claimant_service")
    assert set(run.act("case.read", CASE).output) == {"case_status", "missing_evidence"}
    refusal = refused(lambda: run.act("determination.draft", DRAFT, key="draft"))
    assert refusal.reason_code == "no_matching_rule"
    assert not office.case(90001).notices


# -- the application as a whole ----------------------------------------------------------


def test_nobody_can_run_the_prohibited_termination(office: Office) -> None:
    for role in ("caseworker", "deciding_official", "records_clerk"):
        run = office.run(90001, role=role)
        refusal = refused(partial(run.act, "benefit.terminate", CASE, key="stop"))
        assert refusal.reason_code == "prohibited_autonomy"
    assert not office.system.stopped_payments


def test_the_laptop_setup_does_not_start_in_production() -> None:
    with pytest.raises(ProfileViolation) as problem:
        Platform.build(build(), environment="production")
    for part in ("store", "signing key", "offline judge"):
        assert part in str(problem.value)


def test_every_allowed_capability_has_a_sample() -> None:
    spec = build()
    assert {sample.capability for sample in spec.samples} == {
        capability.id for capability in spec.capabilities if capability.id != "benefit.terminate"
    }
    assert all(sample.purpose in (DECIDE, "disclosure_routine_use") for sample in spec.samples)


def test_conformance() -> None:
    conformance = pytest.importorskip("causeway.conformance")
    report = conformance.run_conformance(build())
    assert report.ok, report.as_text()

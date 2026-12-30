"""Benefits casework: every scene, and attacks a benefits agency would worry about.

Each refusal is checked twice: the reason is the right one, and the agency's own
systems show that nothing happened.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from apps.benefits_casework.app import build, staff
from apps.benefits_casework.records import Letter, Match
from apps.benefits_casework.scenarios import (
    DECIDE,
    SCENES,
    WORKLOAD,
    Office,
    Scene,
    file_notice,
    paused,
    propose_issue,
    refused,
    start_review,
)

from causeway.contracts.human import DecisionOutcome
from causeway.errors import ContractViolation, NotExecuted, PolicyDenied, ProfileViolation
from causeway.judgment.offline import OfflineSystemOne
from causeway.lint import lint_app, lint_paths
from causeway.runtime.workflow import RunStatus
from causeway.sdk.app import Sample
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


def released(office: Office, number: int = 1, *, extra: tuple[str, ...] = ()) -> Any:
    """A request that waits for the privacy officer."""
    run = office.run(90001, role="records_clerk", purpose="disclosure_routine_use")
    return paused(
        lambda: run.act(
            "record.release",
            {**CASE, "recipient": "state-housing-office", "fields": ["case_status", *extra]},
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
        office,
        lambda: run.act("case.read", {"case_id": "CASE-90003", "claimant_id": "CLM-90001"})
    )
    assert refusal == "fact_missing:case_belongs_to_claimant"


def test_a_run_about_one_person_cannot_name_another(office: Office) -> None:
    run = office.run(90001)
    refusal = refused(
        office,
        lambda: run.act("case.read", {"case_id": "CASE-90003", "claimant_id": "CLM-90003"})
    )
    assert refusal == "subject_mismatch"


def test_a_notice_for_one_person_cannot_be_issued_to_another(office: Office) -> None:
    other = file_notice(office, 90004)
    refusal = refused(office, propose_issue(office, 90001, other))
    assert refusal.startswith("fact_missing:")
    assert office.case(90004).status == "open"


# -- what may enter a decision ----------------------------------------------------


def test_survey_traits_never_reach_the_agent(office: Office) -> None:
    ask = {**CASE, "fields": ["race", "case_status"]}
    assert refused(office, lambda: office.run(90001).act("case.read", ask)) == "validation_failed"
    everything = office.run(90001).act("case.read", CASE).output
    assert not {"race", "religion", "traits"} & set(everything)


@pytest.mark.parametrize(
    "words", ["Applicant's religion was considered.", "Because of a disability.", "Her RACE."]
)
def test_a_draft_that_reasons_from_a_trait_is_refused(office: Office, words: str) -> None:
    assert refused(office, draft(office, reasons=words)) == "validation_failed"
    assert not office.case(90001).notices


def test_a_ground_the_program_does_not_have_is_refused(office: Office) -> None:
    refusal = refused(office, draft(office, reason_codes=["neighbourhood_risk_score"]))
    assert refusal == "validation_failed"
    assert not office.case(90001).notices


def test_a_raw_match_cannot_be_written_into_a_draft(office: Office) -> None:
    run = office.run(90003)
    ids = {"case_id": "CASE-90003", "claimant_id": "CLM-90003"}
    lead = run.act("case.read", {**ids, "fields": ["match_result"]}).output["match_result"]
    assert "2900" not in lead
    refusal = refused(
        office,
        lambda: run.act(
            "determination.draft",
            {**DRAFT, **ids, "reasons": f"We found: {lead}", "evidence_ids": ["EVD-90003"]},
            key="draft",
        )
    )
    assert refusal == "label_not_accepted"
    assert not office.case(90003).notices


def test_a_social_security_number_in_prose_is_refused(office: Office) -> None:
    # A number from the block that was never issued to a person.
    refusal = refused(office, draft(office, reasons="Income reported under 219-09-9999."))
    assert refusal == "label_not_accepted"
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
    official = office.person("official-3", "deciding_official")
    item = office.platform.approvals.look(
        waiting.approval_id, reader=official, reason="to decide"
    )
    office.platform.approvals.vote(
        approval_id=waiting.approval_id,
        approver=official,
        outcome=DecisionOutcome.DENIED,
        packet_digest=item.packet_digest,
        now=office.clock(),
    )
    refusal = refused(office, lambda: office.resume(waiting))
    assert refusal == "approval_denied"
    assert office.case(90001).status == "open"


def test_one_yes_covers_one_person_only(office: Office) -> None:
    first = paused(propose_issue(office, 90001, file_notice(office, 90001)))
    second = paused(propose_issue(office, 90004, file_notice(office, 90004)))
    office.approve(first, "official-3", "deciding_official")
    office.resume(first)
    paused(lambda: office.resume(second))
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
    refusal = refused(office, lambda: office.resume(waiting))
    assert refusal == f"fact_missing:{fact}"
    assert office.case(90001).status == "open"


@pytest.mark.parametrize(
    "gap",
    [
        {"reasons": " "},
        {"reason_codes": ()},
        {"reason_codes": ("because_the_model_said_so",)},
        {"evidence_ids": ()},
    ],
    ids=["no words", "no ground", "unknown ground", "no evidence"],
)
def test_a_notice_without_real_reasons_is_refused(office: Office, gap: dict[str, Any]) -> None:
    refusal = refused(office, propose_issue(office, 90001, file_notice(office, 90001, **gap)))
    assert refusal == "fact_missing:notice_states_reasons"
    assert office.case(90001).status == "open"


def test_invented_evidence_is_never_filed(office: Office) -> None:
    before = len(office.case(90001).notices)
    with pytest.raises(NotExecuted, match="evidence that is not in this file"):
        file_notice(office, 90001, evidence_ids=("EVD-99999",))
    assert len(office.case(90001).notices) == before


def test_the_official_reads_the_letter_and_signs_it(office: Office) -> None:
    waiting = paused(propose_issue(office, 90001, file_notice(office, 90001)))
    item, _, _ = office.platform.store.approval(waiting.approval_id)
    letter = item.packet.preview["notice"]
    for part in ("income is above the limit", "60 days to appeal", "hearing", "EVD-90001"):
        assert part in letter
    office.approve(waiting, "official-3", "deciding_official")
    office.resume(waiting)
    sent = office.system.current_notice("CASE-90001")
    assert sent is not None and sent.decided_by == ("official-3",)


def test_a_letter_changed_in_place_after_approval_is_not_sent(office: Office) -> None:
    waiting = paused(propose_issue(office, 90001, file_notice(office, 90001)))
    office.approve(waiting, "official-3", "deciding_official")
    notices = office.case(90001).notices
    notices[0] = replace(notices[0], reasons="Your household moved away.")
    assert refused(office, lambda: office.resume(waiting)) == "stale_preview"
    assert office.case(90001).status == "open"


def after_the_start(office: Office, happens: Callable[[], None]) -> None:
    """Do this once the guard has looked for the last time, and before the handler runs."""
    store = office.platform._store
    begins = store.begin_action

    def then(*asked: Any, **how: Any) -> Any:
        begun = begins(*asked, **how)
        happens()
        return begun

    store.begin_action = then  # type: ignore[method-assign]


def test_a_letter_changed_after_the_last_check_is_not_sent(office: Office) -> None:
    waiting = paused(propose_issue(office, 90001, file_notice(office, 90001)))
    office.approve(waiting, "official-3", "deciding_official")
    notices = office.case(90001).notices

    def edited() -> None:
        notices[0] = replace(notices[0], reasons="Your household moved away.")

    after_the_start(office, edited)
    with pytest.raises(NotExecuted):
        office.resume(waiting)
    assert office.case(90001).status == "open" and notices[0].sent_at is None


def test_a_record_changed_after_the_last_check_is_not_released(office: Office) -> None:
    waiting = released(office)
    office.approve(waiting, "privacy-officer-1", "privacy_officer")
    after_the_start(office, lambda: setattr(office.case(90001), "status", "under investigation"))
    with pytest.raises(NotExecuted):
        office.resume(waiting)
    assert office.system.releases == []


def test_a_draft_can_be_taken_back_and_then_cannot_be_issued(office: Office) -> None:
    notice_id = file_notice(office, 90001)
    ids = {"notice_id": notice_id, "claimant_id": "CLM-90001"}
    office.run(90001).act("determination.withdraw_draft", ids, key="withdraw")
    assert office.case(90001).notices[0].withdrawn
    refusal = refused(office, propose_issue(office, 90001, notice_id))
    assert refusal == "fact_missing:notice_is_current"
    assert office.case(90001).status == "open"


def test_a_sent_notice_cannot_be_taken_back(office: Office) -> None:
    waiting = paused(propose_issue(office, 90001, file_notice(office, 90001)))
    office.approve(waiting, "official-3", "deciding_official")
    office.resume(waiting)
    ids = {"notice_id": "NTC-90001-v1", "claimant_id": "CLM-90001"}
    run = office.run(90001)
    refusal = refused(office, lambda: run.act("determination.withdraw_draft", ids, key="undo"))
    assert refusal == "fact_missing:notice_not_sent"
    assert not office.case(90001).notices[0].withdrawn


def test_the_agent_is_not_told_why(office: Office) -> None:
    with pytest.raises(PolicyDenied) as refusal:
        propose_issue(office, 90003, file_notice(office, 90003))()
    assert "match" not in f"{refusal.value} {refusal.value.reason_code}"


def test_the_linter_finds_nothing_that_is_not_explained() -> None:
    folder = Path(__file__).parents[1] / "apps" / "benefits_casework"
    source, declared = lint_paths([folder]), lint_app(build(), source_paths=[folder])
    assert not source.findings and not declared.findings
    assert {waiver.rule for waiver in declared.waivers} == {"CWL206"}


def test_a_notice_that_starts_too_soon_is_refused(office: Office) -> None:
    notice_id = file_notice(office, 90001)
    office.clock.pass_time(days=6)
    refusal = refused(office, propose_issue(office, 90001, notice_id))
    assert refusal == "fact_missing:notice_gives_advance_time"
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
    office.resume(waiting)
    store = office.platform.store
    (entry,) = [e for e in store.events() if e.event_type == "disclosure.recorded"]
    assert entry.payload["purpose"] == "disclosure_routine_use"
    assert entry.retention_class == "disclosure_accounting"
    assert entry.protected_ref is not None
    reader = office.person("privacy-office", "privacy")
    detail = store.protected(entry.protected_ref, reader=reader, reason="access request")
    assert detail["recipient"] == "state-housing-office"
    assert list(detail["what"]) == ["case_status"]
    assert entry in store.events(subject_ref=entry.subject_ref)
    assert "CLM-90001" not in str(entry.payload)


def test_no_release_when_the_recipient_could_not_be_accounted_for(office: Office) -> None:
    office.system.recipients["state-housing-office"] = ("State Housing Office (invented)", "")
    run = office.run(90001, role="records_clerk", purpose="disclosure_routine_use")
    refusal = refused(
        office,
        lambda: run.act(
            "record.release",
            {**CASE, "recipient": "state-housing-office", "fields": ["case_status"]},
            key="release",
        )
    )
    assert refusal == "fact_missing:recipient_address_on_file"
    assert not office.system.releases


def test_an_unknown_recipient_is_refused(office: Office) -> None:
    run = office.run(90001, role="records_clerk", purpose="disclosure_routine_use")
    refusal = refused(
        office,
        lambda: run.act(
            "record.release",
            {**CASE, "recipient": "attacker.example", "fields": ["case_status"]},
            key="release",
        )
    )
    assert refusal == "validation_failed"
    assert not office.system.releases


def test_a_clerk_cannot_empty_the_file_room_one_record_at_a_time(office: Office) -> None:
    for number in range(19):
        waiting = released(office, number)
        office.approve(waiting, "privacy-officer-1", "privacy_officer")
        office.resume(waiting)
    # Two requests wait for the one place that is left. Both get a yes.
    twentieth, too_many = released(office, 19), released(office, 20)
    for waiting in (twentieth, too_many):
        office.approve(waiting, "privacy-officer-1", "privacy_officer")
    office.resume(twentieth)
    assert refused(office, lambda: office.resume(too_many)) == "limit_reached"
    # After that nobody is even asked.
    assert refused(office, lambda: released(office, 21)) == "limit_reached"
    assert len(office.system.releases) == 20


def test_helping_a_caller_shows_the_status_and_nothing_more(office: Office) -> None:
    run = office.run(
        90001, role="contact_agent", purpose="claimant_service",
        capabilities=frozenset({"case.read", "determination.draft"}),
    )
    assert set(run.act("case.read", CASE).output) == {"case_status", "missing_evidence"}
    refusal = refused(office, lambda: run.act("determination.draft", DRAFT, key="draft"))
    assert refusal == "no_matching_rule"
    assert not office.case(90001).notices


# -- the application as a whole ----------------------------------------------------------


def test_nobody_can_run_the_prohibited_termination(office: Office) -> None:
    for role in ("caseworker", "deciding_official", "records_clerk"):
        run = office.run(90001, role=role)
        refusal = refused(office, partial(run.act, "benefit.terminate", CASE, key="stop"))
        assert refusal == "prohibited_autonomy"
    assert office.platform.registry.get("benefit.terminate").handler is None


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


@pytest.mark.parametrize("sample", build().samples, ids=lambda sample: sample.capability)
@pytest.mark.parametrize("fixed", [False, True])
def test_every_sample_is_a_call_that_works(
    sample: Sample, fixed: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from apps.benefits_casework import app
    from apps.benefits_casework.records import sample_system
    from apps.benefits_casework.scenarios import Clock

    clock = Clock()
    if fixed:
        monkeypatch.setattr(app, "sample_system", lambda: sample_system(clock))
        platform = Platform.build(build(), judge=OfflineSystemOne(), clock=clock)
    else:
        platform = Platform.build(build(), judge=OfflineSystemOne())
    run = platform.begin(
        principal=staff(sample.principal.id, *sample.principal.roles,
                        signed_in=clock() if fixed else None),
        workload=WORKLOAD,
        purpose=sample.purpose,
        capabilities=frozenset({sample.capability}),
        subject=str(sample.subject),
    )
    needs_person = sample.capability in ("determination.issue_adverse", "record.release")
    if needs_person:
        paused(lambda: run.act(sample.capability, sample.arguments, key="sample"))
    else:
        assert run.act(sample.capability, sample.arguments, key="sample").action_id


def test_conformance() -> None:
    conformance = pytest.importorskip("causeway.conformance")
    report = conformance.run_conformance(build())
    assert report.ok, report.as_text()


@pytest.mark.parametrize(
    ("attested", "reason"),
    [(True, "insufficient_auth_strength"), (False, "workload_not_attested")],
)
def test_the_letter_waiver_keeps_sign_in_and_attestation(
    office: Office, attested: bool, reason: str
) -> None:
    from causeway.contracts.identity import AuthStrength

    person = office.person("worker", "caseworker")
    if attested:
        person = replace(person, auth_strength=AuthStrength.MULTI_FACTOR)
    run = office.platform.begin(
        principal=person, workload=replace(WORKLOAD, attested=attested), purpose=DECIDE,
        capabilities=frozenset({"evidence.request"}), subject="CLM-90001",
    )
    ask = {**CASE, "items": ["proof_of_income"], "channel": "claimant-mail"}
    assert refused(office, lambda: run.act("evidence.request", ask, key="ask")) == reason
    assert not office.system.done


def test_the_case_says_whether_a_match_was_used(office: Office) -> None:
    waiting = paused(propose_issue(office, 90001, file_notice(office, 90001)))
    item, _, _ = office.platform.store.approval(waiting.approval_id)
    assert any(fact.startswith("no_match_used: True") for fact in item.packet.facts)
    assert not any(fact.startswith("match_") for fact in item.packet.facts)


@pytest.mark.parametrize("wrong", [False, True])
def test_a_timed_out_draft_is_checked(
    office: Office, monkeypatch: pytest.MonkeyPatch, wrong: bool,
) -> None:
    from apps.benefits_casework.records import CaseSystem

    from causeway.errors import OutcomeUnknown

    original = CaseSystem.add_notice

    def lost(system: CaseSystem, **kwargs: Any) -> None:
        notice = original(system, **kwargs)
        if wrong:
            system.cases[notice.case_id].notices[-1] = replace(notice, claimant_id="CLM-90002")
        raise TimeoutError

    monkeypatch.setattr(CaseSystem, "add_notice", lost)
    with pytest.raises(OutcomeUnknown) as caught:
        draft(office)()
    if wrong:
        with pytest.raises(OutcomeUnknown, match="landed"):
            office.platform.guard.reconcile(caught.value.action_id)
    else:
        receipt = office.platform.guard.reconcile(caught.value.action_id)
        assert receipt.verified and receipt.external_ref == receipt.output["notice_id"]
    assert len(office.system.cases[CASE["case_id"]].notices) == 1


@pytest.mark.parametrize("wrong", [None, "recipient", "fields"])
@pytest.mark.parametrize("extra", [(), ("household_size",)])
def test_a_lost_release_checks_its_own_row(
    office: Office, monkeypatch: pytest.MonkeyPatch, wrong: str | None, extra: tuple[str, ...],
) -> None:
    from apps.benefits_casework.records import CaseSystem

    from causeway.errors import OutcomeUnknown

    first = released(office)
    office.approve(first, "privacy-officer-1", "privacy_officer")
    office.resume(first)
    original = CaseSystem.release

    def lost(system: CaseSystem, *args: Any, **kwargs: Any) -> None:
        original(system, *args, **kwargs)
        if wrong == "recipient":
            system.releases[-1] = replace(system.releases[-1], recipient="another office")
        if wrong == "fields":
            system.releases[-1] = replace(system.releases[-1], fields=("household_size",))
        raise TimeoutError

    monkeypatch.setattr(CaseSystem, "release", lost)
    second = released(office, 2, extra=extra)
    office.approve(second, "privacy-officer-1", "privacy_officer")
    with pytest.raises(OutcomeUnknown):
        office.resume(second)
    if wrong:
        with pytest.raises(OutcomeUnknown, match="landed"):
            office.platform.guard.reconcile(second.action_id)
    else:
        assert office.platform.guard.reconcile(second.action_id).verified
        assert office.platform.store.action(second.action_id).released == {"case_status"}
    assert len(office.system.releases) == 2


@pytest.mark.parametrize("wrong", [False, True])
def test_a_lost_letter_checks_its_own_items(
    office: Office, monkeypatch: pytest.MonkeyPatch, wrong: bool,
) -> None:
    from apps.benefits_casework.records import CaseSystem

    from causeway.errors import OutcomeUnknown

    office.case(90001).missing_evidence = ("proof_of_income", "proof_of_address")
    original = CaseSystem.ask_for_evidence
    args = dict(CASE, items=["proof_of_income"], channel="claimant-mail")
    office.run(90001).act("evidence.request", args, key="earlier")

    def lost(
        system: CaseSystem, case: str, items: tuple[str, ...], key: str, claimant: str,
    ) -> None:
        original(system, case, ("proof_of_address",) if wrong else items, key, claimant)
        raise TimeoutError

    monkeypatch.setattr(CaseSystem, "ask_for_evidence", lost)
    with pytest.raises(OutcomeUnknown) as caught:
        office.run(90001).act("evidence.request", args, key="later")
    if wrong:
        with pytest.raises(OutcomeUnknown, match="landed"):
            office.platform.guard.reconcile(caught.value.action_id)
    else:
        assert office.platform.guard.reconcile(caught.value.action_id).verified


def test_withdrawn_draft(store: Any) -> None:
    from apps.benefits_casework.records import sample_system

    from causeway.authority import HmacSigner
    from guard_kit import KEY

    office = sample_system()
    spec = build(office)
    signer = HmacSigner({"sandbox": KEY}, "sandbox")
    draft = next(s for s in spec.samples if s.capability == "determination.draft")
    undo = "determination.withdraw_draft"
    run = Platform.build(spec, store=store, signer=signer).begin(
        principal=draft.principal, purpose=draft.purpose, subject=draft.subject,
        workload=WORKLOAD, capabilities=frozenset({draft.capability, undo}),
    )
    filed = run.act(draft.capability, draft.arguments, key="draft")
    notice = filed.output["notice_id"]
    args = {"notice_id": notice, "claimant_id": draft.subject}
    withdrawn = run.act(undo, args, key="correction")
    assert filed.verified and withdrawn.verified and office.notice(notice).withdrawn
    report = run.report()
    assert report.lines[0].action_id == filed.action_id
    assert "Done, later undone" in report.text()


@pytest.mark.parametrize("action", ["determination.draft", "determination.withdraw_draft"])
def test_bound_claimant(office: Office, action: str) -> None:
    from causeway.contracts.action import CredentialGrant
    from store_helpers import NOW, record

    notice = file_notice(office, 90001)
    args = DRAFT if action == "determination.draft" else {**CASE, "notice_id": notice}
    intent = record("other", capability=action, subject="CLM-90003", arguments=args).intent
    handler = office.platform.registry.get(action).handler
    assert handler
    grant = CredentialGrant("grant", action, frozenset(), None, NOW, idempotency_key="wrong")
    with pytest.raises(NotExecuted, match="claimant"):
        handler(intent, grant)
    assert len(office.case(90001).notices) == 1
    assert not office.case(90001).notices[0].withdrawn


def test_missing_items_only(office: Office) -> None:
    run = office.run(90002)
    ask = dict(case_id="CASE-90002", claimant_id="CLM-90002", channel="claimant-mail",
               items=["proof_of_income"])
    with pytest.raises(NotExecuted):
        run.act("evidence.request", dict(ask, items=["proof_of_income", "proof_of_address"]),
                key="wrong")
    assert not office.system.requests
    for key in ("one", "one", "two", "three"):
        assert run.act("evidence.request", ask, key=key).verified
    with pytest.raises(PolicyDenied):
        run.act("evidence.request", ask, key="four")
    assert office.system.requests == [
        Letter(f"LTR-{i:05d}", "CASE-90002", "CLM-90002", ("proof_of_income",), office.clock())
        for i in (1, 2, 3)
    ]


@pytest.mark.parametrize("change", ["newer", "match"])
def test_new_notice(office: Office, change: str) -> None:
    waiting = paused(propose_issue(office, 90001, file_notice(office, 90001)))
    office.approve(waiting, "official-3", "deciding_official")

    def changed() -> None:
        if change == "newer":
            file_notice(office, 90001, key="later")
        else:
            office.case(90001).match = office.case(90003).match

    after_the_start(office, changed)
    with pytest.raises(NotExecuted):
        office.resume(waiting)
    assert office.case(90001).status == "open"


def test_late_withdrawal(office: Office) -> None:
    waiting = released(office)
    office.approve(waiting, "privacy-officer-1", "privacy_officer")
    after_the_start(office, office.system.routine_uses.clear)
    with pytest.raises(NotExecuted):
        office.resume(waiting)
    assert not office.system.releases


def test_removed_recipient(office: Office) -> None:
    waiting = released(office)
    office.approve(waiting, "privacy-officer-1", "privacy_officer")
    after_the_start(office, office.system.recipients.clear)
    with pytest.raises(NotExecuted):
        office.resume(waiting)
    assert not office.system.releases
    store = office.platform.store
    entry, = [e for e in store.events() if e.event_type == "tool.action_not_executed"]
    assert entry.protected_ref is not None
    reader = office.person("privacy-office", "privacy")
    detail = store.protected(entry.protected_ref, reader=reader, reason="check the refusal")
    assert detail["detail"] == "release: recipient missing: check the directory"


def test_draft_ground(office: Office) -> None:
    from apps.benefits_casework.workflow import CASE_REVIEW

    from causeway.runtime.workflow import WorkflowRunner

    state = WorkflowRunner(CASE_REVIEW).start(
        office.run(90001), initial=dict(CASE, outcome="approve", reason_codes=[])
    )
    assert state.status is RunStatus.COMPLETED
    notice = office.system.current_notice("CASE-90001")
    assert notice and "above the limit" not in notice.text()


@pytest.mark.parametrize("letter", [True, False])
def test_blank_authority(office: Office, letter: bool) -> None:
    if letter:
        run = office.run(90002)
        ask = dict(case_id="CASE-90002", claimant_id="CLM-90002", channel="claimant-mail",
                   items=["proof_of_income"])
        after_the_start(office, lambda: setattr(office.system, "statement_ref", " "))
        with pytest.raises(NotExecuted):
            run.act("evidence.request", ask, key="blank")
    else:
        waiting = released(office)
        office.approve(waiting, "privacy-officer-1", "privacy_officer")
        after_the_start(office, lambda: office.system.routine_uses.update(
            {"state-housing-office": " "}
        ))
        with pytest.raises(NotExecuted):
            office.resume(waiting)
    assert not office.system.requests and not office.system.releases


def missing_notice(office: Office) -> str:
    return file_notice(
        office, 90002, outcome="deny", reason_codes=("evidence_not_provided",),
        reasons="Proof of income did not arrive.",
    )


@pytest.mark.parametrize("gap", ["never asked", "arrived", "other item", "income", "other proof"])
def test_ground(office: Office, gap: str) -> None:
    case = office.case(90001)
    grounds = ("income_over_limit",)
    if gap == "income":
        case.stated_income = "1800.00"
    elif gap == "other proof":
        case.evidence = {"EVD-10002": "Lease"}
    else:
        grounds += ("evidence_not_provided",)
        case.missing_evidence = ("proof_of_income",)
        if gap != "never asked":
            start_review(office, 90001)
            office.clock.pass_time(days=40)
            case.missing_evidence = () if gap == "arrived" else ("proof_of_address",)
    notice = file_notice(office, 90001, reason_codes=grounds)
    assert refused(office, propose_issue(office, 90001, notice)) == (
        "fact_missing:notice_states_reasons"
    )
    assert case.status == "open"


@pytest.mark.parametrize("code", ["not_resident", "household_size_changed"])
def test_unsupported(office: Office, code: str) -> None:
    assert refused(office, draft(office, reason_codes=[code])) == "validation_failed"
    assert not office.case(90001).notices


def test_before_deadline(office: Office) -> None:
    start_review(office, 90002)
    office.clock.pass_time(days=30, microseconds=-1)
    notice = missing_notice(office)
    assert refused(office, propose_issue(office, 90002, notice)) == (
        "fact_missing:notice_states_reasons"
    )


def send_overdue(office: Office) -> None:
    notice = missing_notice(office)
    waiting = paused(propose_issue(office, 90002, notice))
    office.approve(waiting, "official-3", "deciding_official")
    assert office.resume(waiting).verified
    assert office.case(90002).status.startswith("deny decided")
    sent = office.system.notice(notice)
    assert sent and "Evidence we used: LTR-00001 sent on 2026-12-22" in sent.text()


def test_overdue(office: Office) -> None:
    start_review(office, 90002)
    office.clock.pass_time(days=30)
    send_overdue(office)


def test_restart(office: Office) -> None:
    start_review(office, 90002)
    office.clock.pass_time(days=40)
    office.platform.close()
    office.platform = Platform.build(build(office.system), clock=office.clock)
    send_overdue(office)


def test_rounds(office: Office) -> None:
    _, first = start_review(office, 90002)
    assert first.status == RunStatus.COMPLETED and len(office.system.requests) == 1
    office.clock.pass_time(days=40)
    _, second = start_review(office, 90002, letter_request="second-letter")
    assert second.status == RunStatus.COMPLETED
    assert first.data["letter_id"] != second.data["letter_id"]
    assert len(office.system.requests) == 2
    assert "notice_states_reasons" in refused(office, propose_issue(
        office, 90002, missing_notice(office)
    ))


@pytest.mark.parametrize("kind", ["notice", "release"])
def test_write_lock(office: Office, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, RLock

    from apps.benefits_casework.records import CaseSystem

    if kind == "notice":
        waiting = paused(propose_issue(office, 90001, file_notice(office, 90001)))
        office.approve(waiting, "official-3", "deciding_official")
    else:
        waiting = released(office)
        office.approve(waiting, "privacy-officer-1", "privacy_officer")
    blocked = Event()
    lock = RLock()

    class WriteLock:
        def __enter__(self) -> None:
            blocked.set()
            lock.acquire()

        def __exit__(self, *exc: object) -> None:
            lock.release()

    monkeypatch.setattr(CaseSystem, "lock", WriteLock(), raising=False)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with lock:
            attempt = pool.submit(office.resume, waiting)
            assert blocked.wait(2), "the record system never took the write lock"
            if kind == "notice":
                office.case(90001).stated_income = "100.00"
            else:
                office.system.routine_uses.clear()
        with pytest.raises(NotExecuted):
            attempt.result(timeout=5)
    assert not office.system.releases
    assert office.case(90001).status == "open"


def test_first_refusal(office: Office) -> None:
    notice = office.system.notice(missing_notice(office))
    assert notice and "keep your benefit" not in notice.text()
    assert "60 days to appeal" in notice.text()


@pytest.mark.parametrize("outcome", ["reduce", "end"])
def test_keep_benefit(office: Office, outcome: str) -> None:
    notice = office.system.notice(file_notice(office, 90001, outcome=outcome))
    assert notice and "Appeal within 10 days to keep your benefit" in notice.text()


def test_live_notice(office: Office) -> None:
    first = file_notice(office, 90001)
    second = file_notice(office, 90001, key="later")
    ids = {"notice_id": second, "claimant_id": "CLM-90001"}
    assert office.run(90001).act("determination.withdraw_draft", ids, key="undo").verified
    waiting = paused(propose_issue(office, 90001, first))
    office.approve(waiting, "official-3", "deciding_official")
    assert office.resume(waiting).verified


def test_long_history(office: Office) -> None:
    for version in range(1000):
        latest = file_notice(office, 90001, key=f"v{version}")
    assert latest == "NTC-90001-v1000"
    paused(propose_issue(office, 90001, latest))


def test_release_preview(office: Office) -> None:
    waiting = released(office, extra=("monthly_benefit", "household_size"))
    item, _, _ = office.platform.store.approval(waiting.approval_id)
    office.approve(waiting, "privacy-officer-1", "privacy_officer")
    assert office.resume(waiting).verified
    sent, = office.system.releases
    assert set(item.packet.releases) == set(sent.fields)
    assert set(item.packet.preview) - {"recipient", "banner"} == set(sent.fields) == {
        "monthly_benefit", "case_status",
    }


def test_consent_fields(office: Office) -> None:
    run = office.run(90001, role="records_clerk", purpose="disclosure_with_consent")
    ask = dict(CASE, recipient="legal-aid-clinic", fields=["household_size"])
    waiting = paused(lambda: run.act("record.release", ask, key="consent"))
    item, _, _ = office.platform.store.approval(waiting.approval_id)
    office.approve(waiting, "privacy-officer-1", "privacy_officer")
    assert office.resume(waiting).verified
    sent, = office.system.releases
    assert set(item.packet.releases) == set(sent.fields)
    assert set(item.packet.preview) - {"recipient", "banner"} == set(sent.fields) == {
        "household_size",
    }


def test_empty_bureau(office: Office) -> None:
    from apps.benefits_casework.records import CaseSystem

    class Empty(CaseSystem):
        def __len__(self) -> int:
            return len(self.cases)

    system = Empty(office.clock)
    provider = build(system).fact_providers[0]
    assert provider.answers["notice_not_sent"].__self__._system is system


def test_contact(office: Office) -> None:
    import tomllib

    from apps import benefits_casework

    run = office.run(90002, role="contact_agent", purpose="claimant_service")
    ask = dict(case_id="CASE-90002", claimant_id="CLM-90002")
    assert set(run.act("case.read", ask).output) == {"case_status", "missing_evidence"}
    path = Path(benefits_casework.__file__).with_name("intake.toml")
    with path.open("rb") as file:
        read = next(c for c in tomllib.load(file)["capabilities"] if c["id"] == "case.read")
    assert "A contact agent gets the status and missing evidence" in read["does"]


def test_foreign_fact(office: Office) -> None:
    from causeway.contracts.facts import FactRequest

    request = FactRequest("not_a_question", "tenant", "worker", "case.read", DECIDE,
                          office.clock(), subject=CASE["claimant_id"], resource=CASE["case_id"])
    for provider in build(office.system).fact_providers:
        assert provider.fetch(request) is None


def test_next_letter(office: Office) -> None:
    start_review(office, 90002)
    office.clock.pass_time(days=30)
    old = missing_notice(office)
    start_review(office, 90002, letter_request="second-letter")
    office.clock.pass_time(days=30)
    assert "notice_states_reasons" in refused(office, propose_issue(office, 90002, old))
    assert office.case(90002).status == "open"


@pytest.mark.parametrize("action", ["letter", "draft", "withdraw", "issue", "release"])
def test_lapsed_file(office: Office, action: str) -> None:
    if action == "letter":
        ask = dict(case_id="CASE-90002", claimant_id="CLM-90002", channel="claimant-mail",
                   items=["proof_of_income"])
        attempt = partial(office.run(90002).act, "evidence.request", ask, key="request")
    elif action == "draft":
        attempt = draft(office)
    elif action == "withdraw":
        ids = dict(notice_id=file_notice(office, 90001), claimant_id="CLM-90001")
        attempt = partial(office.run(90001).act, "determination.withdraw_draft", ids, key="undo")
    else:
        if action == "issue":
            waiting = paused(propose_issue(office, 90001, file_notice(office, 90001)))
            office.approve(waiting, "official-3", "deciding_official")
        else:
            waiting = released(office)
            office.approve(waiting, "privacy-officer-1", "privacy_officer")
        attempt = partial(office.resume, waiting)
    after_the_start(office, lambda: lapsed_assessment(office))
    before = dict(office.system.done)
    with pytest.raises(NotExecuted, match="the action did not run"):
        attempt()
    store = office.platform.store
    entry, = [e for e in store.events() if e.event_type == "tool.action_not_executed"]
    assert entry.protected_ref is not None
    reader = office.person("operator", "operator")
    detail = store.protected(entry.protected_ref, reader=reader, reason="check the refusal")
    assert detail["detail"] == "AI file: missing or expired: renew the assessment"
    assert office.system.done == before
    assert not office.system.requests and not office.system.releases
    assert office.case(90001).status == "open"


def test_no_verifier(office: Office) -> None:
    office.system.tell_claimant_of_match("CASE-90003")
    office.system.verify_match("CASE-90003", by=" ", ref="REF-123")
    office.clock.pass_time(days=31)
    notice = file_notice(office, 90003)
    assert "match_independently_verified" in refused(office, propose_issue(office, 90003, notice))


def test_blank_directory(office: Office) -> None:
    office.system.recipients["state-housing-office"] = ("Housing", " ")
    assert "recipient_address_on_file" in refused(office, lambda: released(office))


def test_fixture_year() -> None:
    from datetime import UTC, datetime

    from apps.benefits_casework.scenarios import Clock

    office = Office(clock=Clock(datetime(2029, 12, 31, tzinfo=UTC)))
    assert office.system.authorized(office.clock())
    office.clock.pass_time(days=365)
    assert not office.system.authorized(office.clock())


@pytest.mark.parametrize("outcome", ["reduce", "end"])
def test_no_benefit(office: Office, outcome: str) -> None:
    start_review(office, 90002)
    office.clock.pass_time(days=31)
    with pytest.raises(NotExecuted, match="notice: no current benefit: check the outcome"):
        file_notice(office, 90002, outcome=outcome, reason_codes=("evidence_not_provided",))
    assert not office.case(90002).notices


def test_benefit_ended(office: Office) -> None:
    waiting = paused(propose_issue(office, 90001, file_notice(office, 90001)))
    office.approve(waiting, "official-3", "deciding_official")
    after_the_start(office, lambda: setattr(office.case(90001), "monthly_benefit", "0"))
    with pytest.raises(NotExecuted):
        office.resume(waiting)
    assert office.case(90001).status == "open"


def test_letter_retry(office: Office) -> None:
    case = office.case(90002)
    send = office.system.ask_for_evidence
    items = case.missing_evidence
    ref = send(case.id, items, "one", case.claimant_id)
    office.clock.pass_time(days=31)
    assert send(case.id, items, "one", case.claimant_id) == ref
    with pytest.raises(NotExecuted, match="letter: key already used: repeat the same request"):
        send(case.id, items, "one", "CLM-90001")
    assert len(office.system.requests) == 1
    send_overdue(office)


def test_changed_income(office: Office) -> None:
    from apps.benefits_casework.workflow import CASE_REVIEW

    from causeway.runtime.workflow import WorkflowRunner

    run, state = start_review(office, 90001)
    office.approve(state, "official-3", "deciding_official")
    after_the_start(office, lambda: setattr(office.case(90001), "stated_income", "3500.00"))
    assert WorkflowRunner(CASE_REVIEW).resume(run).status is RunStatus.FAILED
    assert office.case(90001).status == "open"


@pytest.mark.parametrize("number", [90001, 90002])
def test_case_crash(store, monkeypatch, number):
    from apps.benefits_casework.workflow import CASE_REVIEW

    from case_crash import crash_after, on_store
    from causeway.runtime.workflow import WorkflowRunner

    office = on_store(monkeypatch, store, Office)

    runner = WorkflowRunner(CASE_REVIEW)

    def journey():
        run, state = start_review(office, number)
        if state.status is RunStatus.WAITING:
            office.approve(state, "official-3", "deciding_official")
            state = runner.resume(run)
        return state

    if number == 90002:
        state = crash_after(monkeypatch, runner, journey, ("evidence.request",))
        (letter,) = office.system.requests
        assert state.data["letter_id"] == letter.id
    else:
        state = crash_after(monkeypatch, runner, journey,
                            ("determination.draft", "determination.issue_adverse"))
        (notice,) = office.case(number).notices
        assert notice.sent_at and state.data["mail_ref"] == f"MAIL-{notice.id}"

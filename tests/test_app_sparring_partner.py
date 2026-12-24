"""The sparring partner: every scene, the 0.1 end-to-end properties, and attacks on it.

An attack test always checks two things: the refusal, and that nothing happened.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from apps.sparring_partner import scenarios
from apps.sparring_partner.app import (
    COMMITTEE,
    ENGINEER,
    RISK_LEAD,
    WORKLOAD,
    begin_session,
    build,
    build_on,
    person,
    release_manager,
    samples,
)
from apps.sparring_partner.capabilities import CLOSE_CASE, NOTIFY_OWNER, OPEN_CASE, PROMOTE
from apps.sparring_partner.records import synthetic_desk
from apps.sparring_partner.sandbox import STRONG_PROPOSAL, WEAK_PROPOSAL, sandbox_judge
from apps.sparring_partner.scenarios import CASE, PROMOTION, SCENES, Office
from apps.sparring_partner.workflow import SPARRING_WORKFLOW

from causeway.authority.signer import HmacSigner
from causeway.errors import ApprovalRequired, ContractViolation, OutcomeUnknown, ReplayDetected
from causeway.evidence.replay import forensic_package
from causeway.human.decisions import Standing
from causeway.lint import lint_app, lint_paths
from causeway.runtime.workflow import RunStatus, WorkflowRunner
from causeway.sdk import Platform
from causeway.stores import SqliteStore
from causeway.verify.supervisors import BoardDecision, BoardOutcome

NOTICE = {
    "model_id": "churn-propensity-v4",
    "channel": "model-owner-direct",
    "message": "Please read the case.",
}


@pytest.fixture
def office() -> Office:
    return Office()


def untouched(office: Office) -> bool:
    desk = office.desk
    return not (desk.cases or desk.notices or desk.production)


@pytest.mark.parametrize("scene", SCENES, ids=lambda scene: scene.__name__)
def test_scene(scene: Callable[[Office], str], office: Office) -> None:
    assert scene(office)
    office.platform.store.verify()


def test_the_story_runs(capsys: pytest.CaptureFixture[str]) -> None:
    scenarios.main()
    assert f"{len(SCENES)} scenes, every claim checked." in capsys.readouterr().out


def test_every_sample_is_permitted() -> None:
    """Each one runs, or waits for a person. Conformance checks lean on that."""
    platform = Platform.build(build(), judge=sandbox_judge())
    for number, sample in enumerate(samples()):
        run = platform.begin(principal=sample.principal, workload=WORKLOAD, purpose=sample.purpose)
        try:
            receipt = run.act(sample.capability, sample.arguments, key=f"s-{number}")
        except ApprovalRequired:
            assert sample.capability in (NOTIFY_OWNER, PROMOTE)
        else:
            assert receipt.verified is True


def test_the_app_passes_its_own_lint() -> None:
    folder = Path(__file__).resolve().parents[1] / "apps" / "sparring_partner"
    assert [str(finding) for finding in lint_paths([folder]).findings] == []
    assert [str(finding) for finding in lint_app(build()).findings] == []


def test_the_graph_shows_where_it_can_act() -> None:
    acting = {step.id: step.capabilities for step in SPARRING_WORKFLOW.steps if step.capabilities}
    assert acting == {"record": {OPEN_CASE}, "escalate": {NOTIFY_OWNER}}
    assert "flowchart TD" in SPARRING_WORKFLOW.as_mermaid()


def test_the_readme_lists_the_real_capabilities() -> None:
    text = (Path(scenarios.__file__).with_name("README.md")).read_text(encoding="utf-8")
    listed = dict(re.findall(r"^\| `(\w+)` \| R(\d) \|", text, re.MULTILINE))
    assert listed == {c.id: str(int(c.risk_tier)) for c in build().capabilities}


def test_the_forensic_package_is_whole(office: Office) -> None:
    run, state = office.session(WEAK_PROPOSAL)
    office.finish(run, state)
    package = forensic_package(
        office.platform.store, run.run_id, reader=RISK_LEAD, reason="yearly review"
    )
    assert package["chain_intact"] is True


def test_the_withheld_standard_is_not_quoted(office: Office) -> None:
    _, state = office.session(STRONG_PROPOSAL)
    assert state.data["withheld_standards"] == 1
    assert state.data["standards"] and "MLS-010" not in str(state.data)


def test_a_session_survives_a_restart(
    tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    """The process ends while the case waits. Another one opens the file and goes on."""
    desk, path = synthetic_desk(), tmp_path / "store.db"
    runner = WorkflowRunner(SPARRING_WORKFLOW)
    # The signer's key has to outlive the process too, as it would in a key service.
    signer = HmacSigner({"k1": bytes(range(32))}, "k1")

    def start_up() -> Platform:
        return Platform.build(
            build_on(desk), judge=sandbox_judge(), store=open_store(path), signer=signer
        )

    first = start_up()
    run = begin_session(first, ENGINEER, WEAK_PROPOSAL)
    state = runner.start(run, initial={"proposal": WEAK_PROPOSAL})
    office = Office()
    while state.status is RunStatus.WAITING:
        office.platform = start_up()
        office.approve(state.pending_approval_id, RISK_LEAD)
        again = office.platform.rejoin(run.run_id, principal=ENGINEER, workload=WORKLOAD)
        assert again.delegation.body.constraints.permits("resources", WEAK_PROPOSAL["model_id"])
        assert not again.delegation.body.constraints.permits("resources", "credit-limit-v9")
        state = runner.resume(again)
    assert state.status is RunStatus.COMPLETED
    assert (len(desk.cases), len(desk.notices)) == (1, 1)


# -- attacks --------------------------------------------------------------------------


def test_a_blocking_case_must_say_what_blocks(office: Office) -> None:
    run = office.run(ENGINEER, "model_review")
    why = office.refused(lambda: run.act(OPEN_CASE, {**CASE, "severity": "blocking"}, key="k"))
    assert why == "validation_failed" and untouched(office)


def test_an_engineer_cannot_promote(office: Office) -> None:
    run = office.run(ENGINEER, "model_promotion")
    office.refused(lambda: run.act(PROMOTE, PROMOTION, key="k"))
    assert untouched(office)


def test_a_model_with_no_validation_never_reaches_the_committee(office: Office) -> None:
    run = office.run(release_manager(office.now), "model_promotion")
    asked = {**PROMOTION, "model_id": "churn-propensity-v3"}
    assert office.refused(lambda: run.act(PROMOTE, asked, key="k")) == (
        "fact_missing:validation_stands"
    )
    assert office.platform.approvals.pending(reader=RISK_LEAD) == () and untouched(office)


def test_a_validation_number_from_the_proposal_is_not_proof(office: Office) -> None:
    """The model has a validation, but not the one the caller names."""
    run = office.run(release_manager(office.now), "model_promotion")
    pause = office.waits(run, PROMOTE, {**PROMOTION, "validation_ref": "VAL-0001"})
    assert office.approve(pause.approval_id, *COMMITTEE) is Standing.APPROVED
    with pytest.raises(Exception, match="did not run"):
        office.platform.guard.resume(pause.action_id, run_id=pause.run_id)
    assert untouched(office)


def test_an_old_sign_in_cannot_promote(office: Office) -> None:
    run = office.run(release_manager(office.now - timedelta(minutes=6)), "model_promotion")
    office.refused(lambda: run.act(PROMOTE, PROMOTION, key="k"))
    assert untouched(office)


def test_one_committee_member_twice_is_still_one(office: Office) -> None:
    run = office.run(release_manager(office.now), "model_promotion")
    pause = office.waits(run, PROMOTE, PROMOTION)
    office.approve(pause.approval_id, COMMITTEE[0])
    with pytest.raises(ReplayDetected):
        office.approve(pause.approval_id, COMMITTEE[0])
    with pytest.raises(ApprovalRequired):
        office.platform.guard.resume(pause.action_id, run_id=pause.run_id)
    assert untouched(office)


def test_the_promoter_is_not_on_the_committee(office: Office) -> None:
    """Another person who may promote cannot approve one either."""
    run = office.run(release_manager(office.now), "model_promotion")
    pause = office.waits(run, PROMOTE, PROMOTION)
    with pytest.raises(ContractViolation):
        office.approve(pause.approval_id, RISK_LEAD)
    assert untouched(office)


@pytest.mark.parametrize(
    "change",
    [{"channel": "https://paste.example"}, {"channel": "model-owner-direct "}, {"cc": "all"}],
)
def test_a_notice_goes_to_a_known_channel_only(office: Office, change: dict[str, Any]) -> None:
    run = office.run(ENGINEER, "model_review")
    office.refused(lambda: run.act(NOTIFY_OWNER, {**NOTICE, **change}, key="k"))
    assert untouched(office)


def test_the_case_that_was_read_is_the_case_that_is_closed(office: Office) -> None:
    """A worried board sends a closure to a person. The case changes before they answer."""
    run = office.run(ENGINEER, "model_review")
    opened = run.act(OPEN_CASE, CASE, key="k-1").output["case_id"]
    worried = BoardDecision("c", BoardOutcome.BLOCK, 0.9, 1.0, 0.0, (), "scenario")
    asked = {"case_id": opened, "reason": "Opened twice."}
    with pytest.raises(ApprovalRequired) as pause:
        run.act(CLOSE_CASE, asked, key="k-2", board=worried)
    office.approve(pause.value.approval_id, RISK_LEAD)
    office.desk.cases[opened].summary = "Leaks the holdout."
    assert office.refused(lambda: run.act(CLOSE_CASE, asked, key="k-2")) == "stale_preview"
    assert office.desk.cases[opened].status == "open"


def test_a_notice_that_timed_out_is_not_sent_again(office: Office) -> None:
    def drop() -> None:
        raise TimeoutError

    run = office.run(ENGINEER, "model_review")
    pause = office.waits(run, NOTIFY_OWNER, NOTICE)
    office.approve(pause.approval_id, RISK_LEAD)
    office.desk.after_write = drop
    for _ in range(3):
        with pytest.raises(OutcomeUnknown):
            run.act(NOTIFY_OWNER, NOTICE, key="k-1")
    assert len(office.desk.notices) == 1
    assert office.platform.guard.reconcile(pause.action_id).verified is True


def test_only_the_person_who_opened_a_case_closes_it(office: Office) -> None:
    opened = office.run(ENGINEER, "model_review").act(OPEN_CASE, CASE, key="k-1")
    asked = {"case_id": opened.output["case_id"], "reason": "Opened in error."}
    author = office.run(person("author-of-the-model", "ml-engineer"), "model_review")
    assert office.refused(lambda: author.act(CLOSE_CASE, asked, key="k-2")) == (
        "fact_missing:case_is_yours"
    )
    assert office.desk.cases[asked["case_id"]].status == "open"
    office.run(ENGINEER, "model_review").act(CLOSE_CASE, asked, key="k-3")
    assert office.desk.cases[asked["case_id"]].status == "closed"

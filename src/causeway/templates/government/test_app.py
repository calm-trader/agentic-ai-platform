"""The promises this app makes, each one tried. Run with ``pytest starter_app``."""

from __future__ import annotations

from datetime import UTC, datetime

from causeway.adapters.tools import dispatch, resume
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import WorkloadIdentity
from causeway.sdk.platform import Platform
from causeway.sdk.run import AgentRun

from .app import PURPOSE, build, staff
from .facts import Agency

LETTER = {"claimant_id": "CL-1001", "channel": "portal", "body": "Please call us."}


def start(agency: Agency, claimant: str = "CL-1001") -> AgentRun:
    """A run for one caseworker, about one claimant."""
    return Platform.build(build(agency)).begin(
        principal=staff("caseworker-1", "caseworker"),
        workload=WorkloadIdentity("starter-app", "1", "test", attested=True),
        purpose=PURPOSE,
        subject=claimant,
    )


def approve(run: AgentRun) -> None:
    """A second person reads the waiting letter and agrees."""
    approvals = run.platform.approvals
    (item,) = approvals.pending()
    approvals.vote(
        approval_id=item.approval_id,
        approver=staff("supervisor-1", "casework_supervisor"),
        outcome=DecisionOutcome.APPROVED,
        packet_digest=item.packet_digest,
        now=datetime.now(UTC),
    )


def test_the_agent_writes_a_letter_it_cannot_read() -> None:
    agency = Agency()
    run = start(agency)
    seen = dispatch(run, "case_read", {"claimant_id": "CL-1001"}, "call-1")
    assert "income" not in str(seen)
    assert seen["output"]["missing"].startswith("[PRIVACY_ACT_RECORD:")
    body = f"Please send us: {seen['output']['missing']}."
    waiting = dispatch(run, "claimant_send_letter", LETTER | {"body": body}, "call-2")
    assert waiting["status"] == "needs_approval" and not agency.sent
    approve(run)
    assert resume(run, waiting["action_id"])["status"] == "done"
    assert list(agency.sent.values()) == ["Please send us: Proof of income."]


def test_a_letter_is_sent_once() -> None:
    agency = Agency()
    run = start(agency)
    dispatch(run, "claimant_send_letter", LETTER, "call-1")
    approve(run)
    assert dispatch(run, "claimant_send_letter", LETTER, "call-1")["status"] == "done"
    assert dispatch(run, "claimant_send_letter", LETTER, "call-1")["code"] == "duplicate"
    assert len(agency.sent) == 1


def test_a_caseworker_without_the_case_is_refused() -> None:
    result = dispatch(start(Agency(), "CL-1002"), "case_read", {"claimant_id": "CL-1002"}, "call-1")
    assert result["status"] == "refused" and "output" not in result


def test_a_run_about_one_claimant_cannot_reach_another() -> None:
    result = dispatch(start(Agency()), "case_read", {"claimant_id": "CL-1002"}, "call-1")
    assert result["status"] == "refused"


def test_no_letter_goes_where_the_claimant_does_not_want_it() -> None:
    agency = Agency()
    agency.claimants["CL-1001"].accepts = frozenset()
    assert dispatch(start(agency), "claimant_send_letter", LETTER, "call-1")["status"] == "refused"
    assert not agency.sent

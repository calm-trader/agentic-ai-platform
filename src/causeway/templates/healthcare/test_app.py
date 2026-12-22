"""The promises this app makes, each one tried. Run with ``pytest starter_app``."""

from __future__ import annotations

from datetime import UTC, datetime

from causeway.adapters.tools import dispatch, resume
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import WorkloadIdentity
from causeway.sdk.platform import Platform
from causeway.sdk.run import AgentRun

from .app import PURPOSE, build, staff
from .facts import Clinic

MESSAGE = {"patient_id": "PT-1001", "channel": "portal", "body": "See you soon."}


def start(clinic: Clinic, patient: str = "PT-1001") -> AgentRun:
    """A run for one nurse, about one patient."""
    return Platform.build(build(clinic)).begin(
        principal=staff("nurse-1", "nurse"),
        workload=WorkloadIdentity("starter-app", "1", "test"),
        purpose=PURPOSE,
        subject=patient,
    )


def approve(run: AgentRun) -> None:
    """A second person reads the waiting message and agrees."""
    approvals = run.platform.approvals
    (item,) = approvals.pending()
    approvals.vote(
        approval_id=item.approval_id,
        approver=staff("nurse-2", "charge_nurse"),
        outcome=DecisionOutcome.APPROVED,
        packet_digest=item.packet_digest,
        now=datetime.now(UTC),
    )


def test_the_agent_writes_a_message_it_cannot_read() -> None:
    clinic = Clinic()
    run = start(clinic)
    seen = dispatch(run, "visit_read", {"patient_id": "PT-1001"}, "call-1")
    assert "March" not in str(seen) and seen["output"]["next_visit"].startswith("[PHI:")
    body = f"Your visit is on {seen['output']['next_visit']}."
    waiting = dispatch(run, "patient_send_message", MESSAGE | {"body": body}, "call-2")
    assert waiting["status"] == "needs_approval" and not clinic.sent
    approve(run)
    assert resume(run, waiting["action_id"])["status"] == "done"
    assert list(clinic.sent.values()) == ["Your visit is on 12 March, 09:30."]


def test_a_message_is_sent_once() -> None:
    clinic = Clinic()
    run = start(clinic)
    dispatch(run, "patient_send_message", MESSAGE, "call-1")
    approve(run)
    assert dispatch(run, "patient_send_message", MESSAGE, "call-1")["status"] == "done"
    assert dispatch(run, "patient_send_message", MESSAGE, "call-1")["code"] == "duplicate"
    assert len(clinic.sent) == 1


def test_a_nurse_who_does_not_treat_the_patient_is_refused() -> None:
    result = dispatch(start(Clinic(), "PT-1002"), "visit_read", {"patient_id": "PT-1002"}, "call-1")
    assert result["status"] == "refused" and "output" not in result


def test_a_run_about_one_patient_cannot_reach_another() -> None:
    result = dispatch(start(Clinic()), "visit_read", {"patient_id": "PT-1002"}, "call-1")
    assert result["status"] == "refused"


def test_no_message_goes_where_the_patient_does_not_want_it() -> None:
    clinic = Clinic()
    clinic.patients["PT-1001"].accepts = frozenset()
    assert dispatch(start(clinic), "patient_send_message", MESSAGE, "call-1")["status"] == "refused"
    assert not clinic.sent

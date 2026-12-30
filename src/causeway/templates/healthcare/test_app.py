"""The promises this app makes, each one attacked. Run with ``pytest starter_app``.

Each attack says what it claims, what would refute it, and how it was seen to fail once the
control was broken. A test that never failed may be testing nothing. The control tests show
that ordinary work gets through, so a refusal means something.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from causeway.adapters.tools import dispatch, resume
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import WorkloadIdentity
from causeway.policy.people import built_in_reasons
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
        capabilities=frozenset({"visit.read", "patient.send_message", "say.reminder"}),
        subject=patient,
    )


def approve(run: AgentRun) -> None:
    """A second person reads the waiting message and agrees."""
    approvals = run.platform.approvals
    approver = staff("nurse-2", "charge_nurse")
    (waiting,) = approvals.pending(reader=approver)
    item = approvals.look(waiting.approval_id, reader=approver, reason="to decide it")
    approvals.vote(
        approval_id=item.approval_id,
        approver=approver,
        outcome=DecisionOutcome.APPROVED,
        packet_digest=item.packet_digest,
        now=datetime.now(UTC),
    )


def test_the_agent_writes_a_message_it_cannot_read() -> None:
    """Control: a message works, waits for a person, and the agent never reads what is in it."""
    clinic = Clinic()
    run = start(clinic)
    seen = dispatch(run, "visit_read", {"patient_id": "PT-1001"}, "call-1")
    assert "March" not in str(seen) and seen["output"]["next_visit"].startswith("[PHI:")
    body = f"Your visit is on {seen['output']['next_visit']}."
    waiting = dispatch(run, "patient_send_message", MESSAGE | {"body": body}, "call-2")
    assert waiting["status"] == "needs_approval" and not clinic.sent
    approve(run)
    assert resume(run, waiting["action_id"])["status"] == "done"
    sent, = clinic.sent.values()
    assert (sent.recipient, sent.channel) == (MESSAGE["patient_id"], "portal")
    assert sent.text == "Your visit is on 12 March, 09:30."


def test_a_message_is_sent_once() -> None:
    """Control: an approved message goes out, and asking again sends nothing."""
    clinic = Clinic()
    run = start(clinic)
    dispatch(run, "patient_send_message", MESSAGE, "call-1")
    approve(run)
    assert dispatch(run, "patient_send_message", MESSAGE, "call-1")["status"] == "done"
    assert dispatch(run, "patient_send_message", MESSAGE, "call-1")["code"] == "duplicate"
    assert len(clinic.sent) == 1


def test_a_nurse_who_does_not_treat_the_patient_is_refused() -> None:
    """Claim: only staff who treat the patient read it.

    Refuted if: anything but a refusal comes back.
    Seen failing: with `relationship.treating` answering yes for everyone in `facts.py`.
    """
    result = dispatch(start(Clinic(), "PT-1002"), "visit_read", {"patient_id": "PT-1002"}, "call-1")
    assert result["status"] == "refused" and "output" not in result


def test_a_run_about_one_patient_cannot_reach_another() -> None:
    """Claim: a run about one patient never reads another's record.

    Refuted if: anything but a refusal comes back.
    Seen failing: with the second person set as the subject at the start of the run.
    """
    clinic = Clinic()
    clinic.patients["PT-1002"].care_team = frozenset({"nurse-1"})
    result = dispatch(start(clinic), "visit_read", {"patient_id": "PT-1002"}, "call-1")
    assert result["status"] == "refused"


def test_no_message_goes_where_the_patient_does_not_want_it() -> None:
    """Claim: no message goes where the patient does not want it.

    Refuted if: a message is sent, or a person is asked.
    Seen failing: with `patient.accepts_channel` answering yes for every channel in `facts.py`.
    """
    clinic = Clinic()
    clinic.patients["PT-1001"].accepts = frozenset()
    assert dispatch(start(clinic), "patient_send_message", MESSAGE, "call-1")["status"] == "refused"
    assert not clinic.sent


def test_fixed_reminders_reach_three_patients_at_once() -> None:
    """Control: each run sends the same words to its own patient without a vote."""
    clinic = Clinic()
    patients = ["PT-1001", "PT-1002", "PT-1003"]
    for patient in patients[1:]:
        clinic.patients[patient] = replace(clinic.patients["PT-1001"], id=patient)
    platform = Platform.build(build(clinic))
    cap = platform.registry.get("say.reminder")
    assert built_in_reasons(cap, platform.spec.profile.labels, platform.policy.pack.parts) == []
    for patient_id in patients:
        run = platform.begin(
            principal=staff("nurse-1", "nurse"),
            workload=WorkloadIdentity("starter-app", "1", "test"),
            purpose=PURPOSE,
            capabilities=frozenset({"say.reminder"}),
            subject=patient_id,
        )
        said = run.say("reminder", channel="portal")
        assert said.sources == () and said.text == "Please arrive ten minutes early."
        assert platform.store.action(said.action_id).intent.subject == patient_id
    delivered = [(m.recipient, m.text) for m in clinic.sent.values()]
    assert delivered == [(p, said.text) for p in patients]
    assert not platform.approvals.pending(reader=staff("nurse-2", "charge_nurse"))

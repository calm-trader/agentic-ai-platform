"""The promises this app makes, each one attacked. Run with ``pytest starter_app``.

Each attack says what it claims, what would refute it, and how it was seen to fail once the
control was broken. A test that never failed may be testing nothing. The control tests show
that ordinary work gets through, so a refusal means something.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from causeway.adapters.tools import dispatch, resume
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import WorkloadIdentity
from causeway.policy.people import built_in_reasons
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
        capabilities=frozenset({"case.read", "claimant.send_letter", "say.letter_sent"}),
        subject=claimant,
    )


def approve(run: AgentRun) -> None:
    """A second person reads the waiting letter and agrees."""
    approvals = run.platform.approvals
    approver = staff("supervisor-1", "casework_supervisor")
    (waiting,) = approvals.pending(reader=approver)
    item = approvals.look(waiting.approval_id, reader=approver, reason="to decide it")
    approvals.vote(
        approval_id=item.approval_id,
        approver=approver,
        outcome=DecisionOutcome.APPROVED,
        packet_digest=item.packet_digest,
        now=datetime.now(UTC),
    )


def test_the_agent_writes_a_letter_it_cannot_read() -> None:
    """Control: a letter works, waits for a person, and the agent never reads what is in it."""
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
    sent, = agency.sent.values()
    assert (sent.recipient, sent.channel) == (LETTER["claimant_id"], "portal")
    assert sent.text == "Please send us: Proof of income."


def test_a_letter_is_sent_once() -> None:
    """Control: an approved letter goes out, and asking again sends nothing."""
    agency = Agency()
    run = start(agency)
    dispatch(run, "claimant_send_letter", LETTER, "call-1")
    approve(run)
    assert dispatch(run, "claimant_send_letter", LETTER, "call-1")["status"] == "done"
    assert dispatch(run, "claimant_send_letter", LETTER, "call-1")["code"] == "duplicate"
    assert len(agency.sent) == 1


def test_a_caseworker_without_the_case_is_refused() -> None:
    """Claim: only staff who have the case read it.

    Refuted if: anything but a refusal comes back.
    Seen failing: with `case.assigned` answering yes for everyone in `facts.py`.
    """
    result = dispatch(start(Agency(), "CL-1002"), "case_read", {"claimant_id": "CL-1002"}, "call-1")
    assert result["status"] == "refused" and "output" not in result


def test_a_run_about_one_claimant_cannot_reach_another() -> None:
    """Claim: a run about one claimant never reads another's record.

    Refuted if: anything but a refusal comes back.
    Seen failing: with the second person set as the subject at the start of the run.
    """
    agency = Agency()
    agency.claimants["CL-1002"].assigned = frozenset({"caseworker-1"})
    result = dispatch(start(agency), "case_read", {"claimant_id": "CL-1002"}, "call-1")
    assert result["status"] == "refused"


def test_no_letter_goes_where_the_claimant_does_not_want_it() -> None:
    """Claim: no letter goes where the claimant does not want it.

    Refuted if: a letter is sent, or a person is asked.
    Seen failing: with `claimant.accepts_channel` answering yes for every channel in `facts.py`.
    """
    agency = Agency()
    agency.claimants["CL-1001"].accepts = frozenset()
    assert dispatch(start(agency), "claimant_send_letter", LETTER, "call-1")["status"] == "refused"
    assert not agency.sent


def test_an_approval_of_this_ai_use_that_has_ended_stops_letters() -> None:
    """Claim: an agent changes nothing when the agency's approval of this AI use has ended.

    Refuted if: a letter is sent, or a person is asked.
    Seen failing: with `ai_use_authorized` answering yes without looking at the end date.
    """
    agency = Agency()
    agency.ai_uses["AI-001"].approved_until = datetime.now(UTC).date() - timedelta(days=1)
    run = start(agency)
    assert dispatch(run, "claimant_send_letter", LETTER, "call-1")["status"] == "refused"
    del agency.ai_uses["AI-001"]
    assert dispatch(run, "claimant_send_letter", LETTER, "call-2")["status"] == "refused"
    assert not agency.sent and not run.platform.approvals.pending(
        reader=staff("supervisor-1", "casework_supervisor")
    )


def test_a_verified_letter_can_be_confirmed_at_once() -> None:
    """Control: the supervisor approves the letter once. Its confirmation needs no vote."""
    run = start(Agency())
    platform = run.platform
    waiting = dispatch(run, "claimant_send_letter", LETTER, "call-1")
    approve(run)
    action = waiting["action_id"]
    assert resume(run, action)["status"] == "done"
    cap = platform.registry.get("say.letter_sent")
    assert built_in_reasons(cap, platform.spec.profile.labels, platform.policy.pack.parts) == []
    assert run.say("letter_sent", action=action).text == "We sent your letter."
    assert not platform.approvals.pending(reader=staff("supervisor-1", "casework_supervisor"))

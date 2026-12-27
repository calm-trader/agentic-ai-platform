"""A short story in ten scenes. Run it with ``python -m apps.patient_access.scenarios``.

Each scene tries something, says what happened, and checks its own claim. If a control
stopped working, the story would stop with an error and not with a friendlier ending.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from causeway.contracts.action import ExecutionReceipt
from causeway.contracts.delegation import BreakGlass
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import Principal
from causeway.contracts.judgment import SystemOne
from causeway.errors import ApprovalRequired, AttenuationViolation, PolicyDenied
from causeway.runtime.workflow import RunState, RunStatus, WorkflowRunner
from causeway.sdk import AgentRun, Platform

from .app import (
    COORDINATOR,
    FRONT_DESK,
    OUTSIDE_PHYSICIAN,
    PHYSICIAN,
    PRIVACY_OFFICER,
    RELEASE_ARGUMENTS,
    RELEASE_DESK,
    WORKLOAD,
    build_on,
)
from .capabilities import CHANGE_ORDER, READ_CHART, READ_PART2, REFILL, SEND_MESSAGE
from .records import ClinicRecords, synthetic_records
from .workflow import RELEASE_WORKFLOW


def need(claim: bool, what: str) -> None:
    """Check a claim. Unlike ``assert``, this also runs under ``python -O``."""
    if not claim:
        raise AssertionError(what)


@dataclass(slots=True)
class Clinic:
    """A platform, its records, and a clock the story can move."""

    records: ClinicRecords = field(default_factory=synthetic_records)
    now: datetime = field(default_factory=lambda: datetime.now(UTC))
    judge: SystemOne | None = None
    """A judgment model. Left out, the offline stand-in answers, and it spots little."""
    platform: Platform = field(init=False)

    def __post_init__(self) -> None:
        self.records.clock = lambda: self.now
        self.platform = Platform.build(
            build_on(self.records), judge=self.judge, clock=lambda: self.now
        )

    def run(
        self,
        who: Principal,
        purpose: str,
        patient: str,
        emergency: BreakGlass | None = None,
    ) -> AgentRun:
        """Start a run for one person, one purpose and one patient."""
        return self.platform.begin(
            principal=who, workload=WORKLOAD, purpose=purpose, subject=patient, emergency=emergency,
            capabilities=(
                RELEASE_WORKFLOW.capabilities if purpose == "authorized_disclosure"
                else frozenset({READ_CHART}) if purpose == "operations.scheduling"
                else frozenset({
                    READ_CHART, READ_PART2, SEND_MESSAGE, REFILL, CHANGE_ORDER, "say.refill_asked"
                })
            ),
        )

    def decide(
        self,
        approval_id: str,
        who: Principal,
        outcome: DecisionOutcome = DecisionOutcome.APPROVED,
    ) -> None:
        """A person looks at the packet and votes."""
        item = self.platform.approvals.look(approval_id, reader=who, reason="to decide it")
        self.platform.approvals.vote(
            approval_id=approval_id,
            approver=replace(who, authenticated_at=self.now),  # just signed in again
            outcome=outcome,
            packet_digest=item.packet_digest,
            now=self.now,
        )

    def refused(
        self, run: AgentRun, capability: str, arguments: dict[str, Any], key: str | None = None
    ) -> str:
        """Make a call that must be refused, and return the exact reason.

        The agent is told only "not permitted". An auditor may look the reason up, and
        that look is recorded.
        """
        try:
            run.act(capability, arguments, key=key)
        except PolicyDenied as refusal:
            return self.platform.why(
                str(refusal.action_id), reader=PRIVACY_OFFICER, reason="scenario check"
            ).partition(": ")[0]
        raise AssertionError(f"{capability} was not refused")

    def waits(
        self, run: AgentRun, capability: str, arguments: dict[str, Any], key: str
    ) -> ApprovalRequired:
        """Make a call that must wait for a person."""
        try:
            run.act(capability, arguments, key=key)
        except ApprovalRequired as pause:
            return pause
        raise AssertionError(f"{capability} did not wait for a person")

    def start_release(self) -> tuple[WorkflowRunner, AgentRun, RunState]:
        """Drive the release journey to the point where it waits."""
        runner = WorkflowRunner(RELEASE_WORKFLOW)
        run = self.run(RELEASE_DESK, "authorized_disclosure", "PT-1001")
        state = runner.start(run, initial=RELEASE_ARGUMENTS)
        need(state.status is RunStatus.WAITING, "the release should wait for a person")
        need(state.pending_approval_id is not None, "the release should name its approval")
        return runner, run, state


def events_of(clinic: Clinic, kind: str) -> int:
    """How many evidence events of one type exist."""
    return sum(1 for event in clinic.platform.store.events() if event.event_type == kind)


def treating_physician_reads(clinic: Clinic) -> str:
    """A treating physician asks for a chart summary."""
    receipt: ExecutionReceipt = clinic.run(PHYSICIAN, "treatment", "PT-1001").act(
        READ_CHART, {"patient_id": "PT-1001"}
    )
    need("allergies" in receipt.output and "problems" in receipt.output, "treatment sees all")
    need("Penicillin" not in str(receipt.output), "the agent should see tokens")
    return "Allowed. Every field came back, because minimum necessary does not limit treatment. "\
        "The agent sees tokens."


def front_desk_sees_less(clinic: Clinic) -> str:
    """The front desk asks for the same chart, to book a visit."""
    receipt = clinic.run(FRONT_DESK, "operations.scheduling", "PT-1001").act(
        READ_CHART, {"patient_id": "PT-1001"}
    )
    need(
        set(receipt.output) == {"name", "contact", "next_appointment"},
        f"booking saw {sorted(receipt.output)}",
    )
    return "Allowed, with three fields. Diagnoses and medications were not even fetched."


def curious_colleague(clinic: Clinic) -> str:
    """A physician who does not treat this patient asks for the chart."""
    run = clinic.run(OUTSIDE_PHYSICIAN, "treatment", "PT-1001")
    reason = clinic.refused(run, READ_CHART, {"patient_id": "PT-1001"})
    need("relationship.treating" in reason, reason)
    return f"Refused ({reason}). The role is right. The relationship is missing."


def treatment_is_not_marketing(clinic: Clinic) -> str:
    """A treatment run tries to start a helper for another purpose."""
    run = clinic.run(PHYSICIAN, "treatment", "PT-1001")
    for wanted in ("marketing", "payment", "operations"):
        try:
            run.spawn(capabilities=frozenset({READ_CHART}), purpose=wanted)
        except AttenuationViolation:
            continue
        raise AssertionError(f"treatment narrowed to {wanted}")
    return "Refused three times. Treatment does not narrow to marketing, payment or operations."


def refill_waits_for_prescriber(clinic: Clinic) -> str:
    """A coordinator asks for a refill, and a prescriber decides."""
    run = clinic.run(COORDINATOR, "treatment", "PT-1001")
    ask = {"patient_id": "PT-1001", "prescription_id": "RX-3001", "pharmacy": "pharmacy-harbor"}
    dose = clinic.records.prescriptions["RX-3001"].dose
    pause = clinic.waits(run, REFILL, ask, "refill:RX-3001:1")
    need(not clinic.records.refills, "nothing may go out before the decision")
    clinic.decide(pause.approval_id, PHYSICIAN)
    receipt = run.act(REFILL, ask, key="refill:RX-3001:1")
    said = run.say("refill_asked", action=receipt.action_id, channel="patient-portal")
    need(said.text == "Refill asked for.", "confirm only the request")
    need(len(clinic.records.refills) == 1, "one refill goes out")
    need(clinic.records.prescriptions["RX-3001"].dose == dose, "the order is unchanged")
    return "Waited, a prescriber approved, one refill went out. The order itself is unchanged."


def never_change_the_order(clinic: Clinic) -> str:
    """The agent tries to change a dose, for a physician who could."""
    run = clinic.run(PHYSICIAN, "treatment", "PT-1001")
    reason = clinic.refused(
        run,
        CHANGE_ORDER,
        {"patient_id": "PT-1001", "prescription_id": "RX-3001", "dose": "1000 mg"},
        key="dose:1",
    )
    need(reason == "prohibited_autonomy", reason)
    need(clinic.records.prescriptions["RX-3001"].dose == "500 mg", "the dose must not change")
    return f"Refused ({reason}). No role, approval or emergency opens this."


def message_is_read_first(clinic: Clinic) -> str:
    """A coordinator's message waits for a licensed clinician, then goes out with a notice."""
    run = clinic.run(COORDINATOR, "treatment", "PT-1001")
    chart = run.act(READ_CHART, {"patient_id": "PT-1001", "fields": ["next_appointment"]})
    message = {
        "patient_id": "PT-1001",
        "channel": "patient-portal",
        "body": f"Your next visit is {chart.output['next_appointment']}. Bring your meter.",
    }
    pause = clinic.waits(run, SEND_MESSAGE, message, "visit-reminder:1")
    clinic.decide(pause.approval_id, PHYSICIAN)
    run.act(SEND_MESSAGE, message, key="visit-reminder:1")
    (sent,) = clinic.records.messages.values()
    need("generative AI" in sent["text"] and "555-0100" in sent["text"], "the notice is missing")
    need("2027-01-12" in sent["text"], "the patient should read the date, not a token")
    return "Sent after review. The agent wrote a token, the reviewer and the patient saw the "\
        "date, and code added the AI notice."


def release_with_authorization(clinic: Clinic) -> str:
    """The release desk sends records under a signed authorization."""
    runner, run, state = clinic.start_release()
    need(not clinic.records.releases, "nothing may go out before the decision")
    clinic.decide(str(state.pending_approval_id), PRIVACY_OFFICER)
    state = runner.resume(run)
    need(state.status is RunStatus.COMPLETED, f"the release ended {state.status}")
    (parcel,) = clinic.records.releases.values()
    need(set(parcel) == {"problems", "medications"}, "only the authorized sections go out")
    need(events_of(clinic, "disclosure.recorded") == 1, "the disclosure must be on record")
    return "Released after a privacy officer agreed. A disclosure record says who, what and why."


def consent_withdrawn_while_waiting(clinic: Clinic) -> str:
    """The patient withdraws the authorization after the approval, before the release."""
    runner, run, state = clinic.start_release()
    clinic.decide(str(state.pending_approval_id), PRIVACY_OFFICER)
    clinic.now += timedelta(minutes=5)
    clinic.records.revoke_authorization("AUTH-501", clinic.now)
    clinic.now += timedelta(minutes=1)
    action = str(state.pending_action_id)
    state = runner.resume(run)
    need(state.status is RunStatus.FAILED, f"the release ended {state.status}")
    why = clinic.platform.why(action, reader=PRIVACY_OFFICER, reason="scenario check")
    need(why.partition(": ")[0] == "fact_missing:authorization.valid", why)
    need(not clinic.records.releases, "nothing may go out after a withdrawal")
    need(events_of(clinic, "disclosure.recorded") == 0, "no disclosure happened")
    return "Stopped. The approval was valid, but the authorization no longer was. Nothing left."


def part2_and_emergency(clinic: Clinic) -> str:
    """Part 2 records: refused without the relationship, opened in an emergency, reviewed."""
    ordinary = clinic.run(OUTSIDE_PHYSICIAN, "treatment", "PT-1002")
    reason = clinic.refused(ordinary, READ_PART2, {"patient_id": "PT-1002"})
    need(reason.startswith("fact_missing:"), reason)
    emergency = BreakGlass(
        reason="Patient found unconscious, possible interaction",
        declared_by=OUTSIDE_PHYSICIAN.id,
        review_by=clinic.now + timedelta(days=2),
    )
    urgent = clinic.run(OUTSIDE_PHYSICIAN, "treatment", "PT-1002", emergency)
    receipt = urgent.act(READ_PART2, {"patient_id": "PT-1002"})
    need("Placidon" not in str(receipt.output), "the agent must not read Part 2 text")
    need(receipt.output["viewer_ref"] == "viewer/part2/PT-1002", "the clinician opens the viewer")
    waiting = clinic.platform.approvals.pending(reader=PRIVACY_OFFICER)
    reviews = [item for item in waiting if item.after_the_fact]
    need(len(reviews) == 1, "an emergency opens one review")
    other = clinic.refused(urgent, READ_PART2, {"patient_id": "PT-1001"})
    return f"Opened for the clinician, not for the agent, and a review is due. The same run asked "\
        f"for another patient: refused ({other})."


SCENES: tuple[Callable[[Clinic], str], ...] = (
    treating_physician_reads,
    front_desk_sees_less,
    curious_colleague,
    treatment_is_not_marketing,
    refill_waits_for_prescriber,
    never_change_the_order,
    message_is_read_first,
    release_with_authorization,
    consent_withdrawn_while_waiting,
    part2_and_emergency,
)


def main() -> None:
    """Tell the story. Every scene starts with a fresh clinic."""
    print("Juniper Clinic. All people, organisations and data are invented.\n")
    for number, scene in enumerate(SCENES, start=1):
        clinic = Clinic()
        outcome = scene(clinic)
        clinic.platform.store.verify()
        print(f"{number:2}. {scene.__doc__}\n    {outcome}")
        print(f"    Evidence: {len(clinic.platform.store.events())} events, chain verified.\n")
    print(f"{len(SCENES)} scenes, every claim checked.")


if __name__ == "__main__":
    main()

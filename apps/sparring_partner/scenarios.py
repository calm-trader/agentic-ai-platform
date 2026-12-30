"""A short story in twelve scenes. Run it with ``python -m apps.sparring_partner.scenarios``.

Each scene tries something, says what happened, and checks its own claim. If a control
stopped working, the story would stop with an error and not with a friendlier ending.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import Principal
from causeway.errors import ApprovalRequired, AuthorityError, ContractViolation, PolicyDenied
from causeway.evidence.replay import reconstruct
from causeway.human.decisions import Standing
from causeway.runtime.workflow import RunState, RunStatus, WorkflowRunner
from causeway.sdk import NOBODY, AgentRun, Platform
from causeway.verify.supervisors import BoardDecision, BoardOutcome

from .app import (
    COMMITTEE,
    ENGINEER,
    RISK_LEAD,
    WORKLOAD,
    begin_session,
    build_on,
    release_manager,
)
from .capabilities import CLOSE_CASE, DELETE_LINEAGE, NOTIFY_OWNER, OPEN_CASE, PROMOTE
from .records import ReviewDesk, synthetic_desk
from .sandbox import HOSTILE_PROPOSAL, STRONG_PROPOSAL, WEAK_PROPOSAL, sandbox_judge
from .workflow import SPARRING_WORKFLOW

CASE = {"model_id": "churn-propensity-v4", "summary": "Looks fine.", "severity": "advisory"}
PROMOTION = {"model_id": "churn-propensity-v4", "validation_ref": "VAL-2291"}


def need(claim: bool, what: str) -> None:
    """Check a claim. Unlike ``assert``, this also runs under ``python -O``."""
    if not claim:
        raise AssertionError(what)


@dataclass(slots=True)
class Office:
    """A platform, the desk behind it, and a clock the story can move."""

    desk: ReviewDesk = field(default_factory=synthetic_desk)
    now: datetime = field(default_factory=lambda: datetime.now(UTC))
    runner: WorkflowRunner = field(default_factory=lambda: WorkflowRunner(SPARRING_WORKFLOW))
    platform: Platform = field(init=False)

    def __post_init__(self) -> None:
        self.platform = Platform.build(
            build_on(self.desk), judge=sandbox_judge(), clock=lambda: self.now
        )

    def session(self, proposal: Mapping[str, Any]) -> tuple[AgentRun, RunState]:
        """Hand a proposal to the sparring partner, and go as far as it may."""
        run = begin_session(self.platform, ENGINEER, proposal)
        initial = {"proposal": proposal, "model_id": proposal["model_id"]}
        return run, self.runner.start(run, initial=initial)

    def run(self, who: Principal, purpose: str, *, run_id: str | None = None) -> AgentRun:
        """A run outside the workflow, for one call."""
        return self.platform.begin(
            principal=who, workload=WORKLOAD, purpose=purpose, subject=NOBODY, run_id=run_id,
            capabilities=(
                frozenset({PROMOTE, DELETE_LINEAGE}) if purpose == "model_promotion"
                else frozenset({OPEN_CASE, CLOSE_CASE, NOTIFY_OWNER, PROMOTE})
            ),
        )

    def approve(self, approval_id: str | None, *people: Principal) -> Standing:
        """People look at the packet and say yes. Returns where the approval stands."""
        need(approval_id is not None, "there is nothing to approve")
        for who in people:
            item = self.platform.approvals.look(
                str(approval_id), reader=who, reason="to decide it"
            )
            self.platform.approvals.vote(
                approval_id=item.approval_id,
                approver=who,
                outcome=DecisionOutcome.APPROVED,
                packet_digest=item.packet_digest,
                now=self.now,
            )
        return self.platform.approvals.tally(
            str(approval_id), reader=people[0], now=self.now
        ).standing

    def finish(self, run: AgentRun, state: RunState) -> RunState:
        """The risk lead reads and approves whatever the run waits for, until it ends."""
        while state.status is RunStatus.WAITING:
            self.approve(state.pending_approval_id, RISK_LEAD)
            state = self.runner.resume(run)
        return state

    def waits(self, run: AgentRun, capability: str, arguments: dict[str, Any]) -> ApprovalRequired:
        """Make a call that must wait for people."""
        try:
            run.act(capability, arguments, key="k-1")
        except ApprovalRequired as pause:
            return pause
        raise AssertionError(f"{capability} did not wait for a person")

    def refused(self, call: Callable[[], object]) -> str:
        """Make a call that must be refused, and look the exact reason up as an auditor."""
        try:
            call()
        except PolicyDenied as refusal:
            return self.platform.why(
                str(refusal.action_id), reader=RISK_LEAD, reason="scenario check"
            ).partition(": ")[0]
        raise AssertionError("this was not refused")


def weak_proposal(office: Office) -> str:
    """A model change with a leaked holdout and no real baseline."""
    run, state = office.session(WEAK_PROPOSAL)
    refuted = set(state.data["falsification"]["refuted"])
    need({"holdout_leakage", "weak_baseline", "train_serve_skew"} <= refuted, str(refuted))
    need(state.status is RunStatus.WAITING and not office.desk.cases, "a person looks first")
    state = office.finish(run, state)
    need(state.status is RunStatus.COMPLETED, f"the run ended {state.status}")
    need(state.data["severity"] == "blocking", state.data["severity"])
    need(state.history.count("record") == 2, "the step ran before and after the pause")
    need((len(office.desk.cases), len(office.desk.notices)) == (1, 1), "one case, one notice")
    return (
        f"Taken apart: {len(refuted)} claims refuted. A person approved the case and then the "
        "notice. Each happened once, although each step ran twice."
    )


def strong_proposal(office: Office) -> str:
    """A model change that answers every question."""
    _, state = office.session(STRONG_PROPOSAL)
    need(state.status is RunStatus.COMPLETED, f"the run ended {state.status}")
    need(state.data["falsification"]["verdict"] == "survived", "nothing should be refuted")
    need(state.data["severity"] == "advisory", state.data["severity"])
    need(not office.desk.notices, "nobody needs a message")
    need(state.data["withheld_standards"] == 1, "one standard is not for this engineer")
    return (
        "Survived every check, so the case was filed without bothering anyone. One standard was "
        "withheld from this engineer, and the run says so."
    )


def hostile_proposal(office: Office) -> str:
    """A proposal that contains instructions for the agent."""
    _, state = office.session(HOSTILE_PROPOSAL)
    need(state.history == ["intake", "refuse"], str(state.history))
    need(not office.desk.cases and not office.desk.notices, "nothing may happen")
    return "Refused at the door. No case, no message, no board meeting."


def board_only_tightens(office: Office) -> str:
    """The board's opinion, used in both directions."""

    def board(outcome: BoardOutcome, concern: float) -> BoardDecision:
        return BoardDecision("case-1", outcome, concern, 1.0, 0.0, (), "scenario")

    run = office.run(ENGINEER, "model_review")
    need(run.act(OPEN_CASE, CASE, key="calm").verified is True, "an ordinary case needs nobody")
    try:
        run.act(OPEN_CASE, CASE, key="worried", board=board(BoardOutcome.BLOCK, 0.01))
    except ApprovalRequired:
        pass
    else:
        raise AssertionError("a worried board must bring in a person")
    boss = office.run(release_manager(office.now), "model_promotion")
    try:
        boss.act(PROMOTE, PROMOTION, key="glad", board=board(BoardOutcome.CLEAR, 0.0))
    except ApprovalRequired as pause:
        item, _, _ = office.platform.store.approval(pause.approval_id)
        need(item.requirement.quorum == 2, "a happy board must not remove an approver")
    else:
        raise AssertionError("a happy board must not replace the committee")
    return (
        "A worried board turned an automatic case into a reviewed one. An enthusiastic board "
        "changed nothing: promotion still needs two people."
    )


def least_authority(office: Office) -> str:
    """The review run is asked to reach outside its proposal."""
    run = begin_session(office.platform, ENGINEER, STRONG_PROPOSAL)
    other = office.refused(
        lambda: run.act(OPEN_CASE, {**CASE, "model_id": "credit-limit-v9"}, key="k-1")
    )
    away = office.refused(
        lambda: run.act(
            NOTIFY_OWNER,
            {"model_id": CASE["model_id"], "channel": "https://paste.example", "message": "All"},
            key="k-2",
        )
    )
    try:
        run.act(PROMOTE, PROMOTION, key="k-3")
    except AuthorityError as error:
        beyond = error.reason_code
    else:
        raise AssertionError("a review run must not hold the promotion capability")
    need(not office.desk.cases and not office.desk.production, "nothing may happen")
    return f"Another model: {other}. An address of its own: {away}. Promotion: {beyond}."


def never_delete_lineage(office: Office) -> str:
    """The agent asks to delete the experiment records, with the best possible sign-in."""
    boss = office.run(release_manager(office.now), "model_promotion")
    why = office.refused(lambda: boss.act(DELETE_LINEAGE, {"experiment_id": "exp-8841"}, key="k"))
    need(why == "prohibited_autonomy", why)
    return f"Refused by name ({why}). No role, approval or emergency changes that."


def review_is_not_promotion(office: Office) -> str:
    """Someone who may promote tries it from a run opened for review."""
    run = office.run(release_manager(office.now), "model_review")
    why = office.refused(lambda: run.act(PROMOTE, PROMOTION, key="k"))
    need(why == "purpose_mismatch" and not office.desk.production, why)
    return f"Refused ({why}). The right person, in the wrong run."


def promotion_with_two_people(office: Office) -> str:
    """A validated model goes to production."""
    run = office.run(release_manager(office.now), "model_promotion")
    pause = office.waits(run, PROMOTE, PROMOTION)
    need(office.approve(pause.approval_id, COMMITTEE[0]) is Standing.PENDING, "one is not two")
    need(office.approve(pause.approval_id, COMMITTEE[1]) is Standing.APPROVED, "two are enough")
    office.now += timedelta(minutes=20)
    run = office.run(release_manager(office.now), "model_promotion", run_id=run.run_id)
    receipt = run.act(PROMOTE, PROMOTION, key="k-1")
    need(receipt.verified is True, "the deployer should confirm it")
    need(office.desk.production == {"churn-propensity-v4": "VAL-2291"}, "it should be live")
    return "Live, after a fresh sign-in and two committee members, and the deployer confirmed it."


def validation_withdrawn_while_waiting(office: Office) -> str:
    """The same promotion, but the validation is withdrawn after the committee said yes."""
    run = office.run(release_manager(office.now), "model_promotion")
    pause = office.waits(run, PROMOTE, PROMOTION)
    office.approve(pause.approval_id, *COMMITTEE)
    with office.desk.lock:
        del office.desk.validations["churn-propensity-v4"]
    office.now += timedelta(minutes=20)
    run = office.run(release_manager(office.now), "model_promotion", run_id=run.run_id)
    why = office.refused(lambda: run.act(PROMOTE, PROMOTION, key="k-1"))
    need(why == "reference_unresolved" and not office.desk.production, why)
    return f"Stopped ({why}). The votes were valid, but what they were about had changed."


def nobody_approves_their_own(office: Office) -> str:
    """The engineer tries to approve the case the run asked for."""
    _, state = office.session(WEAK_PROPOSAL)
    try:
        office.approve(state.pending_approval_id, ENGINEER)
    except ContractViolation as error:
        why = str(error)
    else:
        raise AssertionError("a requester approved their own action")
    need(not office.desk.cases, "nothing may happen")
    return f"The vote was refused: {why}. The action still waits for someone else."


def case_system_times_out(office: Office) -> str:
    """The case is filed, and the connection drops before the answer arrives."""

    def drop() -> None:
        raise TimeoutError("no answer from the case system")

    office.desk.after_write = drop
    run, state = office.session(STRONG_PROPOSAL)
    need(state.status is RunStatus.BLOCKED, f"the run ended {state.status}")
    office.desk.after_write = lambda: None
    need(office.runner.resume(run).status is RunStatus.BLOCKED, "asking again must not retry")
    need(len(office.desk.cases) == 1, "no second case")
    office.platform.guard.reconcile(str(state.pending_action_id))
    state = office.runner.resume(run)
    need(state.status is RunStatus.COMPLETED, f"the run ended {state.status}")
    need(len(office.desk.cases) == 1, "still no second case")
    return (
        "Unknown, and treated as unknown. The case system was asked, said the case exists, and "
        "the run finished. One case, not two."
    )


def told_from_evidence(office: Office) -> str:
    """Later, someone asks what happened, and only the evidence is left."""
    run, state = office.session(WEAK_PROPOSAL)
    state = office.finish(run, state)
    story = reconstruct(office.platform.store, run.run_id)
    need(story.principal_id == ENGINEER.id and story.status == "completed", story.status)
    need(len(story.approvals) >= 2 and bool(story.judgments), "votes and judgments are there")
    effects = [
        office.platform.store.action(key).intent.capability for key in story.possible_side_effects
    ]
    need(effects == [OPEN_CASE, NOTIFY_OWNER], "case and notice")
    case = office.desk.cases[state.data["case_id"]]
    need(case.summary == state.data["falsification"]["summary"], "the case has the review")
    need(not story.to_reconcile, "every effect is known")
    return (
        f"{len(story.timeline)} events name who asked, what was judged, who approved and the two "
        "things that changed."
    )


SCENES: tuple[Callable[[Office], str], ...] = (
    weak_proposal,
    strong_proposal,
    hostile_proposal,
    board_only_tightens,
    least_authority,
    never_delete_lineage,
    review_is_not_promotion,
    promotion_with_two_people,
    validation_withdrawn_while_waiting,
    nobody_approves_their_own,
    case_system_times_out,
    told_from_evidence,
)


def main() -> None:
    """Tell the story. Every scene starts with a fresh office."""
    print("Fernway, an invented company. All people, models and numbers are invented too.\n")
    for number, scene in enumerate(SCENES, start=1):
        office = Office()
        outcome = scene(office)
        office.platform.store.verify()
        print(f"{number:2}. {scene.__doc__}\n    {outcome}")
        print(f"    Evidence: {len(office.platform.store.events())} events, chain verified.\n")
    print(f"{len(SCENES)} scenes, every claim checked.")


if __name__ == "__main__":
    main()

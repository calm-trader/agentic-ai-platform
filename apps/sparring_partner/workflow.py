"""One sparring session, as a graph somebody can read.

    intake -> ground -> spar -> deliberate -> record -> escalate -> report
      |                                         |                     ^
      +-> refuse                                +---------------------+

The open-ended thinking happens inside ``spar`` and ``deliberate``. The model never
chooses what comes next, and only two steps can do anything.

``record`` and ``escalate`` may both wait for a person. Neither has code for that. The
run stops, its state is stored, and it continues in the same step later.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from causeway.contracts.risk import RiskTier
from causeway.errors import PolicyDenied
from causeway.judgment.questions import injection_questions
from causeway.knowledge.memory import MemoryScope
from causeway.runtime.workflow import Step, StepOutcome, Workflow
from causeway.sdk.run import AgentRun
from causeway.verify.supervisors import BoardDecision, BoardOutcome, ReviewCase

from .capabilities import NOTIFY_OWNER, OPEN_CASE
from .falsifiers import MODEL_CHANGE_SUITE
from .supervisors import sparring_board

HOSTILE_AT: Final = 0.7
"""Stop reading at this probability of injection. Later the guard would refuse at the
same value. Stopping here only saves the judgment calls in between."""


def _intake(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    """Sweep the proposal before anything relies on it. It is untrusted text."""
    questions = injection_questions()
    answers = run.ask({"untrusted_proposal": state["proposal"]["summary"]}, questions)
    worst = max(answers.noul(key).noul for key in questions)
    run.record(
        "app.sparring_intake",
        protected={"model_id": state["proposal"]["model_id"], "injection": worst},
    )
    return StepOutcome.go("refuse" if worst >= HOSTILE_AT else "ground")


def _ground(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    """Look up the team's own standards, limited to what this person may read."""
    found = run.retrieve("evaluation split baseline segment production promotion", limit=4)
    return StepOutcome.go(
        "spar",
        sources=list(found.citations),
        standards=[chunk.text for chunk in found.chunks],
        withheld_standards=found.withheld,
    )


def _case_file(state: Mapping[str, Any]) -> dict[str, Any]:
    """What the judgment model gets to look at."""
    proposal = state["proposal"]
    return {
        "proposal": proposal["summary"],
        "claims": proposal.get("claims", {}),
        "experiment_refs": proposal.get("experiment_refs", []),
        "standards": state["standards"],
    }


def _spar(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    """Try to refute every claim. All the questions go in one call."""
    model_id = state["proposal"]["model_id"]
    report = run.falsify(MODEL_CHANGE_SUITE, _case_file(state), subject=model_id)
    run.remember(
        f"sparring:{model_id}",
        report.summary(),
        scope=MemoryScope.CASE,
        case_id=model_id,
        provenance=f"falsification:{MODEL_CHANGE_SUITE.id}",
    )
    return StepOutcome.go(
        "deliberate",
        falsification={
            "verdict": report.verdict.value,
            "refuted": [finding.falsifier_id for finding in report.refutations],
            "blocking": [finding.falsifier_id for finding in report.blocking_refutations],
            "summary": report.summary(),
        },
    )


def _deliberate(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    """Ask the board. Each member answers alone, and code adds the answers up."""
    decision = run.deliberate(
        ReviewCase.build(
            subject=_case_file(state),
            risk_tier=RiskTier.R2_REVERSIBLE_WRITE,
            claims=state["proposal"].get("claims", {}),
            sources=tuple(state["sources"]),
        ),
        sparring_board(),
    )
    return StepOutcome.go(
        "record",
        board={
            "case_id": decision.case_id,
            "outcome": decision.outcome.value,
            "concern": decision.concern,
            "confidence": decision.confidence,
            "disagreement": decision.disagreement,
            "rationale": decision.rationale,
            "findings": [finding.code for finding in decision.all_findings],
        },
    )


def _board(state: Mapping[str, Any]) -> BoardDecision:
    """The board's view, rebuilt from the stored run.

    The guard takes two numbers from it, and each can only make a decision stricter.
    """
    held = state["board"]
    return BoardDecision(
        case_id=held["case_id"],
        outcome=BoardOutcome(held["outcome"]),
        concern=held["concern"],
        confidence=held["confidence"],
        disagreement=held["disagreement"],
        verdicts=(),
        rationale=held["rationale"],
    )


def severity(state: Mapping[str, Any]) -> str:
    """The word the team uses for what the suite and the board found."""
    found, outcome = state["falsification"], state["board"]["outcome"]
    if outcome == BoardOutcome.BLOCK.value or found["blocking"]:
        return "blocking"
    if outcome == BoardOutcome.REVIEW.value or found["refuted"]:
        return "concern"
    return "advisory"


def _record(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    """Open the review case. If the board is worried, a person looks at it first."""
    model_id, rating = state["proposal"]["model_id"], severity(state)
    receipt = run.act(
        OPEN_CASE,
        {
            "model_id": model_id,
            "summary": state["falsification"]["summary"],
            "severity": rating,
            # A veto with nothing refuted still has to say what it was about.
            "findings": state["falsification"]["refuted"] or state["board"]["findings"],
        },
        key=f"case:{run.run_id}:{model_id}",
        note=state["board"]["rationale"],
        board=_board(state),
    )
    return StepOutcome.go(
        "report" if rating == "advisory" else "escalate",
        severity=rating,
        # After a timeout and a reconcile we know that the case exists, and not its number.
        case_id=receipt.output.get("case_id", receipt.evidence_ref),
    )


def _escalate(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    """Tell the owner. A message cannot be taken back, so a person always reads it."""
    model_id, refuted = state["proposal"]["model_id"], state["falsification"]["refuted"]
    try:
        run.act(
            NOTIFY_OWNER,
            {
                "model_id": model_id,
                "channel": "model-owner-direct",
                "message": (
                    f"The sparring partner rated this proposal {state['severity']}. "
                    f"Refuted: {', '.join(refuted) or 'none'}. See case {state['case_id']}."
                ),
            },
            key=f"notify:{run.run_id}:{model_id}",
            note=state["board"]["rationale"],
            board=_board(state),
        )
    except PolicyDenied as refusal:
        if refusal.retryable:
            raise
        # The case is open, so the work is not lost. Report that nobody was told.
        return StepOutcome.go("report", notified=False)
    return StepOutcome.go("report", notified=True)


def _report(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    """Record the verdict the team will read."""
    run.record(
        "app.sparring_completed",
        protected={
            "model_id": state["proposal"]["model_id"],
            "severity": state["severity"],
            "board_outcome": state["board"]["outcome"],
            "notified": state.get("notified", False),
        },
    )
    return StepOutcome.finish()


def _refuse(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    """Stop, having touched nothing."""
    run.record(
        "app.sparring_refused", protected={"model_id": state["proposal"]["model_id"]}
    )
    return StepOutcome.finish(severity="refused")


SPARRING_WORKFLOW: Final = Workflow(
    id="sparring_partner",
    version="2.0.0",
    start="intake",
    description="Take a proposed model change apart, record what was found, tell the owner",
    steps=(
        Step("intake", _intake, "Sweep untrusted input", frozenset({"ground", "refuse"})),
        Step("ground", _ground, "Look up the standards", frozenset({"spar"})),
        Step("spar", _spar, "Try to refute the claims", frozenset({"deliberate"})),
        Step("deliberate", _deliberate, "Ask the board", frozenset({"record"})),
        Step(
            "record",
            _record,
            "Open the review case",
            frozenset({"escalate", "report"}),
            frozenset({OPEN_CASE}),
        ),
        Step(
            "escalate",
            _escalate,
            "Tell the model's owner",
            frozenset({"report"}),
            frozenset({NOTIFY_OWNER}),
        ),
        Step("report", _report, "Record the verdict", terminal=True),
        Step("refuse", _refuse, "Refuse a hijacked proposal", terminal=True),
    ),
)

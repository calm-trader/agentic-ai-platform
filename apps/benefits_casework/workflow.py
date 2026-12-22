"""One journey: from an open case to a decision a person makes.

The steps are fixed. The agent fills in the content of a step and cannot add one.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from causeway.runtime.workflow import Step, StepOutcome, Workflow

if TYPE_CHECKING:  # pragma: no cover
    from causeway.sdk.run import AgentRun


def _ids(state: Mapping[str, Any]) -> dict[str, Any]:
    return {"case_id": state["case_id"], "claimant_id": state["claimant_id"]}


def read_case(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    """See what is in the file, and whether anything is missing."""
    wanted = ["case_status", "missing_evidence", "evidence_ids", "stated_income"]
    seen = run.act("case.read", {**_ids(state), "fields": wanted}).output
    missing = list(seen["missing_evidence"])
    if missing:
        return StepOutcome.go("ask_for_evidence", missing=missing)
    return StepOutcome.go(
        "draft", evidence_ids=list(seen["evidence_ids"]), income=seen["stated_income"]
    )


def ask_for_evidence(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    """Ask the person, and end. A new run starts when the answer arrives."""
    receipt = run.act(
        "evidence.request",
        {**_ids(state), "items": state["missing"]},
        key=f"evidence:{state['case_id']}:{'+'.join(sorted(state['missing']))}",
    )
    return StepOutcome.finish(letter_id=receipt.output["letter_id"])


def draft(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    """File the draft. The income is a token here: the agent never saw the number."""
    receipt = run.act(
        "determination.draft",
        {
            **_ids(state),
            "outcome": state["outcome"],
            "reason_codes": state["reason_codes"],
            "reasons": (
                f"Your household income is {state['income']} a month. "
                "That is above the limit for the size of your household."
            ),
            "evidence_ids": state["evidence_ids"],
        },
        key=f"draft:{run.run_id}",
    )
    if state["outcome"] == "approve":
        return StepOutcome.go("hand_over", notice_id=receipt.output["notice_id"])
    return StepOutcome.go("issue", notice_id=receipt.output["notice_id"])


def issue(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    """Put the notice in front of the deciding official and wait."""
    receipt = run.act(
        "determination.issue_adverse",
        {"notice_id": state["notice_id"], "claimant_id": state["claimant_id"]},
        key=f"issue:{state['notice_id']}",
        note="Draft prepared from the case file. Please read the notice itself.",
    )
    return StepOutcome.finish(mail_ref=receipt.output["mail_ref"])


def hand_over(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    """A favourable draft goes to the caseworker, who decides in the case system."""
    return StepOutcome.finish(handed_over=state["notice_id"])


CASE_REVIEW = Workflow(
    id="case-review",
    version="1.0.0",
    start="read_case",
    description="Read a case, ask for what is missing, draft, and let an official decide.",
    steps=(
        Step(
            "read_case",
            read_case,
            "Read the file",
            edges=frozenset({"ask_for_evidence", "draft"}),
            capabilities=frozenset({"case.read"}),
        ),
        Step(
            "ask_for_evidence",
            ask_for_evidence,
            "Ask the person for what is missing",
            capabilities=frozenset({"evidence.request"}),
            terminal=True,
        ),
        Step(
            "draft",
            draft,
            "File a draft determination and notice",
            edges=frozenset({"issue", "hand_over"}),
            capabilities=frozenset({"determination.draft"}),
        ),
        Step(
            "issue",
            issue,
            "A named official decides",
            capabilities=frozenset({"determination.issue_adverse"}),
            terminal=True,
        ),
        Step("hand_over", hand_over, "The caseworker takes over", terminal=True),
    ),
)

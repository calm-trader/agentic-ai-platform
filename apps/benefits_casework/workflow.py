"""One journey: from an open case to a decision a person makes.

The steps are fixed. The agent fills in the content of a step and cannot add one.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from causeway.errors import ContractViolation
from causeway.runtime.workflow import Case, Step, StepOutcome, Workflow

if TYPE_CHECKING:  # pragma: no cover
    from causeway.sdk.run import AgentRun


def _ids(state: Mapping[str, Any]) -> dict[str, Any]:
    return {"case_id": state["case_id"], "claimant_id": state["claimant_id"]}


def read_case(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    """See what is in the file, and whether anything is missing."""
    wanted = ["case_status", "missing_evidence", "evidence_ids"]
    seen = run.act("case.read", {**_ids(state), "fields": wanted}).output
    missing = list(seen["missing_evidence"])
    if missing:
        return StepOutcome.go("ask_for_evidence", missing=missing)
    return StepOutcome.go("draft", evidence_ids=list(seen["evidence_ids"]))


def _reference(run: AgentRun, state: Mapping[str, Any], field: str) -> str:
    found = run.act("case.read", {**_ids(state), "fields": [field]}).output.get(field)
    if not isinstance(found, str) or not found:
        raise ContractViolation("case: missing reference: ask the caseworker to check the file")
    return found


def ask_for_evidence(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    """Ask the person, and end. A new run starts when the answer arrives."""
    run.act(
        "evidence.request",
        {**_ids(state), "channel": "claimant-mail", "items": state["missing"]},
        part=state["letter_request"],
    )
    return StepOutcome.finish(letter_id=_reference(run, state, "letter_id"))


def draft(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    """The bureau adds the current income to the notice when it files the draft."""
    run.act(
        "determination.draft",
        {
            **_ids(state),
            "outcome": state["outcome"],
            "reason_codes": state["reason_codes"],
            "reasons": "We reviewed your household income.",
            "evidence_ids": state["evidence_ids"],
        },
        part="draft",
    )
    step = "hand_over" if state["outcome"] == "approve" else "issue"
    return StepOutcome.go(step, notice_id=_reference(run, state, "notice_id"))


def issue(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    """Put the notice in front of the deciding official and wait."""
    run.act(
        "determination.issue_adverse",
        {
            "notice_id": state["notice_id"],
            "claimant_id": state["claimant_id"],
            "channel": "claimant-mail",
        },
        part="issue",
        note="Draft prepared from the case file. Please read the notice itself.",
    )
    return StepOutcome.finish(mail_ref=_reference(run, state, "mail_ref"))


def hand_over(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    """A favourable draft goes to the caseworker, who decides in the case system."""
    return StepOutcome.finish(handed_over=state["notice_id"])


CASE_REVIEW = Workflow(
    case=Case("benefit", "case_id", "CASE-#####"),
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
            capabilities=frozenset({"evidence.request", "case.read"}),
            terminal=True,
        ),
        Step(
            "draft",
            draft,
            "File a draft determination and notice",
            edges=frozenset({"issue", "hand_over"}),
            capabilities=frozenset({"determination.draft", "case.read"}),
        ),
        Step(
            "issue",
            issue,
            "A named official decides",
            capabilities=frozenset({"determination.issue_adverse", "case.read"}),
            terminal=True,
        ),
        Step("hand_over", hand_over, "The caseworker takes over", terminal=True),
    ),
)

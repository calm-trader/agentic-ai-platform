"""One journey: a request to release records, from the desk to the outside.

The run waits in ``release`` for a privacy officer. That can take hours, and a patient
may withdraw the authorization in the meantime. The guard asks the consent registry
again when the run continues, so an approval given before the withdrawal is not enough.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from causeway.runtime.workflow import Case, Step, StepOutcome, Workflow
from causeway.sdk.run import AgentRun

from .capabilities import RELEASABLE, RELEASE


def _sort(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    """Send anything outside the ordinary sections back to a person."""
    special = sorted(set(state["sections"]) - set(RELEASABLE))
    if special:
        return StepOutcome.go("hand_back", outcome="needs_a_person")
    return StepOutcome.go("release")


def _release(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    """Ask for the release. The same request always has the same key."""
    receipt = run.act(
        RELEASE,
        {
            "patient_id": state["patient_id"],
            "request_id": state["request_id"],
            "recipient_id": state["recipient_id"],
            "sections": list(state["sections"]),
        },
        part="release",
        note="The sections match the logged request.",
    )
    return StepOutcome.go("close", outcome="released", receipt_action=receipt.action_id)


def _close(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    run.record("app.release_closed", protected={"request_id": state["request_id"]})
    return StepOutcome.finish()


def _hand_back(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    run.record("app.release_handed_back", protected={"request_id": state["request_id"]})
    return StepOutcome.finish()


RELEASE_WORKFLOW = Workflow(
    case=Case("release", "request_id", "RR-####"),
    id="patient_access.release",
    version="1.0.0",
    start="sort",
    description="Release records to an outside organisation under an authorization",
    steps=(
        Step("sort", _sort, "Ordinary sections go on", frozenset({"release", "hand_back"})),
        Step(
            "release",
            _release,
            "Wait for a privacy officer, then send",
            frozenset({"close"}),
            capabilities=frozenset({RELEASE}),
        ),
        Step("close", _close, "Note that it is done", terminal=True),
        Step("hand_back", _hand_back, "A person takes over", terminal=True),
    ),
)

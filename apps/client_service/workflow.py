"""The dispute journey: open it, credit the customer, tell them.

It stops twice for a person. A dispute manager looks at the credit, and a registered
principal reads the exact message. The dates come from the bank's records, so a model
never works out a legal deadline. The disputed amount travels as a token, so the agent
proposes the right credit without ever seeing the number.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from causeway.errors import ContractViolation, ValidationFailed
from causeway.protect.detect import Detector, detect
from causeway.runtime.workflow import Case, RunState, Step, StepOutcome, Workflow, WorkflowRunner

from .capabilities import CREDIT, DISPUTE, MESSAGE, READ_DISPUTE
from .facts import REG_E, message_text

if TYPE_CHECKING:
    from causeway.sdk.run import AgentRun


def _ids(state: Mapping[str, Any]) -> dict[str, Any]:
    return {name: state[name] for name in ("customer_id", "transaction_id")}


def _open(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    ids = _ids(state)
    run.act(DISPUTE, {**ids, "reason": state["reason"]}, part="open")
    found = run.act(READ_DISPUTE, ids).output
    # Provisional credit belongs to Regulation E. A credit card dispute goes on without it.
    step = "credit" if found["regime"] == REG_E else "tell"
    return StepOutcome.go(step, **found)


def _posting(run: AgentRun, state: Mapping[str, Any], field: str) -> str:
    ref = run.act(READ_DISPUTE, _ids(state)).output.get(field)
    if not isinstance(ref, str) or not ref:
        raise ContractViolation("dispute: posting missing: check the record with the bank")
    return ref


def _credit(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    run.act(
        CREDIT,
        {
            "customer_id": state["customer_id"],
            "dispute_id": state["dispute_id"],
            "amount": state["amount"],
        },
        part="credit",
        note=f"Credit is due by {state['first_deadline']} if the investigation is still open.",
    )
    return StepOutcome.go("tell", credit_id=_posting(run, state, "credit_id"))


def _tell(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    run.act(
        MESSAGE,
        {
            "customer_id": state["customer_id"],
            "piece_id": "pce-dispute",
            "channel": "secure_inbox",
            "body": message_text(state),
        },
        part="tell",
    )
    return StepOutcome.go("done", message_id=_posting(run, state, "message_id"))


def _done(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    return StepOutcome.finish()


DISPUTE_JOURNEY = Workflow(
    case=Case("dispute", "transaction_id", "txn-####"),
    id="dispute-journey",
    version="2",
    start="open",
    description="Open a dispute, give bounded credit, and tell the customer",
    steps=(
        Step(
            "open",
            _open,
            "Record the notice of error",
            edges=frozenset({"credit", "tell"}),
            capabilities=frozenset({DISPUTE, READ_DISPUTE}),
        ),
        Step(
            "credit",
            _credit,
            "Propose provisional credit. Waits for a dispute manager",
            edges=frozenset({"tell"}),
            capabilities=frozenset({CREDIT, READ_DISPUTE}),
        ),
        Step(
            "tell",
            _tell,
            "Propose the message. Waits for a registered principal",
            edges=frozenset({"done"}),
            capabilities=frozenset({MESSAGE, READ_DISPUTE}),
        ),
        Step("done", _done, "End", terminal=True),
    ),
)


def refuse_card_secrets(text: str) -> None:
    """Refuse text that states a card security code, which may never be kept."""
    if any(hit.detector is Detector.CARD_CODE for hit in detect(text)):
        raise ValidationFailed("the text contains something that may not be kept")


def start_dispute(run: AgentRun, *, customer_id: str, transaction_id: str, reason: str) -> RunState:
    """Begin the journey.

    The runner writes the starting state to the store before the first step checks it. So
    an agent that puts the customer's words where a code belongs could leave a card
    security code on disk. It is refused here, before the runner sees any of it.
    """
    initial = {"customer_id": customer_id, "transaction_id": transaction_id, "reason": reason}
    for value in initial.values():
        refuse_card_secrets(value)
    return WorkflowRunner(DISPUTE_JOURNEY).start(run, initial=initial)

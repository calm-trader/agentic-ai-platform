"""The dispute journey: open it, credit the customer, tell them.

It stops twice for a person. A dispute manager looks at the credit, and a registered
principal reads the exact message. The dates come from the bank's records, so a model
never works out a legal deadline. The disputed amount travels as a token, so the agent
proposes the right credit without ever seeing the number.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from causeway.errors import ValidationFailed
from causeway.protect.detect import Detector, detect
from causeway.runtime.workflow import RunState, Step, StepOutcome, Workflow, WorkflowRunner

from .capabilities import CREDIT, DISPUTE, MESSAGE
from .facts import REG_E

if TYPE_CHECKING:
    from causeway.sdk.run import AgentRun


def _open(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    receipt = run.act(
        DISPUTE,
        {
            "customer_id": state["customer_id"],
            "transaction_id": state["transaction_id"],
            "reason": state["reason"],
            "statement": state["statement"],
        },
        key=f"{run.run_id}:open",
    )
    found = receipt.output
    # Provisional credit belongs to Regulation E. A credit card dispute goes on without it.
    step = "credit" if found["regime"] == REG_E else "tell"
    return StepOutcome.go(step, **{name: found[name] for name in found}, credit_id=None)


def _credit(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    receipt = run.act(
        CREDIT,
        {
            "customer_id": state["customer_id"],
            "dispute_id": state["dispute_id"],
            "amount": state["amount"],
        },
        key=f"{run.run_id}:credit",
        note=f"Credit is due by {state['first_deadline']} if the investigation is still open.",
    )
    return StepOutcome.go("tell", credit_id=receipt.output["credit_id"])


def _tell(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    receipt = run.act(
        MESSAGE,
        {
            "customer_id": state["customer_id"],
            "piece_id": "pce-dispute",
            "channel": "secure_inbox",
            "body": message_text(state),
        },
        key=f"{run.run_id}:tell",
    )
    return StepOutcome.go("done", message_id=receipt.output["message_id"])


def message_text(state: Mapping[str, Any]) -> str:
    """The message, from fixed text and values the bank's records returned."""
    lines = [f"We have opened dispute {state['dispute_id']}."]
    if state["credit_id"]:
        lines.append(
            "We have credited the disputed amount to your account while we look into it. "
            "You can use it in the meantime."
        )
    lines.append(f"We will finish by {state['final_deadline']} and write to you with the result.")
    return " ".join(lines)


def _done(run: AgentRun, state: Mapping[str, Any]) -> StepOutcome:
    return StepOutcome.finish()


DISPUTE_JOURNEY = Workflow(
    id="dispute-journey",
    version="1",
    start="open",
    description="Open a dispute, give bounded credit, and tell the customer",
    steps=(
        Step(
            "open",
            _open,
            "Record the notice of error",
            edges=frozenset({"credit", "tell"}),
            capabilities=frozenset({DISPUTE}),
        ),
        Step(
            "credit",
            _credit,
            "Propose provisional credit. Waits for a dispute manager",
            edges=frozenset({"tell"}),
            capabilities=frozenset({CREDIT}),
        ),
        Step(
            "tell",
            _tell,
            "Propose the message. Waits for a registered principal",
            edges=frozenset({"done"}),
            capabilities=frozenset({MESSAGE}),
        ),
        Step("done", _done, "End", terminal=True),
    ),
)


def refuse_card_secrets(text: str) -> None:
    """Refuse text that states a card security code, which may never be kept."""
    if any(hit.detector is Detector.CARD_CODE for hit in detect(text)):
        raise ValidationFailed("the text contains something that may not be kept")


def start_dispute(
    run: AgentRun, *, customer_id: str, transaction_id: str, reason: str, statement: str
) -> RunState:
    """Begin the journey.

    The runner writes the starting state to the store before the first step runs. So a
    card security code has to be refused here, before the runner sees the text.
    """
    refuse_card_secrets(statement)
    return WorkflowRunner(DISPUTE_JOURNEY).start(
        run,
        initial={
            "customer_id": customer_id,
            "transaction_id": transaction_id,
            "reason": reason,
            "statement": statement,
        },
    )

# ruff: noqa
from dataclasses import dataclass

from causeway.contracts import ExecutionReceipt, PolicyDecision
from causeway.contracts.facts import Fact


@dataclass
class Vote:
    """This team's own class. The platform's type is another one."""

    colour: str


def read(decision: PolicyDecision, receipt: object) -> str:
    Vote("blue")
    Fact(name="consent", holds=True)
    if isinstance(receipt, ExecutionReceipt):
        return receipt.action_id
    return decision.decision_id

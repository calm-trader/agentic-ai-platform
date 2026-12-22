"""The system of record, and the questions policy asks it.

Invented data in a dictionary, so the app runs on a laptop. Replace ``Bank`` with a
client for your own system and keep ``BankFacts``: policy believes only what it answers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from causeway.contracts.facts import Fact, FactRequest
from causeway.gateway.facts import answer


@dataclass
class Fee:
    """One fee, and who was charged."""

    customer: str
    name: str
    email: str
    paid: Decimal
    refundable: bool


@dataclass
class Bank:
    """The system of record."""

    fees: dict[str, Fee] = field(
        default_factory=lambda: {
            "FEE-1001": Fee("CUS-1001", "Robin Vale", "robin@example.com", Decimal("35"), True),
            "FEE-1002": Fee("CUS-1002", "Sam Moss", "sam@example.com", Decimal("30"), False),
        }
    )
    refunds: dict[str, Decimal] = field(default_factory=dict)
    """Idempotency key to amount. The key makes a second attempt visible."""

    def fee(self, fee_id: str | None, customer: str | None) -> Fee | None:
        """The fee, only if it was charged to this customer."""
        found = self.fees.get(fee_id or "")
        return found if found is not None and found.customer == customer else None


class BankFacts:
    """Answers policy's questions from the bank's own records."""

    names = frozenset({"fee.within_refund_policy", "inside_information_barrier"})
    """The second is asked by the profile whenever deal information is involved. Nothing
    answers it yet, so an action that needs it is refused."""

    def __init__(self, bank: Bank) -> None:
        self._bank = bank

    def fetch(self, request: FactRequest) -> Fact | None:
        """Yes or no with the record that proves it. ``None`` means no record, and denies."""
        if request.name != "fee.within_refund_policy":
            return None
        fee = self._bank.fee(request.resource, request.subject)
        if fee is None:
            return None
        return answer(
            request, holds=fee.refundable, source="core-banking", ref=f"fee/{request.resource}"
        )

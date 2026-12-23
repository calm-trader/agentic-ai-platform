"""The system of record, and the questions policy asks it.

Invented data in a dictionary, so the app runs on a laptop. Replace ``Bank`` with a
client for your own system and keep ``BankFacts``: policy believes only what it answers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from threading import Lock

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


@dataclass(frozen=True)
class Refund:
    """Money given back for one fee."""

    fee_id: str
    amount: Decimal


@dataclass
class Bank:
    """The system of record."""

    fees: dict[str, Fee] = field(
        default_factory=lambda: {
            "FEE-1001": Fee("CUS-1001", "Robin Vale", "robin@example.com", Decimal("35"), True),
            "FEE-1002": Fee("CUS-1002", "Sam Moss", "sam@example.com", Decimal("30"), False),
        }
    )
    refunds: dict[str, Refund] = field(default_factory=dict)
    """By idempotency key, which makes a second attempt visible."""
    _one_at_a_time: Lock = field(default_factory=Lock, repr=False, compare=False)

    def fee(self, fee_id: str | None, customer: str | None) -> Fee | None:
        """The fee, only if it was charged to this customer."""
        found = self.fees.get(fee_id or "")
        return found if found is not None and found.customer == customer else None

    def refund(self, key: str, fee_id: str, amount: Decimal) -> bool:
        """Give money back, never more in total than was paid. ``False``: nothing happened.

        The sum and the write are one step, or two refunds at once would both see room.
        In your system that is one database transaction that locks the fee.
        """
        asked = Refund(fee_id, amount)
        with self._one_at_a_time:
            if key in self.refunds:
                return self.refunds[key] == asked  # the same request again: done already
            given = sum(r.amount for r in self.refunds.values() if r.fee_id == fee_id)
            if amount <= 0 or given + amount > self.fees[fee_id].paid:
                return False
            self.refunds[key] = asked
            return True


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

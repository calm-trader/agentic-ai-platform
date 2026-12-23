"""The system of record, and the questions policy asks it.

Invented data in a dictionary, so the app runs on a laptop. Replace ``Shop`` with a
client for your own system and keep ``ShopFacts``: policy believes only what it answers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from threading import Lock

from causeway.contracts.facts import Fact, FactRequest
from causeway.gateway.facts import answer


@dataclass
class Order:
    """One order, and who placed it."""

    customer: str
    name: str
    email: str
    paid: Decimal
    returnable: bool


@dataclass(frozen=True)
class Refund:
    """Money given back for one order."""

    order_id: str
    amount: Decimal


@dataclass
class Shop:
    """The system of record."""

    orders: dict[str, Order] = field(
        default_factory=lambda: {
            "ORD-1001": Order("CUS-1001", "Robin Vale", "robin@example.com", Decimal("40"), True),
            "ORD-1002": Order("CUS-1002", "Sam Moss", "sam@example.com", Decimal("90"), False),
        }
    )
    refunds: dict[str, Refund] = field(default_factory=dict)
    """By idempotency key, which makes a second attempt visible."""
    _one_at_a_time: Lock = field(default_factory=Lock, repr=False, compare=False)

    def order(self, order_id: str | None, customer: str | None) -> Order | None:
        """The order, only if it is this customer's."""
        found = self.orders.get(order_id or "")
        return found if found is not None and found.customer == customer else None

    def refund(self, key: str, order_id: str, amount: Decimal) -> bool:
        """Give money back, never more in total than was paid. ``False``: nothing happened.

        The sum and the write are one step, or two refunds at once would both see room.
        In your system that is one database transaction that locks the order.
        """
        asked = Refund(order_id, amount)
        with self._one_at_a_time:
            if key in self.refunds:
                return self.refunds[key] == asked  # the same request again: done already
            given = sum(r.amount for r in self.refunds.values() if r.order_id == order_id)
            if amount <= 0 or given + amount > self.orders[order_id].paid:
                return False
            self.refunds[key] = asked
            return True


class ShopFacts:
    """Answers policy's questions from the shop's own records."""

    names = frozenset({"order.in_return_window"})

    def __init__(self, shop: Shop) -> None:
        self._shop = shop

    def fetch(self, request: FactRequest) -> Fact | None:
        """Yes or no with the record that proves it. ``None`` means no record, and denies."""
        order = self._shop.order(request.resource, request.subject)
        if order is None:
            return None
        return answer(
            request, holds=order.returnable, source="shop", ref=f"order/{request.resource}"
        )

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
from causeway.templates import refund_amount, refund_fits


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
    customer: str = field(repr=False)
    requested_customer: str | None = field(repr=False)


@dataclass
class Shop:
    """The system of record."""

    orders: dict[str, Order] = field(
        default_factory=lambda: {
            "ORD-1001": Order("CUS-1001", "Robin Vale", "robin@example.com", Decimal("40"), True),
            "ORD-1003": Order("CUS-1002", "Sam Moss", "sam@example.com", Decimal("35"), True),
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

    def refund(
        self, key: str, order_id: str, amount: Decimal, customer: str | None = None
    ) -> bool:
        """Reverse a charge to its payer. An agent must also name that payer."""
        parsed = refund_amount(amount)
        if parsed is None or not key or not key.strip():
            return False
        amount = parsed
        with self._one_at_a_time:
            prior = self.refunds.get(key)
            if prior is not None:
                if prior.requested_customer != customer:
                    return False
                return (prior.order_id, prior.amount) == (order_id, amount)
            order = (self.orders.get(order_id) if customer is None
                     else self.order(order_id, customer))
            if order is None or order.returnable is not True:
                return False
            given = (r.amount for r in self.refunds.values() if r.order_id == order_id)
            if not order.customer or not refund_fits(order.paid, amount, given):
                return False
            self.refunds[key] = Refund(order_id, amount, order.customer, customer)
            return True


class ShopFacts:
    """Answers policy's questions from the shop's own records."""

    names = frozenset({"order.in_return_window"})

    def __init__(self, shop: Shop) -> None:
        self._shop = shop

    def fetch(self, request: FactRequest) -> Fact | None:
        """Yes or no with the record that proves it. ``None`` means no record, and denies."""
        if request.name not in self.names:
            return None
        order = self._shop.order(request.resource, request.subject)
        if order is None:
            return None
        return answer(
            request, holds=order.returnable, source="shop", ref=f"order/{request.resource}"
        )

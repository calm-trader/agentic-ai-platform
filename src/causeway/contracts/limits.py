"""Cumulative limits.

A per-action cap is easy to walk around: two payments of 40,000 each pass a
50,000 cap. A ``Limit`` adds up what already happened, and what is still in doubt,
over a window. The store checks it inside the same transaction that starts the
action, so two processes cannot both take the last of the headroom.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from enum import StrEnum

from ..errors import ConfigurationError


class LimitScope(StrEnum):
    """Whose activity is added up."""

    PRINCIPAL = "principal"
    SUBJECT = "subject"
    RESOURCE = "resource"
    TENANT = "tenant"


@dataclass(frozen=True, slots=True)
class Limit:
    """A ceiling on total amount or number of actions within a sliding window."""

    scope: LimitScope
    window: timedelta
    max_amount: Decimal | None = None
    max_count: int | None = None
    currency: str | None = None
    """The currency of ``max_amount``. Needed when the capability takes more than one, and
    then each of them needs a limit."""

    def __post_init__(self) -> None:
        if self.max_amount is None and self.max_count is None:
            raise ConfigurationError("a limit must bound an amount, a count, or both")
        if self.currency is not None and (self.max_amount is None or self.max_count is not None):
            raise ConfigurationError(
                "a currency belongs to an amount; a count is over all currencies, so give it a "
                "limit of its own"
            )
        if self.window <= timedelta(0):
            raise ConfigurationError("a window without length limits nothing")
        if self.max_count is not None and self.max_count <= 0:
            raise ConfigurationError("max_count must be at least 1; to forbid an action, deny it")
        if self.max_amount is not None and not (
            self.max_amount.is_finite() and self.max_amount > 0
        ):
            raise ConfigurationError("max_amount must be above 0; to forbid an action, deny it")


@dataclass(frozen=True, slots=True)
class LimitCheck:
    """A limit applied to one concrete key, ready for the store to test."""

    limit: Limit
    tenant: str
    capability: str
    key: str
    amount: Decimal | None
    currency: str | None

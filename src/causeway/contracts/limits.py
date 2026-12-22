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

    def __post_init__(self) -> None:
        if self.max_amount is None and self.max_count is None:
            raise ConfigurationError("a limit must bound an amount, a count, or both")


@dataclass(frozen=True, slots=True)
class LimitCheck:
    """A limit applied to one concrete key, ready for the store to test."""

    limit: Limit
    tenant: str
    capability: str
    key: str
    amount: Decimal | None
    currency: str | None

"""Cumulative limits.

A per-action cap is easy to walk around: two payments of 40,000 each pass a
50,000 cap. A ``Limit`` adds up what already happened, and what is still in doubt,
over a window. The store checks it inside the same transaction that starts the
action, so two processes cannot both take the last of the headroom.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from enum import StrEnum

from .. import strict
from ..errors import ConfigurationError
from .identity import Identity, party_key, person_key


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

    max_total: int | None = None
    of: str | None = None
    """A required, bounded integer to add up. Counts still count calls."""

    def __post_init__(self) -> None:
        if not isinstance(self.scope, LimitScope):
            strict.fail("limit.scope", "unknown scope: use a LimitScope")
        if self.currency is not None:
            object.__setattr__(self, "currency", Identity.currency(self.currency))
        if self.of is not None or self.max_total is not None:
            try:
                total = strict.integer(1)(self.max_total, "max_total")
                object.__setattr__(self, "max_total", total)
                object.__setattr__(self, "of", strict.text(self.of, "of"))
            except ConfigurationError:
                raise ConfigurationError(
                    'limit: missing argument or invalid total: write max_total=40, of="quantity"'
                ) from None
            if self.max_amount is not None:
                raise ConfigurationError(
                    "limit: money and units differ: give max_amount and max_total separate limits"
                )
        elif self.max_amount is None and self.max_count is None:
            raise ConfigurationError("limit: no bound: give max_amount, max_count or max_total")
        if self.currency is not None and (self.max_amount is None or self.max_count is not None):
            raise ConfigurationError(
                "a currency belongs to an amount; a count is over all currencies, so give it a "
                "limit of its own"
            )
        object.__setattr__(self, "window", strict.duration(self.window, "limit.window"))
        if self.max_count is not None:
            count = strict.integer(1)(self.max_count, "max_count")
            object.__setattr__(self, "max_count", count)
        if self.max_amount is not None and not (
            isinstance(self.max_amount, Decimal)
            and self.max_amount.is_finite() and self.max_amount > 0
        ):
            raise ConfigurationError("max_amount must be above 0; to forbid an action, deny it")


def limit_key(scope: LimitScope, value: str) -> str:
    """The one place that says whose activity counts together. The check, the action and the
    query all ask here, or a limit would refuse the very person it is for."""
    if scope is LimitScope.TENANT:
        return value
    return person_key(value) if scope is LimitScope.PRINCIPAL else party_key(value)


@dataclass(frozen=True, slots=True)
class LimitCheck:
    """A limit applied to one concrete key, ready for the store to test."""

    limit: Limit
    tenant: str
    capability: str | None
    """None asks for the money total across capabilities."""
    key: str
    amount: Decimal | None
    currency: str | None
    formerly: tuple[str, ...] = ()
    action_id: str | None = None
    """The proposal, to check a return before asking a person and again at start."""
    party: str | None = field(default=None, repr=False)
    """The proposal key for a subject limit. A direct store query can give just text."""

    def __post_init__(self) -> None:
        if self.currency is not None:
            object.__setattr__(self, "currency", Identity.currency(self.currency))

    @property
    def comparison_key(self) -> str:
        if self.limit.scope is LimitScope.SUBJECT and self.party is not None:
            return self.party
        return limit_key(self.limit.scope, self.key)

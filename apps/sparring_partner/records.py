"""The systems this application talks to, in memory and invented.

One ``ReviewDesk`` belongs to one built application. Nothing here is shared through
module state, so two platforms in one process do not see each other's cases.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Final

TENANT: Final = "fernway"
"""An invented company."""


@dataclass(slots=True)
class Case:
    """One model review case."""

    id: str
    model_id: str
    summary: str
    severity: str
    findings: tuple[str, ...]
    opened_by: str
    """Who asked for it. Nobody else may close it."""
    status: str = "open"
    closed_reason: str = ""


@dataclass(frozen=True, slots=True)
class Notice:
    """One message that reached a model's owner."""

    id: str
    channel: str
    model_id: str
    message: str


@dataclass(slots=True)
class ReviewDesk:
    """The case system, the message outbox, the validation register and the deployer.

    Each write is filed under the key the guard sends along. That is what lets a
    reconciler answer "did this land?" after a timeout.
    """

    cases: dict[str, Case] = field(default_factory=dict)
    notices: list[Notice] = field(default_factory=list)
    validations: dict[str, str] = field(default_factory=dict)
    """Model id to the validation record that currently stands."""
    production: dict[str, str] = field(default_factory=dict)
    """Model id to the validation record it was promoted on."""
    written: dict[str, str] = field(default_factory=dict)
    """Key to the id of what it wrote."""
    after_write: Callable[[], None] = lambda: None
    """Runs once a write has landed. A scenario uses it to lose the connection."""

    def wrote(self, key: str | None, record_id: str) -> None:
        """Note that a write landed, then hand control to whatever comes next."""
        if key is not None:
            self.written[key] = record_id
        self.after_write()


def synthetic_desk() -> ReviewDesk:
    """A desk with one validated model."""
    return ReviewDesk(validations={"churn-propensity-v4": "VAL-2291"})

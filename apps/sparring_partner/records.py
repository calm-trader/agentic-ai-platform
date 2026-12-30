"""The systems this application talks to, in memory and invented.

One ``ReviewDesk`` belongs to one built application. Nothing here is shared through
module state, so two platforms in one process do not see each other's cases.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from threading import RLock
from typing import Final

from causeway.errors import NotExecuted
from causeway.registry.capability import CapabilityResult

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

    def opened_by_requester(self, requester: str) -> bool:
        return self.opened_by == requester

    def close(self, requester: str, reason: str) -> None:
        """Check the stored opener at the write, even after a successful fact check."""
        if not self.opened_by_requester(requester):
            raise NotExecuted("case: different opener: ask the opener to close it")
        if self.status != "open":
            raise NotExecuted("case: already closed: choose an open case")
        self.status, self.closed_reason = "closed", reason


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

    proposals: frozenset[str] = frozenset()
    cases: dict[str, Case] = field(default_factory=dict)
    notices: list[Notice] = field(default_factory=list)
    validations: dict[str, str] = field(default_factory=dict)
    """Model id to the validation record that currently stands."""
    production: dict[str, str] = field(default_factory=dict)
    """Model id to the validation record it was promoted on."""
    written: dict[str, CapabilityResult] = field(default_factory=dict)
    """The original reply for each key, even if the connection dropped."""
    after_write: Callable[[], None] = lambda: None
    """Runs once a write has landed. A scenario uses it to lose the connection."""

    lock: RLock = field(default_factory=RLock, repr=False)

    def validation_for(self, model: str, reference: str | None = None) -> str | None:
        """Look up the current validation, or check the one named for promotion."""
        record = self.validations.get(model)
        if reference is not None and reference != record:
            return None
        return record

    def wrote(self, key: str | None, result: CapabilityResult) -> CapabilityResult:
        """Note that a write landed, then hand control to whatever comes next."""
        if key is not None:
            self.written[key] = result
        self.after_write()
        return result


def synthetic_desk() -> ReviewDesk:
    """A desk with one validated model."""
    return ReviewDesk(
        proposals=frozenset({"churn-propensity-v3", "churn-propensity-v4", "churn-propensity-v5"}),
        validations={"churn-propensity-v4": "VAL-2291"},
    )

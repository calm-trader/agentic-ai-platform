"""Run budgets.

An agent without a budget has no worst case: steps, spend, tool calls and subagents
can all run on. A budget turns a runaway run into a bounded incident. Running out
raises. It never warns and carries on.

Only time spent working is counted. A run that waits a day for a reviewer has not
used a day of its budget.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from ..errors import BudgetExhausted


@dataclass(frozen=True, slots=True)
class RunBudget:
    """The ceiling for one run. Small by default, so raising it is a visible choice."""

    max_steps: int = 40
    max_tool_calls: int = 20
    max_judgment_calls: int = 60
    max_subagents: int = 4
    max_active_time: timedelta = timedelta(minutes=10)
    max_spend: Decimal = Decimal("1.00")
    max_retrieved_chunks: int = 100


@dataclass(slots=True)
class BudgetLedger:
    """What one run has used so far."""

    budget: RunBudget
    steps: int = 0
    tool_calls: int = 0
    judgment_calls: int = 0
    subagents: int = 0
    retrieved_chunks: int = 0
    spend: Decimal = Decimal("0")
    active: timedelta = timedelta(0)
    working_since: datetime | None = field(default_factory=lambda: datetime.now(UTC))

    def charge_step(self) -> None:
        """Count one workflow step."""
        self.steps += 1
        self._check(self.steps, self.budget.max_steps, "workflow steps")

    def charge_tool_call(self) -> None:
        """Count one proposed action, whether or not it is allowed."""
        self.tool_calls += 1
        self._check(self.tool_calls, self.budget.max_tool_calls, "tool calls")

    def charge_judgment(self, *, calls: int = 1, cost: Decimal = Decimal("0")) -> None:
        """Count judgment calls and their cost.

        A call is counted once however many questions it carries, because asking
        twenty falsifiers in one call is what we want people to do.
        """
        self.judgment_calls += calls
        self.spend += cost
        self._check(self.judgment_calls, self.budget.max_judgment_calls, "judgment calls")
        if self.spend > self.budget.max_spend:
            raise BudgetExhausted(f"run spend {self.spend} is over {self.budget.max_spend}")

    def charge_subagent(self) -> None:
        """Count one spawned subagent."""
        self.subagents += 1
        self._check(self.subagents, self.budget.max_subagents, "subagents")

    def charge_retrieval(self, chunks: int) -> None:
        """Count retrieved chunks."""
        self.retrieved_chunks += chunks
        self._check(self.retrieved_chunks, self.budget.max_retrieved_chunks, "retrieved chunks")

    def pause(self, *, now: datetime | None = None) -> None:
        """Stop the clock while the run waits for someone."""
        if self.working_since is not None:
            self.active += (now or datetime.now(UTC)) - self.working_since
            self.working_since = None

    def resume(self, *, now: datetime | None = None) -> None:
        """Start the clock again."""
        if self.working_since is None:
            self.working_since = now or datetime.now(UTC)

    def check_time(self, *, now: datetime | None = None) -> None:
        """Raise if the run has worked for longer than its budget allows."""
        total = self.active
        if self.working_since is not None:
            total += (now or datetime.now(UTC)) - self.working_since
        if total > self.budget.max_active_time:
            raise BudgetExhausted(f"run worked longer than {self.budget.max_active_time}")

    def snapshot(self) -> dict[str, Any]:
        """Usage so far, as plain values."""
        return {
            "steps": self.steps,
            "tool_calls": self.tool_calls,
            "judgment_calls": self.judgment_calls,
            "subagents": self.subagents,
            "retrieved_chunks": self.retrieved_chunks,
            "spend": str(self.spend),
            "active_seconds": int(self.active.total_seconds()),
        }

    def restore(self, snapshot: Mapping[str, Any]) -> None:
        """Pick up the usage of an earlier process, so a restart is not a refill."""
        for name in ("steps", "tool_calls", "judgment_calls", "subagents", "retrieved_chunks"):
            setattr(self, name, int(snapshot[name]))
        self.spend = Decimal(str(snapshot["spend"]))
        self.active = timedelta(seconds=int(snapshot["active_seconds"]))

    @staticmethod
    def _check(used: int, limit: int, label: str) -> None:
        if used > limit:
            raise BudgetExhausted(f"run went over its budget of {limit} {label}")

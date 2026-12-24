"""Run budgets.

An agent without a budget has no worst case: steps, spend, tool calls and subagents
can all run on. A budget turns a runaway run into a bounded incident. Running out
raises. It never warns and carries on.

Only time spent working is counted. A run that waits a day for a reviewer has not
used a day of its budget.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from ..errors import BudgetExhausted

_COUNTS: Final = ("steps", "tool_calls", "judgment_calls", "subagents", "retrieved_chunks")


def _spend(snapshot: Mapping[str, Any]) -> Decimal:
    return Decimal(str(snapshot["spend"]))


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

    def meet(self, other: RunBudget) -> RunBudget:
        """The lower of each ceiling. A run that continues can be held tighter, never looser."""
        lower: dict[str, Any] = {
            f.name: min(getattr(self, f.name), getattr(other, f.name)) for f in fields(self)
        }
        return RunBudget(**lower)

    def as_json(self) -> dict[str, Any]:
        """Plain values, stored with the run."""
        plain = {f.name: getattr(self, f.name) for f in fields(self)}
        return {
            **plain,
            "max_active_time": int(self.max_active_time.total_seconds()),
            "max_spend": str(self.max_spend),
        }

    @staticmethod
    def from_json(raw: Mapping[str, Any]) -> RunBudget:
        """Read back what ``as_json`` wrote. A missing ceiling is an error, not a default."""
        stored: dict[str, Any] = {f.name: raw[f.name] for f in fields(RunBudget)}
        stored["max_active_time"] = timedelta(seconds=raw["max_active_time"])
        stored["max_spend"] = Decimal(raw["max_spend"])
        return RunBudget(**stored)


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
    keep: Callable[[], None] | None = field(default=None, repr=False)
    """Stores the usage. Every charge calls it before the work it pays for, so a process
    that dies during the work has still paid."""

    def _spent(self) -> None:
        if self.keep is not None:
            self.keep()

    def charge_step(self) -> None:
        """Count one workflow step."""
        self.steps += 1
        self._spent()
        self._check(self.steps, self.budget.max_steps, "workflow steps")

    def charge_tool_call(self) -> None:
        """Count one proposed action, whether or not it is allowed."""
        self.tool_calls += 1
        self._spent()
        self._check(self.tool_calls, self.budget.max_tool_calls, "tool calls")

    def charge_judgment(self, *, calls: int = 1, cost: Decimal = Decimal("0")) -> None:
        """Count judgment calls and their cost.

        A call is counted once however many questions it carries, because asking
        twenty falsifiers in one call is what we want people to do.
        """
        self.judgment_calls += calls
        self.spend += cost
        self._spent()
        self._check(self.judgment_calls, self.budget.max_judgment_calls, "judgment calls")
        if self.spend > self.budget.max_spend:
            raise BudgetExhausted(f"run spend {self.spend} is over {self.budget.max_spend}")

    def charge_subagent(self) -> None:
        """Count one spawned subagent."""
        self.subagents += 1
        self._spent()
        self._check(self.subagents, self.budget.max_subagents, "subagents")

    def charge_retrieval(self, chunks: int) -> None:
        """Count retrieved chunks."""
        self.retrieved_chunks += chunks
        self._spent()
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
        """Usage so far and the ceilings, as plain values."""
        working = datetime.now(UTC) - self.working_since if self.working_since else timedelta(0)
        return {
            "ceilings": self.budget.as_json(),
            "steps": self.steps,
            "tool_calls": self.tool_calls,
            "judgment_calls": self.judgment_calls,
            "subagents": self.subagents,
            "retrieved_chunks": self.retrieved_chunks,
            "spend": str(self.spend),
            # Up, so that no number of restarts gives time back.
            "active_seconds": math.ceil((self.active + working).total_seconds()),
        }

    @staticmethod
    def shared(
        stored: Mapping[str, Any], mine: Mapping[str, Any], since: Mapping[str, Any]
    ) -> dict[str, Any]:
        """``stored``, plus what this ledger used between ``since`` and ``mine``. All three
        are snapshots.

        The lower of the ceilings holds. Working time is the longer of the two: it is
        stored in whole seconds, and adding those up would round it up at every call.
        """
        lower = RunBudget.from_json(stored["ceilings"]).meet(RunBudget.from_json(mine["ceilings"]))
        return {
            **{name: stored[name] + mine[name] - since[name] for name in _COUNTS},
            "ceilings": lower.as_json(),
            "spend": str(_spend(stored) + _spend(mine) - _spend(since)),
            "active_seconds": max(stored["active_seconds"], mine["active_seconds"]),
        }

    def catch_up(self, total: Mapping[str, Any], mine: Mapping[str, Any]) -> None:
        """Add what others used, once ``total`` is on file and this ledger stood at
        ``mine``. It adds, so a charge another thread made meanwhile is not lost."""
        self.budget = self.budget.meet(RunBudget.from_json(total["ceilings"]))
        for name in _COUNTS:
            setattr(self, name, getattr(self, name) + total[name] - mine[name])
        self.spend += _spend(total) - _spend(mine)

    def restore(self, snapshot: Mapping[str, Any]) -> None:
        """Pick up the usage and the ceilings of an earlier process, so a restart is
        neither a refill nor a raise."""
        self.budget = self.budget.meet(RunBudget.from_json(snapshot["ceilings"]))
        for name in _COUNTS:
            setattr(self, name, int(snapshot[name]))
        self.spend = _spend(snapshot)
        self.active = timedelta(seconds=int(snapshot["active_seconds"]))
        self.working_since = None

    @staticmethod
    def _check(used: int, limit: int, label: str) -> None:
        if used > limit:
            raise BudgetExhausted(f"run went over its budget of {limit} {label}")

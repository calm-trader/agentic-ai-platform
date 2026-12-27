"""Run budgets.

An agent without a budget has no worst case: steps, model calls, tool calls and
subagents can all run on. A budget turns a runaway run into a bounded incident. Running
out raises. It never warns and carries on.

Everything here is something the platform counts itself. There is no ceiling in money: a
price is not a fact about a run. It changes, and the platform would have to be told each
time, so a run would stop too early or too late. Tokens are what a price is asked for, so
``max_model_tokens`` bounds the money as well. Work out the amount outside, from the
tokens in the evidence and the price list of that day.

Model calls and tokens are counted in the store by ``gateway.model_budget``, because the
guard asks a model too and knows nothing of this object. Only their ceilings are here.

Only time spent working is counted. A run that waits a day for a reviewer has not
used a day of its budget.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, datetime, timedelta
from functools import wraps
from typing import TYPE_CHECKING, Any, Final, ParamSpec, TypeVar, cast

from ..contracts.store import Store
from ..errors import BudgetExhausted, PolicyDenied, PublicCode, StoreUnavailable

if TYPE_CHECKING:
    from ..sdk.run import AgentRun

_P = ParamSpec("_P")
_R = TypeVar("_R")


def _timed(call: Callable[_P, _R]) -> Callable[_P, _R]:
    """One clock for a call, including any other run methods it uses."""
    @wraps(call)
    def measured(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        run = cast("AgentRun", args[0] if args else kwargs["run"])
        with run.budget._working():
            return call(*args, **kwargs)

    return measured


_COUNTS: Final = ("steps", "tool_calls", "subagents", "retrieved_chunks")


@dataclass(frozen=True, slots=True)
class RunBudget:
    """The ceiling for one run. Small by default, so raising it is a visible choice."""

    max_steps: int = 40
    max_tool_calls: int = 20
    max_model_calls: int = 100
    """Every call to any model: yours, the ones to the judge, and the guard's own."""
    max_model_tokens: int = 1_000_000
    """Read and written together. A call that nobody measured counts as the most it could
    have used. See ``ModelCard.max_call_tokens``."""
    max_subagents: int = 4
    max_active_time: timedelta = timedelta(minutes=10)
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
            "max_active_time": self.max_active_time // timedelta(seconds=1),
            "extra_microseconds": self.max_active_time.microseconds,
        }

    @staticmethod
    def from_json(raw: Mapping[str, Any]) -> RunBudget:
        """Read back what ``as_json`` wrote. A missing ceiling is an error, not a default."""
        stored: dict[str, Any] = {f.name: raw[f.name] for f in fields(RunBudget)}
        stored["max_active_time"] = timedelta(
            seconds=raw["max_active_time"], microseconds=raw.get("extra_microseconds", 0)
        )
        return RunBudget(**stored)


@dataclass(slots=True)
class BudgetLedger:
    """What one run has used so far."""

    budget: RunBudget
    steps: int = 0
    tool_calls: int = 0
    subagents: int = 0
    retrieved_chunks: int = 0
    active: timedelta = timedelta(0)
    working_since: datetime | None = None
    """The workflow runner owns this clock. Independent calls time themselves."""
    _call: threading.local = field(default_factory=threading.local, init=False, repr=False)
    _unpaid: timedelta = field(default=timedelta(0), init=False, repr=False)
    _unsure: tuple[dict[str, Any], timedelta] | None = field(default=None, init=False, repr=False)
    keep: Callable[[], None] | None = field(default=None, repr=False)
    """Stores the usage. Every charge calls it before the work it pays for, so a process
    that dies during the work has still paid."""

    _place: tuple[Store, str] | None = field(default=None, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def _bind(self, store: Store, run_id: str) -> None:
        """Leave the checkpoint to the workflow. All handles share a separate account."""
        self._place = store, f"{run_id}/tools"

    def _sync(
        self, count: str = "", amount: int = 0, *, elapsed: timedelta = timedelta(0),
    ) -> int:
        """Save the change. Returns the count as this change left it."""
        with self._lock:
            self._unpaid += elapsed
            if self._place is None:
                self._change(count, amount, self._unpaid)
                self._unpaid = timedelta(0)
                return getattr(self, count) if count else 0
            store, key = self._place
            while True:
                was = store.load_run(key)
                if self._unsure is not None:
                    expected, paid = self._unsure
                    if was == expected:  # The write landed and only its answer was lost.
                        self._unpaid -= paid
                    self._unsure = None
                # Do not apply a charge to this handle until its write wins.
                next_use = replace(self)
                if was is not None:
                    next_use._read(was)
                next_use._change(count, amount, self._unpaid)
                state = next_use._state()
                try:
                    saved = was == state or store.swap_run(key, state, was=was)
                except StoreUnavailable:
                    self._unsure = state, self._unpaid
                    raise
                if saved:
                    self._unpaid = timedelta(0)
                    self._read(state)
                    return state[count] if count else 0

    def _state(self) -> dict[str, Any]:
        return {
            "ceilings": self.budget.as_json(),
            **{name: getattr(self, name) for name in _COUNTS},
            "active_us": self.active // timedelta(microseconds=1),
            "since": None,  # Older ledgers shared a start across processes, even while idle.
        }

    def _read(self, state: Mapping[str, Any]) -> None:
        if "ceilings" not in state:  # Earlier stores kept just the tool counter here.
            limit = min(self.budget.max_tool_calls, state["max_tool_calls"])
            self.budget = replace(self.budget, max_tool_calls=limit)
            self.tool_calls = state["tool_calls"]
            return
        self.budget = self.budget.meet(RunBudget.from_json(state["ceilings"]))
        for name in _COUNTS:
            setattr(self, name, state[name])
        self.active = timedelta(microseconds=state["active_us"])

    def _change(self, count: str, amount: int, elapsed: timedelta) -> None:
        if count:
            setattr(self, count, getattr(self, count) + amount)
        self.active += elapsed

    @contextmanager
    def _working(self) -> Iterator[None]:
        if self.working_since is not None or getattr(self._call, "start", None) is not None:
            yield
            return
        self._call.start = datetime.now(UTC)
        try:
            yield
        finally:
            start = self._call.start
            del self._call.start
            # Do not replace an outcome with a failed write. The next sync pays it.
            with suppress(StoreUnavailable):
                self._sync(elapsed=self._duration(start))

    @staticmethod
    def _duration(start: datetime, now: datetime | None = None) -> timedelta:
        return max(timedelta(0), (now or datetime.now(UTC)) - start)

    def _charge(self, count: str = "", amount: int = 1) -> None:
        used = self._sync(count, amount)
        if self.keep is not None:
            self.keep()
        self.check_time()
        if count:
            # Not the count of now: another handle may have charged since, and then the call
            # that took the last place would be refused as well.
            limit = getattr(self.budget, f"max_{count}")
            label = "workflow steps" if count == "steps" else count.replace("_", " ")
            self._check(used, limit, label)

    def charge_step(self) -> None:
        """Count one workflow step."""
        self._charge("steps")

    def charge_tool_call(self) -> None:
        """Count one proposed action, whether or not it is allowed."""
        try:
            self._charge("tool_calls")
        except StoreUnavailable:
            refusal = PolicyDenied(PublicCode.UNAVAILABLE.value, reason_code="store_unavailable")
            refusal.public_code = PublicCode.UNAVAILABLE
            refusal.retryable = True
            raise refusal from None

    def check_in(self) -> None:
        """Checkpoint before a call charged by the model gateway."""
        self._charge()

    def charge_subagent(self) -> None:
        """Count one spawned subagent."""
        self._charge("subagents")

    def charge_retrieval(self, chunks: int) -> None:
        """Count retrieved chunks."""
        self._charge("retrieved_chunks", chunks)

    def pause(self, *, now: datetime | None = None) -> None:
        """Stop the clock while the run waits for someone."""
        start, self.working_since = self.working_since, None
        if start is not None:
            self._sync(elapsed=self._duration(start, now))

    def resume(self, *, now: datetime | None = None) -> None:
        """Start the clock again."""
        if self.working_since is None:
            self.working_since = now or datetime.now(UTC)

    def _elapsed(self, now: datetime | None = None) -> timedelta:
        start = self.working_since or getattr(self._call, "start", None)
        return self.active + self._duration(start, now) if start else self.active

    def check_time(self, *, now: datetime | None = None) -> None:
        """Raise if the run has worked for longer than its budget allows."""
        if self._elapsed(now) > self.budget.max_active_time:
            raise BudgetExhausted(
                f"run worked longer than {self.budget.max_active_time}: stop this run"
            )

    def snapshot(self) -> dict[str, Any]:
        """Usage so far and the ceilings, as plain values."""
        self._sync()
        return {
            "ceilings": self.budget.as_json(),
            **{name: getattr(self, name) for name in _COUNTS},
            "active_seconds": math.ceil(self._elapsed().total_seconds()),
        }

    def restore(self, snapshot: Mapping[str, Any]) -> None:
        """A workflow checkpoint can lag behind charges from other handles."""
        self.budget = self.budget.meet(RunBudget.from_json(snapshot["ceilings"]))
        for name in _COUNTS:
            setattr(self, name, max(getattr(self, name), int(snapshot[name])))
        self.active = timedelta(seconds=int(snapshot["active_seconds"]))
        self.working_since = None
        self._sync()

    @staticmethod
    def _check(used: int, limit: int, label: str) -> None:
        if used > limit:
            if limit == 1:
                label = label.removesuffix("s")
            raise BudgetExhausted(
                f"run: went over its budget of {limit} {label}: stop this run"
            )

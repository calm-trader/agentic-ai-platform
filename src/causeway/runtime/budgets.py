"""Run budgets.

An agent without a budget has no worst case: steps, model calls, tool calls and
subagents can all run on. A budget turns a runaway run into a bounded incident. Running
out raises. It never warns and carries on.

Tokens limit usage. To work out the cost, apply the price list for that day to the
usage in the evidence.

Model calls and tokens are counted in the store by ``gateway.model_budget``, because the
guard asks a model too and knows nothing of this object. Only their ceilings are here.

Only time spent working is counted. A run that waits a day for a reviewer has not
used a day of its budget.
"""

from __future__ import annotations

import copy
import math
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime, timedelta
from functools import wraps
from typing import TYPE_CHECKING, Any, Final, ParamSpec, TypeVar, cast

from .. import strict
from ..contracts.store import Store
from ..errors import BudgetExhausted, ContractViolation, PolicyDenied, PublicCode, StoreUnavailable
from ..ids import new_id
from ..life import signin as sessions

if TYPE_CHECKING:
    from ..sdk.run import AgentRun

_P = ParamSpec("_P")
_R = TypeVar("_R")


def _timed(call: Callable[_P, _R], *, charged: bool = True) -> Callable[_P, _R]:
    """One clock for a call, including any other run methods it uses."""
    @wraps(call)
    def measured(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        run = cast("AgentRun", args[0] if args else kwargs["run"])
        with run.budget._working(charged=charged):
            return call(*args, **kwargs)

    return measured


WORKING: ContextVar[BudgetLedger | None] = ContextVar("working", default=None)
"""The budget of the run whose call this is. The guard asks it before each start, whichever
way the call came in."""

_Account = tuple[Store, str]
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

    def __post_init__(self) -> None:
        for item in fields(self):
            value: int | timedelta
            if item.name == "max_active_time":
                value = strict.duration(self.max_active_time, item.name, zero=True)
            else:
                value = strict.integer(0)(getattr(self, item.name), item.name)
            object.__setattr__(self, item.name, value)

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


def observe_session(
    store: Store, run_id: str, signed_in: datetime | None, now: datetime, *,
    until: datetime | None = None, opening: bool = False, initial: Mapping[str, Any] | None = None,
) -> bool:
    """Keep the shortest end for one sign-in. A cleared end stays closed after a rewind."""
    key = f"{run_id}/tools"
    while True:
        was = store.load_run(key)
        answer, save = sessions.derive({**(initial or {}), **(was or {})}, signed_in, now,
                                       opening=opening, until=until)
        if save is None or store.swap_run(key, save, was=was):
            return answer == "admit"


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
    _interval: str = field(default="", init=False)
    _clocks: dict[str, int] = field(default_factory=dict, init=False)
    _closing: dict[str, int] = field(default_factory=dict, init=False)
    _local: dict[str, Any] = field(default_factory=dict, init=False)
    keep: Callable[[], None] | None = field(default=None, repr=False)
    """Stores the usage. Every charge calls it before the work it pays for, so a process
    that dies during the work has still paid."""

    _place: _Account | None = field(default=None, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    @classmethod
    def _for_run(cls, store: Store, run_id: str) -> BudgetLedger:
        state = store.load_run(f"{run_id}/tools")
        if not state:
            raise ContractViolation("run: no budget: begin the run first")
        budget = cls(RunBudget.from_json(state["ceilings"]))
        budget._bind(store, run_id)
        return budget

    def _bind(self, store: Store, run_id: str) -> None:
        """Leave the checkpoint to the workflow. All handles share a separate account."""
        self._place = store, f"{run_id}/tools"

    @staticmethod
    def _instant(now: datetime | None = None) -> int:
        return ((now or datetime.now(UTC)) - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(
            microseconds=1
        )

    def _sync(
        self, count: str = "", amount: int = 0, *, opening: str = "", closing: str = "",
        now: datetime | None = None,
    ) -> int:
        """Commit a count and the time through this instant together.

        Each interval stays in the account with its paid-through time until its owner
        closes it, so a write whose answer was lost is not paid twice. Only the owner
        pays: what a dead worker never wrote is waiting and not work.
        """
        with self._lock:
            instant = self._instant(now)
            if closing:
                self._closing.setdefault(closing, instant)
            own = self._interval or getattr(self._call, "interval", "")
            while True:
                was = self._place[0].load_run(self._place[1]) if self._place else self._local
                draft = copy.copy(self)
                if was:
                    draft._read(was)
                if count == "tool_calls" and draft.tool_calls > draft.budget.max_tool_calls:
                    # The first refusal is already paid for. Do not open another timer.
                    self._call.start, self._call.repeated = None, True
                    self._read(was or draft._state())
                    return draft.tool_calls
                state = {**(was or {}), **draft._state()}
                clocks = dict(state.get("clocks", {}))
                if opening and (start := getattr(self._call, "start", instant)) is not None:
                    clocks.setdefault(opening, start)
                for key in clocks.keys() & {own, *self._closing}:
                    through = max(clocks[key], self._closing.get(key, instant))
                    state["active_us"] += through - clocks[key]
                    clocks[key] = through
                    if key in self._closing:
                        del clocks[key]
                state["clocks"] = clocks
                if count:
                    state[count] += amount
                if self._place is None:
                    self._local = state
                elif was != state:
                    store, key = self._place
                    if not store.swap_run(key, state, was=was):
                        continue
                self._clocks = clocks
                if opening and opening == getattr(self._call, "interval", ""):
                    # Only the first charge opens a timer. A late reply cannot reopen it.
                    self._call.start = None
                self._closing.clear()
                self._read(state)
                return state[count] if count else 0

    def _state(self, *, active_seconds: int | None = None) -> dict[str, Any]:
        return {
            "ceilings": self.budget.as_json(),
            **{name: getattr(self, name) for name in _COUNTS},
            "active_us": self.active // timedelta(microseconds=1),
            **({"since": None} if active_seconds is None else {"active_seconds": active_seconds}),
        }

    def _read(self, state: Mapping[str, Any]) -> None:
        if "ceilings" not in state or "active_us" not in state:
            raise ContractViolation("budget: incomplete account: restore a current budget snapshot")
        self.budget = self.budget.meet(RunBudget.from_json(state["ceilings"]))
        for name in _COUNTS:
            setattr(self, name, max(getattr(self, name), state[name]))
        self.active = max(self.active, timedelta(microseconds=state["active_us"]))

    @contextmanager
    def _working(self, *, charged: bool = False) -> Iterator[None]:
        """Charged calls open their timer in the same write as their first charge."""
        if self.working_since is not None or getattr(self._call, "interval", None):
            if not charged:
                self.check_time()
            try:
                yield
            finally:
                with suppress(StoreUnavailable):
                    self._sync()  # the call may be the last thing this process does
            return
        key = new_id("work")
        self._call.interval = key
        self._call.start = self._instant()
        try:
            if not charged:
                self._sync(opening=key)
                self._check_elapsed()
            yield
        finally:
            # A lost close must not replace the receipt. Retry by id on the next write.
            try:
                with suppress(StoreUnavailable):
                    self._sync(opening=key, closing=key)
            finally:
                del self._call.interval, self._call.start

    def _charge(self, count: str = "", amount: int = 1) -> None:
        key = getattr(self._call, "interval", "")
        self._call.repeated = False
        used = self._sync(count, amount, opening=key)
        if self.keep is not None and not self._call.repeated:
            self.keep()
        self._check_elapsed()
        if count:
            # Not the count of now: another handle may have charged since, and then the call
            # that took the last place would be refused as well.
            limit = getattr(self.budget, f"max_{count}")
            if used > limit:
                label = count.replace("_", " ")
                if limit == 1:
                    label = label.removesuffix("s")
                raise BudgetExhausted(
                    f"run: went over its budget of {limit} {label}: stop this run"
                )

    def _paid(
        self, deadline: datetime, call: Callable[_P, _R], /, *args: _P.args, **kwargs: _P.kwargs,
    ) -> _R:
        """Hand the SDK's charge to exactly one guard entry, never to its callbacks."""
        token = WORKING.set(self)
        self._call.prepaid = deadline
        try:
            return call(*args, **kwargs)
        finally:
            self._call.prepaid = None
            WORKING.reset(token)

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
        strict.integer(0)(chunks, "chunks")
        self._charge("retrieved_chunks", chunks)

    def pause(self, *, now: datetime | None = None) -> None:
        """Stop the clock while the run waits for someone."""
        if self.working_since is not None:
            self.working_since = None
            try:
                self._sync(closing=self._interval, now=now)
            finally:
                self._interval = ""

    def resume(self, *, now: datetime | None = None) -> None:
        """Start the clock again."""
        if self.working_since is None:
            key = new_id("work")
            self._sync(opening=key, now=now)
            self._interval = key
            self.working_since = now or datetime.now(UTC)

    def check_time(self, *, now: datetime | None = None, save: bool = True) -> None:
        """Raise if the run has worked for longer than its budget allows.

        The store asks inside its own write, with ``save=False``."""
        if save:
            self._sync(now=now)
        self._check_elapsed(now)

    def _check_elapsed(self, now: datetime | None = None) -> None:
        own = self._interval or getattr(self._call, "interval", "")
        instant = self._instant(now)
        unpaid = timedelta(microseconds=max(0, instant - self._clocks.get(own, instant)))
        if self.active + unpaid > self.budget.max_active_time:
            raise BudgetExhausted(
                f"run worked longer than {self.budget.max_active_time}: stop this run"
            )

    def snapshot(self) -> dict[str, Any]:
        """Usage so far and the ceilings, as plain values."""
        self._sync()
        return self._state(active_seconds=math.ceil(self.active.total_seconds()))

    def restore(self, snapshot: Mapping[str, Any]) -> None:
        """A workflow checkpoint can lag behind charges from other handles."""
        self._read(snapshot)
        self.working_since = None
        self._interval = ""
        self._sync()

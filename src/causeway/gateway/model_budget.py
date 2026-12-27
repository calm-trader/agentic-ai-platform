"""How many model calls and tokens a run may use, and has used.

Kept in the store under the run's id, and not in an object that a caller hands over. So
every way to a model draws on the same number: an ordinary call, a fallback, a judge
asked by the application, the guard's own judge, a subagent, another process that holds
the run, and the process after a restart. A run that ``Platform.begin`` did not start has
no budget, and nothing is sent for it.

A call reserves the most its card says it can use *before* anything leaves. When it ends,
the reservation is replaced by what was really used. If nobody can say what was used, the
reservation stays: a call that failed, a reply without usage, a process that died. The
reservation is written together with ``model.called``, and what was used together with
the event that ends the call, so the counter and the chain cannot tell two stories.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

from ..canonical import digest
from ..contracts.store import EventDraft, Store
from ..errors import (
    BudgetExhausted,
    ConfigurationError,
    ContractViolation,
    LimitReached,
    PolicyDenied,
)

if TYPE_CHECKING:
    from ..sdk.app import Daily

MOST_BELIEVED: Final = 1_000_000_000
"""No single call uses this many tokens. A client that says so has not measured."""


@dataclass(frozen=True, slots=True)
class ModelUse:
    """What one run may use, and what it used so far."""

    tenant: str
    max_calls: int
    max_tokens: int
    person: str
    calls: int = 0
    """Every call that was started, whatever became of it."""
    tokens: int = 0
    """Tokens charged. For a call that is open or was never measured, the most it could use."""
    open_calls: int = 0
    """Started, and no end on record: still going, or lost with its process."""
    unmeasured_calls: int = 0
    """Ended, and nobody said what they used."""
    refused_calls: int = 0
    """Turned away before anything was sent. They use no tokens and count as calls, or
    asking until some model answers would be free, and would fill the store."""
    refusal_noted: bool = False
    """That the budget ran out is on record."""

    def check_calls(self) -> None:
        if self.calls + self.refused_calls >= self.max_calls:
            raise BudgetExhausted(f"run went over its budget of {self.max_calls} model calls")

    def reservation(self, most: int | None) -> int:
        """A card without a maximum needs everything the run has left."""
        self.check_calls()
        left = self.max_tokens - self.tokens
        wanted = left if most is None else most
        if wanted > left or left <= 0:
            raise BudgetExhausted(
                f"run went over its budget of {self.max_tokens} model tokens: "
                f"{max(left, 0)} are left, and "
                + (
                    "the card does not say max_call_tokens, so each call takes them all"
                    if most is None
                    else f"one call may use {most}"
                )
            )
        return wanted


def believable(count: object, *, least: int = 0) -> int | None:
    """``count`` if a client can have measured it, and ``None`` for unknown if not."""
    if isinstance(count, bool) or not isinstance(count, int):
        return None
    return count if least <= count <= MOST_BELIEVED else None


class ModelBudgets:
    """The model budgets of all runs in one store."""

    def __init__(self, store: Store, daily: Daily, clock: Callable[[], datetime]) -> None:
        self._store = store
        self._daily = daily
        self._clock = clock
        for name, limit in (("runs", daily.runs), ("model_tokens", daily.model_tokens)):
            if type(limit) is not int or limit < 1:
                raise ConfigurationError(
                    f"daily.{name}: invalid limit: give a positive integer"
                )

    def _day(self, person: str) -> str:
        day = self._clock().astimezone(UTC).date()
        return f"{person}/{day}/day"

    def _count(self, key: str, run_id: str) -> None:
        # Keep ids so two processes opening the same session take only one place.
        while True:
            was = self._store.load_run(key)
            state: dict[str, Any] = dict(was) if was is not None else {"runs": [], "tokens": 0}
            if run_id in state["runs"]:
                return
            if len(state["runs"]) >= self._daily.runs:
                raise LimitReached(
                    "daily.runs: no runs left for this person: wait until the next UTC day",
                    reason_code="daily_runs",
                )
            state["runs"] = [*state["runs"], run_id]
            if self._store.swap_run(key, state, was=was):
                return

    def _check_day(self, state: Mapping[str, Any] | None, wanted: int) -> None:
        used = state["tokens"] if state is not None else 0
        if used + wanted > self._daily.model_tokens:
            raise LimitReached(
                "daily.model_tokens: not enough tokens: wait until the next UTC day",
                reason_code="daily_tokens",
            )

    def check_fit(
        self, use: ModelUse, most: int | None, *, refused: EventDraft | None = None
    ) -> None:
        """Check without charging. Only record a refusal when no other model fits."""
        while True:
            try:
                wanted = use.reservation(most)
            except BudgetExhausted:
                if refused is None or self._say_once(refused.run_id, use, refused):
                    raise
                use = self.held(refused.run_id, tenant=refused.tenant)
                continue
            self._check_day(self._store.load_run(self._day(use.person)), wanted)
            return

    def _charge(self, key: str, change: int, *, alive: str | None = None) -> None:
        """Only a new reservation can be refused. Actual usage always counts."""
        if change == 0:
            return
        while True:
            was = self._store.load_run(key)
            if alive is not None:
                self._check_day(was, change)
            state: dict[str, Any] = dict(was) if was is not None else {"runs": [], "tokens": 0}
            state["tokens"] += change
            if self._store.swap_run(key, state, was=was, alive=alive):
                return

    @staticmethod
    def _key(run_id: str) -> str:
        """Beside the run's own checkpoint, which only its workflow may replace. No run id
        holds a slash, so no run can have this one."""
        return f"{run_id}/models"

    def use(self, run_id: str) -> ModelUse | None:
        """What a run may use and has used, or ``None`` if it was never begun."""
        raw = self._store.load_run(self._key(run_id))
        return None if raw is None else ModelUse(**raw)

    def open(
        self, run_id: str, *, tenant: str, principal_id: str | None, max_calls: int, max_tokens: int
    ) -> None:
        """Give a run its budget. A run that has one already can only get a lower one."""
        while True:
            was = self.use(run_id)
            person = digest([tenant, principal_id])
            now = ModelUse(tenant, max_calls, max_tokens, person)
            if was is None:
                self._count(self._day(person), run_id)
            else:
                if was.person != person:
                    raise ContractViolation("model budget: another owner: use a new run id")
                now = replace(
                    was,
                    max_calls=min(was.max_calls, max_calls),
                    max_tokens=min(was.max_tokens, max_tokens),
                )
            if now == was or self._swap(run_id, was, now):
                return

    def check_calls(self, run_id: str, *, tenant: str, refused: EventDraft) -> None:
        """Raise ``BudgetExhausted`` if the run has asked as often as it may."""
        while True:
            was = self.held(run_id, tenant=tenant)
            try:
                was.check_calls()
                return
            except BudgetExhausted:
                if self._say_once(run_id, was, refused):
                    raise

    def turn_away(self, run_id: str, *, event: EventDraft) -> None:
        """Count a call that a check refused, with the event that says so."""
        while True:
            was = self.held(run_id, tenant=event.tenant)
            if self._swap(run_id, was, replace(was, refused_calls=was.refused_calls + 1), event):
                return

    def held(self, run_id: str, *, tenant: str) -> ModelUse:
        """The budget of a run that was begun, for this tenant. Refuses any other."""
        use = self.use(run_id)
        if use is None or use.tenant != tenant:
            raise ContractViolation(
                "this run was not started with Platform.begin, so it has no model budget"
            )
        return use

    def reserve(
        self,
        run_id: str,
        *,
        tenant: str,
        most: int | None,
        called: Callable[[int], EventDraft],
        refused: EventDraft,
    ) -> tuple[int, str]:
        """Set aside what one call may use, and record the call. Returns how much.

        ``most`` is what the card says. ``None`` means that nobody said, and then the call
        gets everything that is left, because it might use it. Raises ``BudgetExhausted``
        if there is not enough. ``refused`` is written the first time only, or a loop would
        fill the store.
        """
        while True:
            was = self.held(run_id, tenant=tenant)
            try:
                wanted = was.reservation(most)
            except BudgetExhausted:
                if self._say_once(run_id, was, refused):
                    raise
                continue
            now = replace(
                was, calls=was.calls + 1, tokens=was.tokens + wanted, open_calls=was.open_calls + 1
            )
            day = self._day(was.person)
            self._charge(day, wanted, alive=run_id)
            try:
                if self._swap(run_id, was, now, called(wanted), alive=run_id):
                    return wanted, day
            except PolicyDenied:
                self._charge(day, -wanted)
                raise
            # Lost the race for the run. Give this reservation back before retrying.
            self._charge(day, -wanted)

    def settle(
        self,
        run_id: str,
        *,
        reserved: int,
        day: str,
        used: int | None,
        ended: Callable[[int], EventDraft],
    ) -> None:
        """Close a call: charge what it used, or all that was reserved if that is unknown.

        More than was reserved is charged in full. The card was wrong then, and the run
        pays for it at its next call.
        """
        charged = reserved if used is None else used
        # A reply after midnight belongs to the day on which the call left.
        self._charge(day, charged - reserved)
        while True:
            was = self.use(run_id)
            if was is None:
                raise ContractViolation("a call ended in a run that has no model budget")
            now = replace(
                was,
                tokens=was.tokens - reserved + charged,
                open_calls=was.open_calls - 1,
                unmeasured_calls=was.unmeasured_calls + (used is None),
            )
            if self._swap(run_id, was, now, ended(charged)):
                return

    def _say_once(self, run_id: str, was: ModelUse, refused: EventDraft) -> bool:
        """Record that the budget ran out, the first time only. ``False`` means that somebody
        changed the count meanwhile, so look again."""
        noted = replace(was, refusal_noted=True)
        return was.refusal_noted or self._swap(run_id, was, noted, refused)

    def _swap(
        self, run_id: str, was: ModelUse | None, now: ModelUse, event: EventDraft | None = None,
        *, alive: str | None = None,
    ) -> bool:
        before = None if was is None else asdict(was)
        return self._store.swap_run(
            self._key(run_id), asdict(now), was=before, event=event, alive=alive
        )

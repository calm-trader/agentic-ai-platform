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

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING

from .. import strict
from ..canonical import digest, utc
from ..contracts.store import EventDraft, ModelReservation, Store, model_day
from ..errors import (
    BudgetExhausted,
    ContractViolation,
    LimitReached,
)
from ..life import model as calls
from ..life.model import ModelUse as ModelUse

if TYPE_CHECKING:
    from ..sdk.app import Daily


class ModelBudgets:
    """The model budgets of all runs in one store."""

    def __init__(self, store: Store, daily: Daily, clock: Callable[[], datetime]) -> None:
        self._store = store
        self._daily = replace(
            daily, runs=strict.integer(1)(daily.runs, "daily.runs"),
            model_tokens=strict.integer(1)(daily.model_tokens, "daily.model_tokens"),
        )
        self._clock = clock

    def _day(self, person: str) -> str:
        return model_day(person, utc(self._clock()).date())

    def check_fit(self, use: ModelUse, most: int | None) -> None:
        """A preview for choosing a stand-in. Only the reservation can spend."""
        wanted = use.reservation(most)
        state = self._store.load_run(self._day(use.person))
        used = state["tokens"] if state is not None else 0
        if used + wanted > self._daily.model_tokens:
            raise LimitReached("daily.model_tokens: not enough tokens: wait until the next UTC day")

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
            if was is not None:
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

    def settle(self, run_id: str, *, event: EventDraft) -> None:
        """Submit one answer or refusal against the last saved account."""
        while True:
            was = self.held(run_id, tenant=event.tenant)
            if self._swap(run_id, was, None, event):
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
        model: ModelReservation,
        tentative: bool = False,
    ) -> int:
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
                if tentative or self._say_once(run_id, was, refused):
                    raise
                continue
            try:
                if self._swap(run_id, was, None, called(wanted), model=model):
                    return wanted
            except LimitReached as exc:
                if not tentative:
                    self.settle(run_id, event=replace(
                        refused, protected={"reason_code": exc.reason_code, "detail": str(exc)},
                    ))
                raise

    def _say_once(self, run_id: str, was: ModelUse, refused: EventDraft) -> bool:
        """Record that the budget ran out, the first time only. ``False`` means that somebody
        changed the count meanwhile, so look again."""
        return calls.notice(was) == "skip" or self._swap(run_id, was, None, refused)

    def _swap(
        self, run_id: str, was: ModelUse | None, now: ModelUse | None,
        event: EventDraft | None = None,
        *, model: ModelReservation | None = None,
    ) -> bool:
        before = None if was is None else calls.snapshot(was)
        return self._store.swap_run(
            self._key(run_id), calls.snapshot(now) if now else {}, was=before, event=event,
            model=model, daily_tokens=self._daily.model_tokens,
            opening=(self._day(now.person), self._daily.runs) if was is None and now else None,
        )

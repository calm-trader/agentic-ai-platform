"""Calls debit their reservation day. The first end settles it once."""
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from typing import Any, NamedTuple

from ..contracts.evidence import EventDomain, EvidenceEvent
from ..contracts.store import EventDraft, ModelReservation, model_day
from ..errors import BudgetExhausted, ContractViolation, NotSent
from . import Row, checked

CALLED, ANSWERED, REFUSED = "model.called", "model.answered", "model.refused"
TABLE = (
    Row("empty", CALLED, "reserved", "reserve", "Debit the day of the start.", {}),
    Row("empty", REFUSED, "refused", "local", "Refuse before sending.", {}),
    Row("reserved", ANSWERED, "answered", "measure", "Charge known usage.", {}),
    Row("reserved", REFUSED, "refused", "fault", "Only an unsent call is free.", {}),
    Row("reserved", "lose", "lost", "keep", "Charge the reservation once.", {"lost": True}),
    Row("lost", ANSWERED, "answered", "late", "Keep the late answer.", {"late": True}),
    Row("lost", REFUSED, "refused", "late", "Keep the late refusal.", {"late": True}),
)
_INDEX = checked(TABLE, {"empty", "reserved", "answered", "refused", "lost"},
                 {"reserve", "local", "measure", "fault", "keep", "late"})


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
    pending: dict[str, tuple[str, int]] = field(default_factory=dict)
    """Started, and no end on record: still going, or lost with its process."""
    unmeasured_calls: int = 0
    """Ended, and nobody said what they used."""
    refused_calls: int = 0
    """Turned away before anything was sent. They use no tokens and count as calls, or
    asking until some model answers would be free, and would fill the store."""
    refusal_noted: bool = False
    """That the budget ran out is on record."""

    @property
    def open_calls(self) -> int:
        return len(self.pending)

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


class Change(NamedTuple):
    account: dict[str, Any]
    event: EventDraft
    day: str | None = None
    debit: int = 0


def snapshot(use: ModelUse) -> dict[str, Any]:
    return asdict(use)


def display(use: ModelUse | None) -> dict[str, Any]:
    return dict(model_calls=use and use.calls, model_tokens=use and use.tokens,
                open_model_calls=use and use.open_calls,
                unmeasured_model_calls=use and use.unmeasured_calls)


def derive(last: Mapping[str, Any] | None) -> str:
    if not last:
        return "empty"
    if last.get("lost"):
        return "lost"
    if "reserved_tokens" in last or last.get("event_type") == CALLED:
        return "reserved"
    return "refused" if "public_code" in last else "answered"


def apply(account: Mapping[str, Any], event: EventDraft, last: Mapping[str, Any] | None,
          model: ModelReservation | None = None, *, loss: bool = False) -> Change:
    payload = dict(event.payload)
    call = payload.get("call_id", "")
    if not call and event.event_type != REFUSED:
        raise ContractViolation("model: missing call id: name the call")
    phase = derive(last)
    row = _INDEX.get((phase, "lose" if loss else event.event_type))
    if model and phase != "empty":
        raise ContractViolation("model: missing grant or reused id: reserve a new call")
    if not row or (row.requires == "local" and call):
        raise ContractViolation("call: missing or already closed: check its end")
    if (row.requires == "reserve") != (model is not None) or payload.keys() & {
        "late", "lost", "charged_tokens"
    }:
        raise ContractViolation("model: invalid charge: supply call facts only")
    use = ModelUse(**account)
    if row.requires == "local":
        if (event.protected or {}).get("reason_code") == BudgetExhausted.reason_code:
            use = replace(use, refusal_noted=True)
        else:
            use = replace(use, refused_calls=use.refused_calls + 1)
        return Change(snapshot(use), event)
    pending = dict(use.pending)
    day: str | None = None
    debit = 0
    charged = 0
    if model:
        debit = use.reservation(payload["reserved_tokens"])
        if type(debit) is not int or debit < 1 or call in pending:
            raise ContractViolation("model: wrong reservation: supply a positive amount once")
        day = model_day(use.person, model.day)
        pending[call] = day, debit
        use = replace(use, calls=use.calls + 1)
    elif row.requires != "late":
        if call not in pending:
            raise ContractViolation("model: no open call: check the original call id")
        day, reserved = pending.pop(call)
        counts = payload if row.requires == "measure" else event.protected or {}
        read, wrote = counts.get("input_tokens"), counts.get("output_tokens")
        unknown = read is None or wrote is None
        known = (read or 0) + (wrote or 0)
        charged = max(reserved, known) if unknown or row.requires != "measure" else known
        if row.requires == "fault" and counts.get("reason_code") == NotSent.reason_code:
            charged, unknown = 0, False
        debit = charged - reserved
        use = replace(use, unmeasured_calls=use.unmeasured_calls + unknown)
    if row.requires == "late":
        # An answer can outlive disposal. Keep its open facts without restoring content.
        event = replace(event, protected=None)
    if not model:
        payload.update(charged_tokens=charged, **row.changes)
    return Change(snapshot(replace(use, tokens=use.tokens + debit, pending=pending)),
                  replace(event, payload=payload), day, debit)


def account_key(event: EventDraft) -> str | None:
    return f"{event.run_id}/models" if event.event_type in {CALLED, ANSWERED, REFUSED} else None


def open_calls(events: Iterable[Mapping[str, Any]]) -> tuple[str, ...]:
    calls = {e["call_id"]: derive(e) for e in events if e.get("call_id")}
    return tuple(call for call, phase in calls.items() if phase == "reserved")


def shown(events: Iterable[EvidenceEvent]) -> set[tuple[str, str]]:
    return {(e.run_id, e.payload["call_id"]) for e in events if e.event_type == ANSWERED}


def exposure(event: EvidenceEvent, answered: set[tuple[str, str]]) -> str | None:
    if event.event_type != CALLED:
        return None
    if event.subject_ref and (event.run_id, event.payload["call_id"]) in answered:
        return "shown_to_model"
    return "may_have_been_shown_to_model"


def notice(use: ModelUse) -> str:
    return "skip" if use.refusal_noted else "record"


def measured(event: EventDraft, counts: Mapping[str, Any]) -> EventDraft:
    if event.event_type == REFUSED:
        return replace(event, protected={**(event.protected or {}), **counts})
    return replace(event, payload={**event.payload, **counts})

def lost(account: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(account["pending"])


def loss(run_id: str, tenant: str, actor: str, subject: str | None,
         start: Mapping[str, Any]) -> EventDraft:
    return EventDraft(
        EventDomain.MODEL, REFUSED, run_id, tenant, actor,
        {**{k: start[k] for k in ("call_id", "model_id", "purpose")}, "public_code": "unavailable"},
        protected={"reason_code": "usage_lost"}, subject_ref=subject,
    )


def opening(was: Mapping[str, Any] | None, state: Mapping[str, Any]) -> None:
    if was is None:
        if any(state.get(k) for k in ("calls", "tokens", "pending", "unmeasured_calls",
                                      "refused_calls", "refusal_noted")):
            raise ContractViolation("model: wrong opening: start with an empty account")
    elif not state or dict(state) != {
        **was, "max_calls": min(was["max_calls"], state["max_calls"]),
        "max_tokens": min(was["max_tokens"], state["max_tokens"]),
    }:
        raise ContractViolation("model: event missing: record the call with the charge")

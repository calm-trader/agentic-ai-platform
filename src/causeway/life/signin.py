"""The newest sign-in keeps its shortest deadline. Expiry is permanent."""
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from ..errors import ContractViolation
from . import Row, checked

TABLE = (
    Row("empty live closed", "open", "live", "newer", "Accept a later sign-in.", {}),
    Row("live", "limit", "live", "same", "Keep the earlier deadline.", {}),
    Row("live closed", "expire", "closed", "due", "Remember expiry.", {"end": None}),
)
_INDEX = checked(TABLE, {"empty", "live", "closed"}, {"newer", "same", "due"})
Slot = tuple[datetime, datetime | None]


def sign_in_time(signed_in: datetime | None) -> datetime:
    # Without a timestamp a restart cannot establish a later sign-in.
    return signed_in.astimezone(UTC) if signed_in else datetime.min.replace(tzinfo=UTC)


def apply(held: Slot | None, event: str, stamp: datetime, end: datetime | None) -> Slot:
    phase = "empty" if not held else "live" if held[1] else "closed"
    row = _INDEX.get((phase, event))
    if not row or (held and ((stamp <= held[0]) if row.requires == "newer" else stamp != held[0])):
        raise ContractViolation("session: stale sign-in: use the newest session")
    if row.requires == "same" and held and held[1]:
        end = min(held[1], end or held[1])
    return stamp, row.changes.get("end", end)


def derive(account: Mapping[str, Any], signed_in: datetime | None, now: datetime, *,
           opening: bool = False, until: datetime | None = None,
           ) -> tuple[str, dict[str, Any] | None]:
    stamp = sign_in_time(signed_in)
    held = account.get("session")
    if not held and until is None:
        return "admit", None
    if not held or stamp > held[0]:
        if not opening:
            return "refuse", None
        current = apply(held, "open", stamp, until or datetime.max.replace(tzinfo=UTC))
    elif stamp < held[0]:
        return "refuse", None
    elif held[1] is None:
        return "expired", None
    else:
        current = apply(held, "limit", stamp, until)
    if current[1] is None or now >= current[1]:
        current = apply(current, "expire", stamp, None)
    return ("admit" if current[1] else "expired",
            {**account, "session": current} if current != held else None)


def close(account: Mapping[str, Any], stamp: datetime, automatic: bool) -> str:
    held = account.get("session")
    if not held:
        return "ignore" if automatic else "close"
    if stamp != held[0]:
        return "ignore"
    return "ignore" if automatic and held[1] is not None else "close"


def validate(previous: Mapping[str, Any], state: Mapping[str, Any]) -> None:
    held, requested = previous.get("session"), state.get("session")
    if requested == held:
        return
    if requested is None:
        raise ContractViolation("session: missing sign-in: retain the last session")
    stamp, end = requested
    event = "open" if not held or stamp > held[0] else "limit" if end else "expire"
    if apply(held, event, stamp, end) != requested:
        raise ContractViolation("session: extended deadline: keep the earlier end")

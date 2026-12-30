"""One retention decision for a record and all the detail that belongs to it."""
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import NamedTuple

from ..errors import ContractViolation, EvidenceChainBroken
from . import Row, checked

_LIVE = "kept held due"
TABLE = (
    Row("empty", "record", "kept", "record", "Keep the original.", {}),
    Row(_LIVE, "cover", "held", "hold", "A covering hold remains.", {}),
    Row(_LIVE, "wait", "kept", "work", "Work or review is open.", {}),
    Row(_LIVE, "retain", "kept", "term", "The retention period has not ended.", {}),
    Row(_LIVE, "age", "due", "eligible", "No hold, work or term remains.", {"operation": "erase"}),
    Row("due", "erase", "cleaning", "disposal", "Clean the journal and free pages.", {}),
    Row("cleaning", "retain", "cleaning", "linked", "Linked text remains.", {}),
    Row("cleaning", "clean", "clean", "folded", "The working store is clean.", {}),
)
_INDEX = checked(TABLE, {"empty", "kept", "held", "due", "cleaning", "clean"},
                 {r.requires for r in TABLE})


def apply(state: str, event: str, facts: set[str]) -> Row:
    row = _INDEX.get((state, event))
    if not row or row.requires not in facts:
        raise ContractViolation("custody: missing facts or invalid change: check the ledger")
    return row


class Answer(NamedTuple):
    kind: str
    reference: str
    state: str
    reason: str
    since: datetime
    until: datetime | None
    locations: tuple[str, ...]

    def words(self) -> str:
        end = f" Retain through {self.until.isoformat()}." if self.until else ""
        sites = ", ".join(self.locations) or "none in this store"
        return (f"{self.kind} {self.reference} {self.state} since {self.since.isoformat()}. "
                f"{self.reason}{end} Text may remain in {sites}.")


@dataclass(frozen=True)
class Decision:
    answer: Answer
    next: str


def standing(kind: str, key: str, at: datetime, now: datetime, *,
             holds: Iterable[datetime] = (), work: str = "", until: datetime | None = None,
             disposed: datetime | None = None, cleaning: bool = False,
             linked: Iterable[str] = (),
             durable: bool = True, cutoff: datetime | None = None, selected: bool = True,
             terms: Iterable[tuple[datetime, str | None, int | None]] = ()) -> Decision:
    """An earlier clock or a new schedule can change eligibility, never undo disposal."""
    row = apply("empty", "record", {"record"})
    copies = ("older backups",) if durable else ()
    locations = ("working store", *copies)
    since = at
    reason = ""
    if disposed is not None:
        row = apply("due", "erase", {"disposal"})
        since, until = disposed, None
        locations = ("journal", "free pages", *copies) if cleaning else copies
        refs = tuple(linked)
        if refs:
            row = apply(row.target, "retain", {"linked"})
            locations = ("working store", *locations)
            reason = f"{row.sentence} {', '.join(refs)}."
        elif not cleaning:
            row = apply(row.target, "clean", {"folded"})
    else:
        holds = tuple(holds)
        if holds:
            row = apply(row.target, "cover", {"hold"})
            since, until = max(at, min(holds)), None
        elif work:
            row = apply(row.target, "wait", {"work"})
            reason, until = work, None
        elif until is None or now <= until:
            row = apply(row.target, "retain", {"term"})
            if until is None:
                reason = "No end to retention is recorded."
        else:
            row = apply(row.target, "age", {"eligible"})
            since = until
    selected = selected and (cutoff is None or all(t < cutoff for t, _, _ in terms))
    return Decision(Answer(kind, key, row.target, reason or row.sentence, since, until, locations),
                    row.changes.get("operation", "leave") if selected else "leave")


def check_kept_long_enough(
    retention_class: str, days: Mapping[str, int | None], *, before: datetime, now: datetime
) -> None:
    """Refuse to dispose of a class before its shortest time is over, or without one."""
    period = days.get(retention_class)
    if period is None:
        raise ContractViolation(
            f"nobody has said how long {retention_class!r} is kept, so nothing of it is disposed of"
        )
    if (now - before).days < period:
        raise ContractViolation(
            f"{retention_class!r} is kept for {days[retention_class]} days; use an earlier cutoff"
        )


def minimum(prior: str | None, rule: str | None, *plans: Mapping[str, int | None]) -> str:
    terms = [plan[rule] for plan in plans if rule is not None and rule in plan]
    if prior == "keep" or not terms or None in terms:
        return "keep"
    return str(max(int(prior or 0), *(n for n in terms if n is not None)))


def deadline(terms: Iterable[tuple[datetime, str | None, int | None]]) -> datetime | None:
    ends = []
    for at, pinned, days in terms:
        if pinned is None:
            raise EvidenceChainBroken("custody: missing minimum: restore the verified store")
        if days is None or pinned == "keep":
            return None
        try:
            ends.append(at + timedelta(days=max(days, int(pinned))))
        except OverflowError:
            return None
    return max(ends)


def hold(active: bool, exists: bool, name: str) -> str:
    if active:
        return "repeat" if exists else "insert"
    if not exists:
        raise ContractViolation(f"there is no such hold {name!r} to lift")
    return "delete"


class Ledger:
    """Fold changes in chain order. A clock correction cannot lift a hold."""
    def __init__(self) -> None:
        self.holds: dict[tuple[str, str, str], datetime] = {}
        self.removed: dict[tuple[str, str], datetime] = {}

    def change(self, key: tuple[str, str, str], active: bool, at: datetime) -> None:
        op = hold(active, key in self.holds, key[2])
        if op == "insert":
            self.holds[key] = at
        elif op == "delete":
            del self.holds[key]

    def erase(self, kind: str, keys: Iterable[str], at: datetime) -> None:
        for key in keys:
            if (kind, key) in self.removed:
                raise EvidenceChainBroken("custody: repeated disposal: check the ledger")
            self.removed[kind, key] = at

"""The run owns its steps. Only an explicit pause gives up the worker."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from ..errors import ContractViolation, PolicyDenied
from . import Row, checked

if TYPE_CHECKING:
    from ..contracts.evidence import EvidenceEvent
    from ..contracts.store import EventDraft


class RunStatus(StrEnum):
    """Where a run is."""

    RUNNING = "running"
    WAITING = "waiting"
    """For a person, or for a system of record to come back. Resumable."""
    BLOCKED = "blocked"
    """Reconcile an uncertain action or read an expired token's source, then resume."""
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(slots=True)
class RunState:
    """The state of one run. Everything here is written to the store."""

    run_id: str
    workflow_id: str
    workflow_version: str
    status: RunStatus
    current_step: str
    owner: dict[str, Any]
    """Who and what the run is for. A resume must present the same."""
    data: dict[str, Any] = field(default_factory=dict)
    budget: dict[str, Any] = field(default_factory=dict)
    pending: dict[str, Any] | None = None
    """The action being waited for, and a digest of what the step asked."""
    error: str | None = None
    history: list[str] = field(default_factory=list)
    graph: str = ""
    revision: int = 0
    allowed: list[str] | None = None
    case: str = ""
    earlier: list[str] = field(default_factory=list)
    save_id: str = ""

    @property
    def pending_action_id(self) -> str | None:
        """The action this run waits for, if any."""
        return self.pending["action_id"] if self.pending else None

    @property
    def pending_approval_id(self) -> str | None:
        """The approval this run waits for, if any."""
        return self.pending.get("approval_id") if self.pending else None

    def as_json(self) -> dict[str, Any]:
        """Plain values for the store."""
        return {
            **{name: getattr(self, name) for name in self.__slots__},
            "status": self.status.value,
        }

    @staticmethod
    def from_json(raw: Mapping[str, Any], *, run_id: str = "") -> RunState:
        """Rebuild a state the store returned. After a disposal only the status is left."""
        blank = {"run_id": run_id, "workflow_id": "", "workflow_version": "", "current_step": ""}
        return RunState(**{**blank, "owner": {}, **raw, "status": RunStatus(raw["status"])})


_LIVE = "plain running waiting blocked"
TABLE = (
    Row("empty", "begin", "plain", "identity", "Issue the first handle.", {}),
    Row("plain", "run.started", "running", "entry", "Take the first step.", {}),
    Row("waiting blocked", "run.resumed", "running", "entry", "Take the saved step.", {}),
    Row("plain running", "save", "=", "same", "Keep this worker.", {}),
    Row("running", "run.paused", "waiting", "pause", "Wait for a reply.", {"allowed": None}),
    Row("running", "run.block", "blocked", "pause", "Wait for settlement.", {"allowed": None}),
    Row("plain running", "run.failed", "failed", "end", "Record a failure.",
        {"pending": None, "allowed": None}),
    Row(_LIVE, "run.cancel", "cancelled", "end", "Close outstanding work.",
        {"pending": None, "allowed": None, "error": "cancelled"}),
    Row("plain running", "run.finished", "completed", "settled", "Finish after settlement.",
        {"pending": None, "allowed": None}),
    Row("completed cancelled failed", "erase", "erased", "final", "Keep only the end.", {}),
)
_INDEX = checked(TABLE, {"empty", "plain", "erased", *RunStatus},
                 {"identity", "entry", "same", "pause", "end", "settled", "final"})
_FINAL = {s for s, e in _INDEX if e == "erase"} | {"erased"}
_EVENTS = {r.event for r in TABLE if r.event.startswith("run.")}
_PUBLIC = {"run.block": "run.paused", "run.cancel": "run.failed"}
START = "run.started"
BLOCK = "run.block"
WAIT = "run.paused"
RESUME = "run.resumed"
HELD = "workflow: another worker holds this run: wait or close the run"


def apply(phase: str, event: str) -> Row:
    row = _INDEX.get((phase, event))
    if not row:
        raise ContractViolation(f"checkpoint: cannot {event} from {phase}: read the saved run")
    return row


def derive(raw: Mapping[str, Any] | None, *, known: bool = True) -> str:
    if raw is None:
        return apply("empty", "begin").target if known else "empty"
    value = raw.get("status")
    if value is None and not ({"workflow_id", "owner"} & raw.keys()):
        return "plain"  # A separate account or an opaque application checkpoint.
    if type(value) is not str or value not in RunStatus._value2member_map_:
        raise ContractViolation("checkpoint: unknown status: supply a run event")
    if value in _FINAL and len(raw) == 1:
        return apply(value, "erase").target
    return "plain" if value == "running" and not raw.get("workflow_id") else value


def next_work(raw: Mapping[str, Any] | None) -> str:
    phase = derive(raw)
    if phase in _FINAL:
        return "closed"
    if phase == "running":
        return "held"
    return "continue" if phase == "plain" else "resume"


def enter(run_id: str, raw: Mapping[str, Any] | None, owner: dict[str, Any],
          workflow: str = "", version: str = "", step: str = "", **values: Any) -> RunState:
    if raw is None:
        phase = apply("plain", START).target if workflow else "running"
        return RunState(run_id, workflow, version, RunStatus(phase), step, owner, **values)
    todo = next_work(raw)
    if todo == "held":
        raise PolicyDenied(HELD)
    if workflow:
        raise ContractViolation(f"run {run_id} has already started; resume it")
    if todo != "resume":
        raise ContractViolation(f"run {run_id} is {raw['status']}")
    return change(RunState.from_json(raw), "run.resumed", error=None)


def change(state: RunState, event: str, **updates: Any) -> RunState:
    row = apply(derive(state.as_json()), event)
    return replace(state, status=RunStatus(row.target), **updates, **row.changes)


def close(raw: Mapping[str, Any] | None, run_id: str, cancel: bool) -> tuple[str, dict[str, Any]]:
    old = raw or {}
    event = "run.cancel" if cancel or old.get("workflow_id") else "run.finished"
    row = apply(derive(raw), event)
    return event, {**old, "run_id": run_id, "revision": old.get("revision", 0) + 1,
                   "status": row.target, **row.changes}


def request(raw: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in raw.items() if k != "status"}


def checkpoint(raw: Mapping[str, Any] | None, facts: Mapping[str, Any],
               event: EventDraft | None) -> tuple[Mapping[str, Any], EventDraft | None]:
    """Derive the destination again under the lock. No destination is accepted as input."""
    phase = derive(raw)
    row = apply(phase, event.event_type if event else "save")
    target = ("running" if phase == "plain" else phase) if row.target == "=" else row.target
    if "status" in facts or (event and "status" in event.payload):
        raise ContractViolation("checkpoint: unexpected status: supply only the event and facts")
    if row.requires == "entry" and not facts.get("workflow_id"):
        raise ContractViolation("checkpoint: missing workflow: start with its first step")
    if row.requires == "same" and raw and any(
        raw.get(k) != facts.get(k) for k in ("workflow_id", "workflow_version", "graph", "case")
    ):
        raise ContractViolation("checkpoint: changed workflow: keep the original definition")
    if event and row.requires != "entry":
        event = replace(event, event_type=_PUBLIC.get(row.event, row.event),
                        payload={**event.payload, "status": target})
    updates = {k: v for k, v in row.changes.items() if k in facts or v is not None}
    return {**facts, "status": target, **updates}, event


def write_plan(raw: Mapping[str, Any]) -> str:
    phase = derive(raw)
    if phase not in _FINAL:
        return "save"
    if raw.get("pending") is not None:
        raise ContractViolation("checkpoint: pending work: clear it before closing")
    return "settle" if raw["status"] == "completed" else "close"


def erase(raw: Mapping[str, Any]) -> dict[str, str] | None:
    return {"status": raw["status"]} if (derive(raw), "erase") in _INDEX else None


def check_step(capability: str, *limits: Any, state: Mapping[str, Any] | None) -> None:
    for held in (*limits, (state or {}).get("allowed")):
        if held is not None and capability not in held:
            raise PolicyDenied(
                "this step does not declare that capability", reason_code="undeclared_in_step"
            )


def check_rejoin(raw: Mapping[str, Any], run_id: str) -> None:
    if "owner" not in raw:
        if raw.get("run_id") == run_id and derive(raw) == "cancelled":
            raise ContractViolation(f"run {run_id} has ended by cancellation")
        raise ContractViolation(f"run {run_id} has ended, and its state was disposed of")


def append_policy(kind: str) -> str:
    return ("start" if kind == START else "paired") if kind in _EVENTS else "free"


def history(events: Sequence[EvidenceEvent]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for e in events:
        if e.event_type == "delegation.minted":
            result.setdefault("status", "plain")
        if e.event_type not in _EVENTS:
            continue
        row = next(r for r in TABLE if r.event == e.event_type)
        result["status"] = e.payload.get("status", row.target)
        if row.event == START:
            result["started_at"] = e.recorded_at
        if row.target in _FINAL:
            result["finished_at"] = e.recorded_at
    return result


def outcome(state: RunState) -> str:
    return "run.failed" if state.error else "run.finished"

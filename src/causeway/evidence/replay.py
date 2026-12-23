"""Reading the ledger back: one run, one incident package, one person's history.

The test for evidence is not "are there logs?" but "can someone who was not there say
what happened?". These three functions are that someone's starting point.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final

from ..contracts.evidence import EventDomain, EvidenceEvent
from ..contracts.risk import RiskTier
from ..contracts.store import EventDraft, Store
from ..errors import ContractViolation, EvidenceChainBroken
from . import events as names

_ACTION_STATUS: Final = {
    names.ACTION_PROPOSED: "proposed",
    names.APPROVAL_REQUESTED: "waiting",
    names.ACTION_STARTED: "started",
    names.ACTION_SUCCEEDED: "succeeded",
    names.ACTION_UNVERIFIED: "unverified",
    names.ACTION_UNKNOWN: "unknown",
    names.ACTION_NOT_EXECUTED: "not_executed",
    names.ACTION_STALE: "stale",
    names.POLICY_DENIED: "denied",
}
_MAY_HAVE_HAPPENED: Final = frozenset({"started", "succeeded", "unverified", "unknown"})


@dataclass(slots=True)
class RunReconstruction:
    """What the open ledger says about one run, grouped for reading."""

    run_id: str
    tenant: str | None = None
    principal_id: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    status: str = "unknown"
    actions: dict[str, dict[str, Any]] = field(default_factory=dict)
    """By action id: its open facts and last known ``status``."""
    decisions: list[dict[str, Any]] = field(default_factory=list)
    approvals: list[dict[str, Any]] = field(default_factory=list)
    judgments: list[dict[str, Any]] = field(default_factory=list)
    models: list[dict[str, Any]] = field(default_factory=list)
    retrievals: list[dict[str, Any]] = field(default_factory=list)
    disclosures: list[dict[str, Any]] = field(default_factory=list)
    timeline: list[EvidenceEvent] = field(default_factory=list)

    @property
    def possible_side_effects(self) -> tuple[str, ...]:
        """Actions that changed something or may have. Doubt counts as yes. A read
        changes nothing, so it is not here; ``history_for`` says who read what."""
        return tuple(
            key
            for key in self._with_status(_MAY_HAVE_HAPPENED)
            if _can_have_side_effect(self.actions[key])
        )

    @property
    def to_reconcile(self) -> tuple[str, ...]:
        """Actions whose outcome nobody has confirmed. Do not retry these blindly."""
        return self._with_status(frozenset({"started", "unverified", "unknown"}))

    def _with_status(self, statuses: frozenset[str]) -> tuple[str, ...]:
        return tuple(key for key, item in self.actions.items() if item["status"] in statuses)


def reconstruct(store: Store, run_id: str) -> RunReconstruction:
    """Rebuild one run from the chain.

    Verifies first. A story told from a broken chain would be worse than none,
    because it would look reliable.
    """
    store.verify()
    run = RunReconstruction(run_id=run_id)
    groups = {
        "judgment": run.judgments,
        "model": run.models,
        "retrieval": run.retrievals,
        "disclosure": run.disclosures,
        "human": run.approvals,
        "policy": run.decisions,
    }
    started: set[str] = set()
    for event in store.events(run_id=run_id):
        run.timeline.append(event)
        run.tenant = run.tenant or event.tenant
        entry = {"event_type": event.event_type, "action_id": event.action_id, **event.payload}
        match event.event_type:
            case names.RUN_STARTED:
                run.started_at = event.recorded_at
                run.status = "running"
            case names.RUN_PAUSED:
                run.status = "paused"
            case names.RUN_RESUMED:
                run.status = "running"
            case names.RUN_FINISHED:
                run.finished_at = event.recorded_at
                run.status = str(event.payload.get("status", "finished"))
            case names.RUN_FAILED:
                run.finished_at = event.recorded_at
                run.status = str(event.payload.get("status", "failed"))
        group = groups.get(event.event_type.split(".", 1)[0])
        if group is not None:
            group.append(entry)
        if event.action_id is not None:
            action = run.actions.setdefault(event.action_id, {"status": "unknown"})
            if event.event_type == names.ACTION_STARTED:
                started.add(event.action_id)
            _apply_to_action(action, event, started=event.action_id in started)
    run.principal_id = _principal(store, run.timeline)
    return run


def _apply_to_action(action: dict[str, Any], event: EvidenceEvent, *, started: bool) -> None:
    if event.event_type == names.ACTION_RECONCILED:
        action["status"] = "succeeded" if event.payload.get("landed") else "not_executed"
    elif event.event_type == names.POLICY_DENIED and (
        started or _outlives_a_refusal(action["status"], event)
    ):
        return
    elif event.event_type in _ACTION_STATUS:
        action["status"] = _ACTION_STATUS[event.event_type]
    if event.event_type.startswith("tool."):
        action.update(event.payload)


def _outlives_a_refusal(status: str, event: EvidenceEvent) -> bool:
    """Whether the action stands although an attempt at it was refused.

    An approval survives a fact service that was down. And of two processes that resume
    one action, the loser records a refusal while the winner has started it.
    """
    return status == "stale" or (status == "waiting" and event.payload.get("retryable") is True)


def _can_have_side_effect(action: Mapping[str, Any]) -> bool:
    tier = action.get("risk_tier")
    return tier is None or RiskTier(tier).has_side_effect


_ACCESS_LOG: Final = frozenset({names.PROTECTED_READ, names.EVIDENCE_EXPORTED})


def forensic_package(
    store: Store, run_id: str, *, reader: str, reason: str, include_protected: bool = False
) -> dict[str, Any]:
    """One self-contained export of a run, for an incident or an audit sample.

    Making it is recorded, with who and why. With ``include_protected`` every
    restricted payload is read through ``Store.protected``, so each read is recorded
    too. The reasons in earlier access records are left out: including them would
    double the log with each package.

    A package from a broken chain is still made, and says so. An investigator needs
    it most then.
    """
    if not reader.strip() or not reason.strip():
        raise ContractViolation("a forensic package needs a reader and a reason")
    error: str | None = None
    try:
        store.verify()
    except EvidenceChainBroken as exc:
        error = str(exc)
    head = store.head()
    run_events = store.events(run_id=run_id)
    if not run_events:
        raise ContractViolation(f"there is no evidence for run {run_id!r}")
    store.append(
        EventDraft(
            domain=EventDomain.HUMAN,
            event_type=names.EVIDENCE_EXPORTED,
            run_id=run_id,
            tenant=run_events[0].tenant,
            actor=reader,
            payload={
                "format": "forensic-package",
                "event_count": len(run_events),
                "include_protected": include_protected,
            },
            protected={"reason": reason},
        )
    )
    exported = []
    for event in run_events:
        entry = {f.name: getattr(event, f.name) for f in dataclasses.fields(event)}
        entry["event_hash"] = event.event_hash
        if include_protected and event.protected_ref and event.event_type not in _ACCESS_LOG:
            try:
                entry["protected"] = store.protected(
                    event.protected_ref, reader=reader, reason=reason
                )
            except (ContractViolation, EvidenceChainBroken) as exc:
                entry["protected_unavailable"] = str(exc)
        exported.append(entry)
    return {
        "run_id": run_id,
        "chain_intact": error is None,
        "integrity_error": error,
        "chain_head": {"sequence": head.sequence, "event_hash": head.event_hash},
        "event_count": len(exported),
        "events": exported,
    }


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    """One time a person's data was, or may have been, seen or sent."""

    at: datetime
    kind: str
    """``accessed``, ``may_have_accessed``, ``shown_to_model``, ``reviewed``,
    ``disclosed``, ``may_have_been_disclosed`` or ``evidence_read``."""
    on_behalf_of: str
    """The person or service responsible: the principal, the reviewer or the reader.

    ``queue:<name>`` means the people who work that review queue. An item waiting there
    can be seen by any of them, and the platform records votes, not looks."""
    run_id: str
    event_type: str
    sequence: int
    capability: str | None = None
    purpose: str | None = None
    action_id: str | None = None
    protected_ref: str | None = None
    """Where the detail is, such as who received a disclosure."""


_HISTORY: Final = {
    names.ACTION_STARTED: "may_have_accessed",
    names.ACTION_SUCCEEDED: "accessed",
    names.ACTION_UNVERIFIED: "accessed",
    names.RETRIEVAL_PERFORMED: "accessed",
    names.MEMORY_READ: "accessed",
    names.MODEL_CALLED: "shown_to_model",
    names.APPROVAL_REQUESTED: "may_have_accessed",
    names.VOTE_CAST: "reviewed",
    names.EMERGENCY_REVIEW_OPENED: "may_have_accessed",
    names.DISCLOSURE_RECORDED: "disclosed",
    names.PROTECTED_READ: "evidence_read",
}
_SETTLES: Final = frozenset(
    {names.ACTION_SUCCEEDED, names.ACTION_UNVERIFIED, names.ACTION_NOT_EXECUTED}
)
_SHOWN_TO_A_QUEUE: Final = frozenset({names.APPROVAL_REQUESTED, names.EMERGENCY_REVIEW_OPENED})
"""Anyone who works that queue may have opened the item, and opening it is not recorded."""
_ACTOR_IS_THE_PERSON: Final = frozenset({names.VOTE_CAST, names.PROTECTED_READ})


def history_for(store: Store, subject_ref: str) -> tuple[HistoryEntry, ...]:
    """Who saw or received this person's data, oldest first.

    ``subject_ref`` comes from ``events.subject_ref``. An action that started and never
    reported back is listed as ``may_have_accessed``. A proposal or a denial is not
    listed, because nobody received anything. A disclosure recorded as uncertain says
    so until the action is reconciled. Reviewers are listed when their vote is
    on an action about this person.

    It is as complete as the events are: an access outside the guard, or an event
    written without a ``subject_ref``, is not here.
    """
    store.verify()
    about = store.events(subject_ref=subject_ref)
    actions = {e.action_id for e in about if e.action_id is not None}
    seen = {e.sequence for e in about}
    runs = {run_id: store.events(run_id=run_id) for run_id in {e.run_id for e in about}}
    votes = [
        e
        for run in runs.values()
        for e in run
        if e.event_type == names.VOTE_CAST and e.action_id in actions and e.sequence not in seen
    ]
    events = sorted([*about, *votes], key=lambda e: e.sequence)
    principals = {run_id: _principal(store, run) for run_id, run in runs.items()}
    reconciled = {
        e.action_id: bool(e.payload.get("landed"))
        for e in events
        if e.event_type == names.ACTION_RECONCILED
    }
    settled = {
        e.action_id
        for e in events
        if e.event_type in _SETTLES
        or (e.event_type == names.ACTION_RECONCILED and not e.payload.get("landed"))
    }
    entries = []
    for event in events:
        kind = _HISTORY.get(event.event_type)
        if kind is None or (
            event.event_type == names.ACTION_STARTED and event.action_id in settled
        ):
            continue
        if event.payload.get("certain") is False:
            landed = reconciled.get(event.action_id)
            if landed is False:
                continue
            if landed is None:
                kind = "may_have_been_disclosed"
        person = event.actor
        if event.event_type in _SHOWN_TO_A_QUEUE:
            person = f"queue:{event.payload.get('queue', 'unknown')}"
        elif event.event_type not in _ACTOR_IS_THE_PERSON:
            person = principals[event.run_id] or event.actor
        entries.append(
            HistoryEntry(
                at=event.recorded_at,
                kind=kind,
                on_behalf_of=person,
                run_id=event.run_id,
                event_type=event.event_type,
                sequence=event.sequence,
                capability=event.payload.get("capability"),
                purpose=event.payload.get("purpose"),
                action_id=event.action_id,
                protected_ref=event.protected_ref,
            )
        )
    return tuple(entries)


def _principal(store: Store, run: Sequence[EvidenceEvent]) -> str | None:
    """Who a run acted for.

    Taken from a stored action when there is one, because an event's actor may be the
    agent's service or the guard. A run that never acted has only its start event.
    """
    for event in run:
        if event.event_type == names.ACTION_PROPOSED and event.action_id is not None:
            return store.action(event.action_id).intent.principal_id
    return next((e.actor for e in run if e.event_type == names.RUN_STARTED), None)

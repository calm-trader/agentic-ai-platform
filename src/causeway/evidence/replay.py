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
from ..contracts.identity import Principal, check_reader
from ..contracts.risk import RiskTier
from ..contracts.store import EventDraft, Store
from ..errors import ContractViolation, EvidenceChainBroken
from . import events as names
from .view import whole

_ACTION_STATUS: Final = {
    names.ACTION_PROPOSED: "proposed",
    names.APPROVAL_REQUESTED: "waiting",
    names.ACTION_STARTED: "started",
    names.ACTION_SUCCEEDED: "succeeded",
    names.ACTION_PART_DONE: "part_done",
    names.ACTION_UNVERIFIED: "unverified",
    names.ACTION_UNKNOWN: "unknown",
    names.ACTION_NOT_EXECUTED: "not_executed",
    names.ACTION_STALE: "stale",
    names.POLICY_DENIED: "denied",
    names.ACTION_DUPLICATE: "duplicate",
}
"""A ``duplicate`` is the same request again. It did nothing itself: its
``original_action_id`` names the action that may have."""
_MAY_HAVE_HAPPENED: Final = frozenset(
    {"started", "succeeded", "part_done", "unverified", "unknown"}
)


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
    def open_model_calls(self) -> tuple[str, ...]:
        """Calls to a model that started and have no end on record: still going, or lost. A
        latency is only known for the others, so count these with it, or an outage in
        which nothing answers looks fast."""
        ended = {item.get("call_id") for item in self.models if "latency_ms" in item}
        return tuple(
            item["call_id"]
            for item in self.models
            if item["event_type"] == names.MODEL_CALLED and item["call_id"] not in ended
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
    for event in _verified(store, run_id):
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
    run.principal_id = _principal(run.timeline)
    return run


def _verified(store: Store, run_id: str | None = None) -> list[EvidenceEvent]:
    """Every event of the verified chain, or those of one run.

    The filter is here and not in the query. A query may use an index, and whoever can
    write the database can empty an index and leave the chain, and so the anchor, whole.
    """
    store.verify()
    return _of_run(store.events(), run_id)


def _of_run(events: Sequence[EvidenceEvent], run_id: str | None) -> list[EvidenceEvent]:
    return [event for event in events if run_id is None or event.run_id == run_id]


def _apply_to_action(action: dict[str, Any], event: EvidenceEvent, *, started: bool) -> None:
    if event.event_type == names.ACTION_RECONCILED:
        landed = event.payload.get("landed")
        # Older events carried a count only after a person settled a list.
        settled = event.payload.get(
            "settled_by_person", "items_done" in event.payload and "items" not in event.payload
        )
        if not settled and event.payload.get("verified", True) is not True:
            action["status"] = "unverified"
        elif landed == "part_done":
            action["status"] = "part_done"
        else:
            action["status"] = "succeeded" if landed else "not_executed"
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
    store: Store,
    run_id: str,
    *,
    reader: Principal,
    reason: str,
    include_protected: bool = False,
) -> dict[str, Any]:
    """One self-contained export of a run, for an incident or an audit sample.

    Making it is recorded, with who and why. Somebody of another tenant is refused. With
    ``include_protected`` every restricted payload is read through ``Store.protected``, so
    each read is recorded too. The reasons in earlier access records are left out:
    including them would double the log with each package.

    A package from a broken chain is still made, and says so. An investigator needs
    it most then.
    """
    store = whole(store)
    check_reader(reader)
    if not reason.strip():
        raise ContractViolation("a forensic package needs a reader and a reason")
    error: str | None = None
    try:
        store.verify()
    except EvidenceChainBroken as exc:
        error = str(exc)
    head = store.head()
    run_events = _of_run(store.events(), run_id)
    if not run_events:
        raise ContractViolation(f"there is no evidence for run {run_id!r}")
    if run_events[0].tenant != reader.tenant:
        store.append(names.reader_refused(reader, run_id=run_id, tenant=run_events[0].tenant))
        raise ContractViolation("this run belongs to another tenant")
    store.append(
        EventDraft(
            domain=EventDomain.HUMAN,
            event_type=names.EVIDENCE_EXPORTED,
            run_id=run_id,
            tenant=run_events[0].tenant,
            actor=reader.id,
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
    """``accessed``, ``may_have_accessed``, ``shown_to_model``,
    ``may_have_been_shown_to_model``, ``opened_for_review``, ``reviewed``, ``disclosed``,
    ``may_have_been_disclosed`` or ``evidence_read``."""
    on_behalf_of: str
    """The person or service responsible: the principal, the reviewer or the reader.

    ``queue:<name>`` means the people who work that review queue. An item waiting there
    may have been seen by any of them. Whoever opened it through
    ``HumanDecisionService.look`` is listed by name as well."""
    run_id: str
    event_type: str
    sequence: int
    capability: str | None = None
    purpose: str | None = None
    action_id: str | None = None
    protected_ref: str | None = None
    """Where the detail is, such as who received a disclosure."""
    model_id: str | None = None
    """Which model was sent the data, for a call to a model."""
    model_version: str | None = None
    provider: str | None = None


_HISTORY: Final = {
    names.ACTION_STARTED: "may_have_accessed",
    names.ACTION_SUCCEEDED: "accessed",
    names.ACTION_PART_DONE: "accessed",
    names.ACTION_UNVERIFIED: "accessed",
    names.RETRIEVAL_PERFORMED: "accessed",
    names.MEMORY_READ: "accessed",
    names.MODEL_CALLED: "may_have_been_shown_to_model",
    names.APPROVAL_REQUESTED: "may_have_accessed",
    names.PACKET_OPENED: "opened_for_review",
    names.VOTE_CAST: "reviewed",
    names.EMERGENCY_REVIEW_OPENED: "may_have_accessed",
    names.DISCLOSURE_RECORDED: "disclosed",
    names.PROTECTED_READ: "evidence_read",
}
_SETTLES: Final = frozenset(
    {names.ACTION_SUCCEEDED, names.ACTION_PART_DONE, names.ACTION_UNVERIFIED,
     names.ACTION_NOT_EXECUTED}
)
_SHOWN_TO_A_QUEUE: Final = frozenset({names.APPROVAL_REQUESTED, names.EMERGENCY_REVIEW_OPENED})
"""Anyone who works that queue may have seen the item, on a screen that reads the store
itself. An opening through ``HumanDecisionService.look`` has its own event."""
_ACTOR_IS_THE_PERSON: Final = frozenset(
    {names.VOTE_CAST, names.PROTECTED_READ, names.PACKET_OPENED}
)
_NOBODY_NAMED: Final = {
    names.MODEL_CALLED: "may_have_been_shown_to_model",
    names.MEMORY_READ: "may_have_accessed",
}
"""A run about nobody in particular can still act on somebody's record. What its model saw
after that may be about them, and its events cannot say."""


def history_for(store: Store, subject_ref: str) -> tuple[HistoryEntry, ...]:
    """Who saw or received this person's data, oldest first.

    ``subject_ref`` comes from ``events.subject_ref``. An action that started and never
    reported back is listed as ``may_have_accessed``. A proposal or a denial is not
    listed, because nobody received anything. A disclosure recorded as uncertain says
    so until a confirmed disclosure supplies the details. Each release keeps the time
    and sequence of its first record. A call to a model is ``shown_to_model`` once it answers.
    Without an answer it may have arrived or not. Reviewers are listed when their vote is
    on an action about this person. A search or a note that gave nothing back is left out.

    Everything comes from the chain ``verify`` has just checked. The table of actions is
    not asked, because it is not in the chain and anyone who can write it could name
    somebody else.

    It is as complete as the events are: an access outside the guard, or an event
    written without a ``subject_ref``, is not here.
    """
    chain = _verified(store)
    about = [e for e in chain if e.subject_ref == subject_ref]
    actions = {e.action_id for e in about if e.action_id is not None}
    seen = {e.sequence for e in about}
    first = {e.run_id: e.sequence for e in reversed(about)}
    runs: dict[str, list[EvidenceEvent]] = {run_id: [] for run_id in first}
    for event in chain:
        if event.run_id in runs:
            runs[event.run_id].append(event)
    proposers = {
        e.action_id: e.actor for e in chain if e.event_type == names.ACTION_PROPOSED
    }
    votes = [
        e
        for run in runs.values()
        for e in run
        if e.event_type == names.VOTE_CAST and e.action_id in actions and e.sequence not in seen
    ]
    unnamed = [
        e
        for run_id, run in runs.items()
        for e in run
        if e.event_type in _NOBODY_NAMED
        and e.subject_ref is None
        and e.sequence > first[run_id]
    ]
    events = sorted([*about, *votes, *unnamed], key=lambda e: e.sequence)
    principals = {run_id: _principal(run) for run_id, run in runs.items()}
    reconciled = {
        e.action_id: bool(e.payload.get("landed"))
        for e in events
        if e.event_type == names.ACTION_RECONCILED and e.payload.get("landed") is not None
    }
    settled = {
        e.action_id
        for e in events
        if e.event_type in _SETTLES
        or (e.event_type == names.ACTION_RECONCILED and e.payload.get("landed") is False)
    }
    answered = {
        _call_id(e) for e in chain if e.event_type == names.MODEL_ANSWERED
    }
    confirmed = {
        e.action_id: e
        for e in events
        if e.event_type == names.DISCLOSURE_RECORDED and e.action_id is not None
        and e.payload.get("certain") is True
    }
    told: set[str] = set()
    entries = []
    for event in events:
        kind = _HISTORY.get(event.event_type)
        if kind is None or (
            event.event_type == names.ACTION_STARTED and event.action_id in settled
        ):
            continue
        if _came_back_empty(event):
            continue
        if event.subject_ref is None:
            kind = _NOBODY_NAMED.get(event.event_type, kind)
        elif event.event_type == names.MODEL_CALLED and _call_id(event) in answered:
            kind = "shown_to_model"
        detail = event
        if event.event_type == names.ACTION_STARTED and reconciled.get(event.action_id):
            kind = "accessed"
        if event.event_type == names.DISCLOSURE_RECORDED:
            # A lookup can confirm delivery without confirming which fields went out.
            if event.action_id is not None:
                if event.action_id in told:
                    continue
                told.add(event.action_id)
                detail = confirmed.get(event.action_id, event)
            if detail.payload.get("certain") is False:
                if reconciled.get(event.action_id) is False:
                    continue
                kind = "may_have_been_disclosed"
        person = event.actor
        if event.event_type in _SHOWN_TO_A_QUEUE:
            person = f"queue:{event.payload.get('queue', 'unknown')}"
        elif event.event_type not in _ACTOR_IS_THE_PERSON:
            person = proposers.get(event.action_id) or principals[event.run_id] or event.actor
        entries.append(
            HistoryEntry(
                at=event.recorded_at,
                kind=kind,
                on_behalf_of=person,
                run_id=event.run_id,
                event_type=event.event_type,
                sequence=event.sequence,
                capability=detail.payload.get("capability"),
                purpose=detail.payload.get("purpose"),
                action_id=event.action_id,
                protected_ref=detail.protected_ref,
                model_id=event.payload.get("model_id"),
                model_version=event.payload.get("model_version"),
                provider=event.payload.get("provider"),
            )
        )
    return tuple(entries)


def _call_id(event: EvidenceEvent) -> str:
    """What joins the end of a model call to its start."""
    return str(event.payload["call_id"])


def _came_back_empty(event: EvidenceEvent) -> bool:
    """Whether a search or a note gave nothing, so that nobody received anything."""
    payload = event.payload
    match event.event_type:
        case names.MEMORY_READ:
            return "public_code" in payload or payload.get("returned_count") == 0
        case names.RETRIEVAL_PERFORMED:
            return payload.get("returned") == 0
    return False


def _principal(run: Sequence[EvidenceEvent]) -> str | None:
    """Who a run acted for.

    A proposal says it best, because the guard writes the person into it. A run that never
    acted has the minted envelope or the start of its workflow. The actor of any other
    event may be the agent's service or the guard.
    """
    for wanted in (names.ACTION_PROPOSED, names.DELEGATION_MINTED, names.RUN_STARTED):
        for event in run:
            if event.event_type == wanted:
                return event.actor
    return None


@dataclass(frozen=True, slots=True)
class HiddenValues:
    """How often one person's agents wrote protected values nobody had shown them."""

    principal_id: str
    tenant: str
    subject_ref: str | None
    times: int
    runs: int
    last_at: datetime


def hidden_values_written(store: Store) -> tuple[HiddenValues, ...]:
    """Possible guessing, per person and subject over all runs, most frequent first.

    Nothing was refused and the agent was told nothing, so this list is the only sign.
    One or two are usually a value the person typed in. A long row is worth a question.
    """
    found: dict[tuple[str, str, str | None], list[EvidenceEvent]] = {}
    for event in _verified(store):
        if event.event_type == names.HIDDEN_VALUE_WRITTEN:
            key = (event.actor, event.tenant, event.subject_ref)
            found.setdefault(key, []).append(event)
    rows = [
        HiddenValues(
            principal_id=actor,
            tenant=tenant,
            subject_ref=ref,
            times=len(group),
            runs=len({event.run_id for event in group}),
            last_at=group[-1].recorded_at,
        )
        for (actor, tenant, ref), group in found.items()
    ]
    return tuple(sorted(rows, key=lambda row: (-row.times, row.principal_id)))

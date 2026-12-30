"""Reading the ledger back: one run, one incident package, one person's history.

The test for evidence is not "are there logs?" but "can someone who was not there say
what happened?". These three functions are that someone's starting point.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final

from .. import strict
from ..contracts.evidence import EventDomain, EvidenceEvent
from ..contracts.identity import Principal, check_reader
from ..contracts.store import EventDraft, Store
from ..errors import ContractViolation, EvidenceChainBroken
from ..life import action as life
from ..life import model as calls
from ..life import run as runs
from . import events as names
from .view import snapshot, whole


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
        return life.effects(self.actions)

    @property
    def open_model_calls(self) -> tuple[str, ...]:
        """Calls with a reservation and no recorded end."""
        return calls.open_calls(self.models)

    @property
    def to_reconcile(self) -> tuple[str, ...]:
        """Actions with an open outcome. Do not retry these blindly.

        A delivery that a person confirmed stays here until its check ends, or until its
        details are erased.
        """
        return life.effects(self.actions, open_only=True)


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
    chain = snapshot(store).events
    for event in _of_run(chain, run_id):
        run.timeline.append(event)
        run.tenant = run.tenant or event.tenant
        entry = {"event_type": event.event_type, "action_id": event.action_id, **event.payload}
        group = groups.get(event.event_type.split(".", 1)[0])
        if group is not None:
            group.append(entry)
    life.history(chain, run_id, run.actions)
    run.principal_id = life.principal(run.timeline)
    return dataclasses.replace(run, **runs.history(run.timeline))


def _of_run(events: Sequence[EvidenceEvent], run_id: str) -> list[EvidenceEvent]:
    return [event for event in events if event.run_id == run_id]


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
    strict.boolean(include_protected, "include_protected")
    store = whole(store)
    check_reader(reader)
    if not reason.strip():
        raise ContractViolation("a forensic package needs a reader and a reason")
    sample = snapshot(store, forensic=True)
    run_events = _of_run(sample.events, run_id)
    unreadable = [(seq, tenant) for seq, run, tenant in sample.unreadable if run == run_id]
    tenants = {event.tenant for event in run_events}
    if not tenants:
        raise ContractViolation(f"there is no evidence for run {run_id!r}")
    if tenants != {reader.tenant}:
        store.append(names.reader_refused(reader, run_id=run_id, tenant=next(iter(tenants))))
        raise ContractViolation("this run belongs to another tenant")
    store.append(
        EventDraft(
            domain=EventDomain.HUMAN,
            event_type=names.EVIDENCE_EXPORTED,
            run_id=run_id,
            tenant=reader.tenant,
            actor=reader.id,
            payload={
                "format": "forensic-package",
                "event_count": len(run_events) + len(unreadable),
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
                if sample.error:
                    raise EvidenceChainBroken("protected detail cannot be checked")
                entry["protected"] = store.protected(
                    event.protected_ref, reader=reader, reason=reason
                )
            except (ContractViolation, EvidenceChainBroken) as exc:
                entry["protected_unavailable"] = str(exc)
        exported.append(entry)
    for missing in unreadable:
        exported.append({"sequence": missing[0], "unreadable": True})
    if unreadable:
        exported.sort(key=lambda row: row["sequence"])
    head = sample.head
    return {
        "run_id": run_id,
        "chain_intact": sample.error is None,
        "integrity_error": sample.error,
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
    delivery: str | None = None


_HISTORY: Final = {
    names.RETRIEVAL_PERFORMED: "accessed",
    names.MEMORY_READ: "accessed",
    names.PACKET_OPENED: "opened_for_review",
    names.VOTE_CAST: "reviewed",
    names.EMERGENCY_REVIEW_OPENED: "queue",
    names.PROTECTED_READ: "evidence_read",
}
_ACTOR_IS_THE_PERSON: Final = frozenset(
    {names.VOTE_CAST, names.PROTECTED_READ, names.PACKET_OPENED}
)
_NOBODY_NAMED: Final = {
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

    This ledger view includes possible spelling matches, as holds do. An action
    predating party links can only be found under its recorded subject. Never
    use this view as authority to release a record.
    """
    subject_ref = strict.text(subject_ref, "subject_ref from an event about this person")
    chain = snapshot(store).events
    access, proposers, disclosures, unanswered = life.access(chain)
    target = names.hold_target(subject_ref)
    linked = {e.action_id for e in chain if target in e.payload.get("parties", ())
              and e.action_id is not None}
    about = [e for e in chain if e.action_id in linked or
             (e.subject_ref and names.hold_target(e.subject_ref) == target)]
    actions = {e.action_id for e in about if e.action_id is not None}
    seen = {e.sequence for e in about}
    first = {e.run_id: e.sequence for e in reversed(about)}
    runs: dict[str, list[EvidenceEvent]] = {run_id: [] for run_id in first}
    for event in chain:
        if event.run_id in runs:
            runs[event.run_id].append(event)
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
        and e.subject_ref is None and e.sequence not in seen
        and e.sequence > first[run_id]
    ]
    events = sorted([*about, *votes, *unnamed], key=lambda e: e.sequence)
    principals = {run_id: life.principal(run) for run_id, run in runs.items()}
    answered = calls.shown(chain)
    entries = []
    for event in events:
        kind = (access.get(event.sequence) or calls.exposure(event, answered)
                or _HISTORY.get(event.event_type))
        if kind is None or _came_back_empty(event):
            continue
        if event.subject_ref is None:
            kind = _NOBODY_NAMED.get(event.event_type, kind)
        detail = disclosures.get(event.sequence, event)
        person = event.actor
        if kind == "queue":
            kind = "may_have_accessed"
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
                delivery=unanswered.get(event.action_id) if event.action_id
                and kind == "accessed" else None,
            )
        )
    return tuple(entries)


def _came_back_empty(event: EvidenceEvent) -> bool:
    """Whether a search or a note gave nothing, so that nobody received anything."""
    payload = event.payload
    match event.event_type:
        case names.MEMORY_READ:
            return "public_code" in payload or payload.get("returned_count") == 0
        case names.RETRIEVAL_PERFORMED:
            return payload.get("returned") == 0
    return False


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
    for event in snapshot(store).events:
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

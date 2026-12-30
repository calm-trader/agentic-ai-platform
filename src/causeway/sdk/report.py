"""A closing report drawn from recorded actions."""

from dataclasses import dataclass
from datetime import datetime

from ..contracts.evidence import EvidenceEvent
from ..contracts.store import (
    ActionStatus,
    Store,
    Undo,
    UndoNames,
    recorded_undo,
)
from ..evidence import events
from ..life import action as life
from ..life.custody import Answer
from .speech import When


@dataclass(frozen=True, slots=True)
class ReportLine:
    """One action and the outcome on file."""

    action_id: str
    capability: str
    summary: str
    outcome: When
    at: datetime
    capability_version: str = ""
    settled_by_person: bool = False
    undo: Undo = Undo.NONE
    retried: bool = False
    status: ActionStatus | None = None

    @property
    def undone(self) -> bool:
        return self.undo is Undo.ALL


@dataclass(frozen=True, slots=True)
class RunReport:
    """Every action of one run."""

    run_id: str
    lines: tuple[ReportLine, ...]
    all_done: bool
    custody: tuple[Answer, ...] = ()

    def text(self) -> str:
        """Render the report with fixed words for each outcome."""
        rows = []
        for line in self.lines:
            words = report_words(line.outcome, line.settled_by_person)
            if line.retried:
                words += ". Asked again later"
            words += line.undo.description
            rows.append(f"{line.summary}. {words}. ({line.action_id})")
        rows.extend(item.words() for item in self.custody)
        return "\n".join(rows)


def report_for(
    run_id: str, store: Store, history: tuple[EvidenceEvent, ...], tenant: str,
    undo_names: UndoNames = recorded_undo,
) -> RunReport:
    lines = []
    for record in store.actions(tenant=tenant, run_id=run_id):
        later = store.action_history(record, undo_names)
        intent = record.intent
        summary = record.summary or intent.capability
        if note := life.display(record, "warning")[0]:
            summary += f". {note}"
        lines.append(ReportLine(intent.action_id, intent.capability, summary, life.outcome(record),
                                record.updated_at, intent.capability_version, undo=later.undo,
                                retried=later.retried,
                                **life.report_fields(record)))
    known = {line.action_id for line in lines}
    order: dict[str, int] = {}
    for event in history:
        if event.tenant != tenant or event.run_id != run_id:
            continue
        if event.action_id and event.action_id in known:
            order.setdefault(event.action_id, event.sequence)
        elif event.event_type in (events.POLICY_DENIED, events.DELEGATION_REJECTED):
            # Even the name of a refused tool could be private text from the caller.
            ref = event.action_id or f"event-{event.sequence}"
            lines.append(ReportLine(ref, "unknown", "Refused", When.NOT_DONE, event.recorded_at))
            order[ref] = event.sequence
    # An action may have been proposed since the history was read.
    lines.sort(key=lambda line: order.get(line.action_id, float("inf")))
    current = all(line.outcome is When.DONE and line.undo is Undo.NONE for line in lines)
    return RunReport(run_id, tuple(lines), current)


def report_words(outcome: When, by_person: bool) -> str:
    words = {When.DONE: "Done", When.NOT_DONE: "Not done", When.WAITING: "Waiting",
             When.UNKNOWN: "Outcome unknown"}[outcome]
    if by_person:
        if outcome is When.UNKNOWN:
            words = "Landed, unverified"
        words += ", settled by a person"
    return words

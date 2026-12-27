"""A closing report drawn from recorded actions."""

from dataclasses import dataclass
from datetime import datetime

from ..contracts.evidence import EvidenceEvent
from ..contracts.store import (
    OPEN_OUTCOMES,
    ActionStatus,
    Store,
    Undo,
    UndoNames,
    recorded_undo,
)
from ..evidence import events
from .speech import When, outcome

_WORDS = {
    When.DONE: "Done",
    When.NOT_DONE: "Not done",
    When.PART_DONE: "Partly done",
    When.WAITING: "Waiting",
    When.UNKNOWN: "Outcome unknown",
}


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
    shared_return: bool = False
    retried: bool = False
    status: ActionStatus | None = None

    @property
    def undone(self) -> bool:
        return self.undo is Undo.ALL

    @property
    def part(self) -> bool:
        # An unverified prefix has outcome UNKNOWN even though the tail was never sent.
        return self.outcome is When.PART_DONE or (
            self.outcome is When.UNKNOWN and self.status is ActionStatus.PART_DONE
        )


@dataclass(frozen=True, slots=True)
class RunReport:
    """Every action of one run."""

    run_id: str
    lines: tuple[ReportLine, ...]
    all_done: bool

    def text(self) -> str:
        """Render the report with fixed words for each outcome."""
        rows = []
        for line in self.lines:
            words = _WORDS[line.outcome]
            if line.outcome is When.UNKNOWN and line.part:
                words = "Partly done, unverified"
            elif line.outcome is When.UNKNOWN and line.settled_by_person:
                words = "Landed, unverified"
            if line.settled_by_person:
                words += ", settled by a person"
            if line.retried:
                words += ". Asked again later"
            words += line.undo.description
            if line.shared_return:
                words += " across matching payments. Which payment is unknown"
            rows.append(f"{line.summary}. {words}. ({line.action_id})")
        return "\n".join(rows)


def report_for(
    run_id: str, store: Store, history: tuple[EvidenceEvent, ...], tenant: str,
    undo_names: UndoNames = recorded_undo,
) -> RunReport:
    progress = events.item_progress(history)
    lines = []
    for record in store.actions(tenant=tenant, run_id=run_id):
        intent = record.intent
        name = intent.capability
        summary = record.summary or name
        receipt = record.receipt
        if receipt and receipt.items is not None and receipt.items_done is not None:
            counts = f"{receipt.items_done} of {receipt.items}"
            if record.status in OPEN_OUTCOMES:
                summary += f". {counts} confirmed"
            else:
                summary += f". {counts} landed"
            if record.settled_by_person and receipt.verified is not True:
                summary += " and passed the check. A person confirmed one more, "
                summary += ("but its check said no" if receipt.verified is False
                            else "and its check has not answered")
        elif record.item_tags:
            total = len(record.item_tags)
            if record.status in OPEN_OUTCOMES:
                done, _ = progress.get(intent.action_id, (0, ""))
                summary += f". {done} of {total} confirmed"
            else:
                summary += f". 0 of {total} landed"
        later = store.action_history(record, undo_names)
        lines.append(
            ReportLine(
                intent.action_id, name, summary,
                outcome(record), record.updated_at,
                intent.capability_version, status=record.status,
                settled_by_person=record.settled_by_person, undo=later.undo,
                shared_return=later.shared_return,
                retried=later.retried,
            )
        )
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

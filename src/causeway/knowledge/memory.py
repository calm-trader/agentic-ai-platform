"""Untrusted working notes belong to one signed run and vanish on restart."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from threading import RLock
from typing import Any, Final

from ..authority.signer import Signer
from ..canonical import utc
from ..contracts.delegation import Delegation, SignedDelegation
from ..contracts.evidence import EventDomain, EvidenceEvent
from ..contracts.identity import DataClass, same_subject
from ..contracts.labels import LabelScheme
from ..contracts.policy import PublicCode
from ..contracts.store import EventDraft, Store
from ..errors import ConfigurationError, ContractViolation, NotExecuted, PolicyDenied
from ..evidence.events import hidden_value_written, page_tag, subject_ref
from ..evidence.replay import _came_back_empty
from ..protect.detect import Detector, detect, detector_labels
from ..protect.egress import ProtectionRefused, outbound_marks
from ..protect.vault import _TOKEN, WITHHELD, TokenVault
from ..runtime.budgets import BudgetLedger
from ..runtime.workflow import active_step
from ..strict import duration
from .access import EnvelopeCheck, class_within, open_envelope, read_subject

MEMORY_READ: Final = "memory.read"
MEMORY_WRITTEN: Final = "memory.written"


class MemoryScope(StrEnum):
    """The public spelling for a working note."""

    TASK = "task"


@dataclass(frozen=True, slots=True)
class MemoryEntry:
    """One remembered thing, with everything needed to distrust it properly."""

    key: str
    value: str = field(repr=False)
    """In an entry that was read: the text, or a token when ``labels`` is not empty."""
    scope: MemoryScope
    owner: str
    """The run it belongs to."""
    tenant: str
    written_by: str
    written_at: datetime
    provenance: str
    """Where it came from: a source system, or the model that summarised it."""
    labels: frozenset[str] = frozenset()
    shapes: frozenset[str] = frozenset()
    """Labels of what the detectors found in the text, such as an email address. They tie
    the entry to its subject like ``labels``. When it is read only the shapes are masked."""
    data_class: DataClass = DataClass.PUBLIC
    """The highest class of a document without a label that the writing run had read. A run
    that reads the entry has read that class too."""
    subject: str | None = None
    confidence: float = 1.0
    expires_at: datetime | None = None
    authoritative: bool = False
    """Agent notes are never authoritative."""

    sources: tuple[str, ...] = ()
    """What the writing run had read by then, from the platform's record. ``provenance`` is
    what the writer said."""

    def is_live(self, now: datetime) -> bool:
        """Whether the entry is still within its retention window."""
        return self.expires_at is None or utc(now) < utc(self.expires_at)


_Owner = tuple[str, str]


class MemoryPlane:
    """Working notes with ownership checks on every operation."""

    def __init__(
        self,
        *,
        store: Store | None = None,
        labels: LabelScheme | None = None,
        check: EnvelopeCheck | None = None,
        signer: Signer | None = None,
    ) -> None:
        """``store`` receives an event for every access and supplies the run's
        high-water mark. ``signer`` makes the keyed reference to the person a run is
        about, so the access is in that person's history. Without a store the plane
        exists but refuses to be used, and without a signer it refuses a run that is
        about a person."""
        self._signer = signer
        self._read_before: Callable[[str, str], tuple[str, ...]] = lambda run_id, tenant: ()
        self._store = store
        self._labels = labels or LabelScheme()
        self._label_for = detector_labels(self._labels)
        self._check = check
        self._entries: dict[_Owner, dict[str, MemoryEntry]] = {}
        self._release: tuple[str, str] | None = None
        self._lock = RLock()
        """Held for each change together with its event, so that they are in one order."""

    # -- for runs -------------------------------------------------------------

    def write(
        self,
        *,
        delegation: SignedDelegation,
        vault: TokenVault,
        scope: MemoryScope = MemoryScope.TASK,
        key: str,
        value: str,
        provenance: str,
        labels: frozenset[str] = frozenset(),
        case_id: str | None = None,
        confidence: float = 1.0,
        ttl: timedelta | None = None,
        now: datetime | None = None,
    ) -> MemoryEntry:
        """A note carries what this run saw. A shorter lifetime is allowed."""
        moment = utc(now) if now is not None else datetime.now(UTC)
        body = open_envelope(delegation, self._check, moment)
        self._check_switches(body)
        if self._check is not None:
            step = active_step(body.run_id)
            budget = step.budget if step else BudgetLedger._for_run(self._evidence(), body.run_id)
            budget.check_time()
        owner = self._owner(body, scope, case_id)
        if ttl is not None:
            duration(ttl, "memory.ttl")
        self._same_run(body, vault)
        resolved, found = vault.resolve_tree({"value": value})
        if matched := vault.take_silent_matches():
            if self._signer is None:
                raise ConfigurationError("memory needs the signer to record what was written")
            self._evidence().append(hidden_value_written(self._signer, body, matched))
        seen, level = outbound_marks(
            self._evidence(), body.run_id, body.tenant, body.principal.id,
            self._subject_ref(body), moment,
        )
        carried = labels | found.get("value", frozenset()) | seen
        # Scan the original words. A verified token contains a colon but is not a link.
        shapes = self._shapes(_TOKEN.sub("[token]", value), working=True)
        named = self._shapes(key, working=True) | self._shapes(provenance, working=True)
        if None in shapes | named:
            self._refused(body, "undeclared_identifier")
            raise ProtectionRefused(
                "memory: undeclared secret: leave out card codes and credentials",
                reason_code="undeclared_identifier",
            )
        for label in sorted(filter(None, carried | shapes | named)):
            if not self._labels.get(label).storable:
                self._refused(body, "label_not_storable")
                raise ProtectionRefused(
                    f"memory may not hold {label!r}", reason_code="label_not_storable"
                )
        limit = timedelta(hours=1)
        try:
            expires_at = moment + (limit if ttl is None else min(ttl, limit))
        except OverflowError as exc:
            raise ConfigurationError("memory.ttl: date out of range: use a shorter ttl") from exc
        bound = carried or shapes or named or read_subject(self._evidence(), body.run_id)
        entry = MemoryEntry(
            key=key, value=str(resolved["value"]), scope=scope, owner=body.run_id,
            tenant=body.tenant, written_by=body.principal.id, written_at=moment,
            provenance=provenance, labels=carried, shapes=frozenset(filter(None, shapes)),
            data_class=level,
            subject=body.subject if bound else None,
            sources=self._read_before(body.run_id, body.tenant),
            confidence=confidence,
            expires_at=expires_at,
        )
        with self._lock:
            self._current(owner, key, body, moment, replacing=True)
            self._record(body, MEMORY_WRITTEN, {"operation": "write"}, {"key": key})
            self._change(owner, key, entry)
        # Returning resolved text would disclose tokens and confirm guesses.
        return replace(entry, value=value)

    def read(
        self,
        *,
        delegation: SignedDelegation,
        vault: TokenVault,
        scope: MemoryScope,
        key: str,
        case_id: str | None = None,
        now: datetime | None = None,
    ) -> MemoryEntry | None:
        """Read one of the owner's entries, with labelled text as a token.

        An expired entry, a missing one and one this run may not see all give ``None``,
        so the answer does not reveal which it was.
        """
        moment = utc(now) if now is not None else datetime.now(UTC)
        body = open_envelope(delegation, self._check, moment)
        self._check_switches(body)
        try:
            owner = self._owner(body, scope, case_id)
        except ConfigurationError:
            self._refused(body, "invalid_scope", event=MEMORY_READ)
            raise
        self._same_run(body, vault)
        with self._lock:
            entry = self._current(owner, key, body, moment)
            found: dict[str, Any] = {"returned_count": int(entry is not None)}
            if entry is not None and self._signer is not None:
                # A packet names the pages behind a note, also when the note is all a run read.
                found["pages"] = [
                    page_tag(self._signer.tag, body.tenant, source.removeprefix("page "))
                    for source in entry.sources if source.startswith("page ")
                ]
            # A key that cannot be kept in the note cannot go in the record either.
            safe = all(self._may_be_kept(label) for label in self._shapes(key))
            asked = key if safe else WITHHELD
            self._record(body, MEMORY_READ, found, {"key": asked},
                         caller=delegation, entry=entry)
            return None if entry is None else _shown(entry, vault)

    def forget(
        self, *, delegation: SignedDelegation, scope: MemoryScope, key: str,
        case_id: str | None = None, now: datetime | None = None,
    ) -> bool:
        """Remove a visible note from this run."""
        moment = utc(now) if now is not None else datetime.now(UTC)
        body = open_envelope(delegation, self._check, moment)
        owner = self._owner(body, scope, case_id)
        with self._lock:
            entry = self._current(owner, key, body, moment)
            if entry is None:
                return False
            self._record(body, MEMORY_WRITTEN, {"operation": "forget"}, {"key": key})
            self._change(owner, key)
        return True

    def forget_run(self, *, delegation: SignedDelegation) -> int:
        """Delete a run's working notes, at its end. Works after the envelope lapsed:
        ending late must not mean the notes stay."""
        if self._check is not None:
            self._check(delegation)
        body = delegation.body
        # Deleted first. If the store is down, a note must not stay because of that.
        gone = self._drop_task(body.tenant, body.run_id)
        if gone:
            self._record(body, MEMORY_WRITTEN, {"operation": "forget"}, {})
        return gone

    def _drop_task(self, tenant: str, run_id: str) -> int:
        with self._lock:
            return self._change((tenant, run_id))

    def _change(self, owner: _Owner, key: str | None = None,
                entry: MemoryEntry | None = None) -> int:
        if key is None:
            return len(self._entries.pop(owner, {}))
        if entry is not None:
            self._entries.setdefault(owner, {})[key] = entry
        else:
            del self._entries[owner][key]
            if not self._entries[owner]:
                del self._entries[owner]
        return 1

    @staticmethod
    def _owner(body: Delegation, scope: MemoryScope, case_id: str | None) -> _Owner:
        if scope is not MemoryScope.TASK or case_id is not None:
            raise ConfigurationError(
                "memory.scope: invalid scope: use MemoryScope.TASK without case_id"
            )
        return body.tenant, body.run_id

    @staticmethod
    def _read_source(event: EvidenceEvent) -> bool:
        """A recorded refusal gave nothing. A damaged success is not a refusal."""
        count = event.payload.get("returned_count")
        if "public_code" in event.payload:
            valid = (event.payload["public_code"] == PublicCode.NOT_PERMITTED.value
                     and "returned_count" not in event.payload)
        else:
            valid = type(count) is int and count in (0, 1)
        if not valid:
            raise ContractViolation("memory.read: invalid count: check the record")
        return not _came_back_empty(event)

    def _current(
        self, owner: _Owner, key: str, body: Delegation, moment: datetime,
        *, replacing: bool = False,
    ) -> MemoryEntry | None:
        """The caller holds the lock until the read or change is recorded."""
        self._purge(moment)
        entry = self._entries.get(owner, {}).get(key)
        if entry and not self._visible(entry, body):
            if replacing:
                raise NotExecuted("memory: nothing saved: choose a different note name")
            return None
        return entry

    def _visible(self, entry: MemoryEntry, body: Delegation) -> bool:
        """Ownership is settled; this keeps one person's data out of another's run."""
        labels = entry.labels | entry.shapes
        if entry.subject is not None and not same_subject(body.subject, entry.subject):
            return False
        # Shared documents can still raise the class of a note.
        classes = {self._labels.get(label).min_class for label in labels}
        if not labels or entry.data_class is not DataClass.PUBLIC:
            classes.add(entry.data_class)
        return all(class_within(body, level, default=DataClass.REGULATED) for level in classes)

    def _may_be_kept(self, label: str | None) -> bool:
        return label is not None and self._labels.get(label).storable

    def _shapes(self, text: str, *, working: bool = False) -> frozenset[str | None]:
        """The labels of what the detectors find. ``None`` for a card code that the profile
        has no label for: that one may not be kept, whatever the profile forgot."""
        hits = [(hit.detector, self._label_for(hit.detector)) for hit in detect(text)]
        if working and any(detector is Detector.LINK for detector, _ in hits):
            raise ProtectionRefused(
                "memory: leave out the link in a working note", reason_code="link_not_allowed"
            )
        return frozenset(
            label
            for detector, label in hits
            if label is not None or detector in {Detector.CARD_CODE, Detector.CREDENTIAL}
        )

    def _purge(self, now: datetime) -> None:
        """Drop what ran out. An entry nobody may read any more has no reason to stay.
        The caller holds the lock."""
        for owner, notes in list(self._entries.items()):
            for key in [key for key, entry in notes.items() if not entry.is_live(now)]:
                self._change(owner, key)

    @staticmethod
    def _same_run(body: Delegation, vault: TokenVault) -> None:
        if vault.run_id != body.run_id:
            raise ContractViolation("the token vault belongs to a different run")

    def _check_switches(self, body: Delegation) -> None:
        if off := self._evidence().switched_off(["all", f"tenant:{body.tenant}"]):
            raise PolicyDenied(f"{off} is switched off", reason_code="kill_switch")

    def _evidence(self) -> Store:
        if self._store is None:
            raise ConfigurationError("memory needs the store, or its use would go unrecorded")
        return self._store

    def _refused(
        self, body: Delegation, reason_code: str, *, event: str = MEMORY_WRITTEN
    ) -> None:
        self._record(
            body,
            event,
            {"public_code": PublicCode.NOT_PERMITTED.value},
            {"reason_code": reason_code},
        )

    def _record(
        self,
        body: Delegation,
        event: str,
        payload: Mapping[str, Any],
        protected: Mapping[str, Any],
        *, caller: SignedDelegation | None = None, entry: MemoryEntry | None = None,
    ) -> None:
        draft = EventDraft(
            domain=EventDomain.MEMORY,
            event_type=event,
            run_id=body.run_id,
            tenant=body.tenant,
            actor=body.principal.id,
            payload={
                "scope": MemoryScope.TASK.value,
                "purpose": body.purpose,
                "delegation_id": body.delegation_id,
                **payload,
            },
            protected=protected,
            subject_ref=self._subject_ref(body),
        )
        if caller is None or event != MEMORY_READ:
            self._evidence().append(draft)
        else:
            self._evidence().commit_read(
                (caller, self._release), draft, labels=frozenset(), reader=None,
                level=entry.data_class if entry else DataClass.PUBLIC,
                personal=entry is not None and bool(entry.subject or entry.labels or entry.shapes),
                expires_at=entry.expires_at if entry else None,
            )

    def _subject_ref(self, body: Delegation) -> str | None:
        if not body.subject:
            return None
        if self._signer is None:
            raise ConfigurationError(
                "memory needs the signer, or its use would be missing from a person's history"
            )
        return subject_ref(self._signer, tenant=body.tenant, subject=body.subject)


def _shown(entry: MemoryEntry, vault: TokenVault) -> MemoryEntry:
    """An entry as the agent may read it. A note is an agent's own words, so its token
    matches no other and a guess in it is not marked."""
    if entry.labels:
        return replace(
            entry,
            value=vault.protect_all(entry.value, entry.labels | entry.shapes, written=True),
        )
    view = vault.view(
        {"value": entry.value}, {}, written=lambda _: True, fields={"value"}
    )
    return replace(entry, value=str(view.data["value"]))

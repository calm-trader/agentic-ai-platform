"""Agent memory that belongs to someone.

Memory is untrusted input the platform wrote to itself. A summary an agent stored
last week reads exactly like a fact, so an entry carries who wrote it, where it came
from and which labels it holds, and an agent's entry is never authoritative.

Each scope has one owner, taken from the run's signed envelope and never from the
caller: working notes belong to the run, preferences to the person, case notes to a
case the envelope names. In 0.1 the key was tenant, scope and name, so two people who
both wrote "summary" shared one note.

This is a reference implementation held in process memory. It forgets on restart.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from threading import RLock
from typing import Any, Final

from ..authority.signer import Signer
from ..contracts.delegation import Delegation, SignedDelegation
from ..contracts.evidence import EventDomain
from ..contracts.identity import DataClass
from ..contracts.labels import LabelScheme
from ..contracts.policy import PublicCode
from ..contracts.store import EventDraft, Store
from ..errors import ConfigurationError, ContractViolation, PolicyDenied
from ..evidence.events import hidden_value_written, subject_ref
from ..protect.detect import Detector, detect, detector_labels
from ..protect.egress import ProtectionRefused
from ..protect.vault import WITHHELD, TokenVault
from .access import EnvelopeCheck, class_within, open_envelope

MEMORY_READ: Final = "memory.read"
MEMORY_WRITTEN: Final = "memory.written"


class MemoryScope(StrEnum):
    """Who an entry belongs to, and so how long it lives."""

    TASK = "task"
    """Working notes of one run. No other run can see them."""

    USER_PREFERENCE = "user_preference"
    """What this person asked for. Theirs alone, and deletable by them."""

    CASE = "case"
    """Notes about one case, for runs whose envelope names that case."""

    ENTERPRISE = "enterprise"
    """Reviewed organisational knowledge. Runs read it and can never write it."""


DEFAULT_TTL: dict[MemoryScope, timedelta | None] = {
    MemoryScope.TASK: timedelta(hours=1),
    MemoryScope.USER_PREFERENCE: timedelta(days=365),
    MemoryScope.CASE: timedelta(days=90),
    MemoryScope.ENTERPRISE: None,
}


@dataclass(frozen=True, slots=True)
class MemoryEntry:
    """One remembered thing, with everything needed to distrust it properly."""

    key: str
    value: str = field(repr=False)
    """In an entry that was read: the text, or a token when ``labels`` is not empty."""
    scope: MemoryScope
    owner: str
    """The run, person or case it belongs to; the tenant for enterprise entries."""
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
    """True only for entries a named curator copied from a system of record."""

    def is_live(self, now: datetime) -> bool:
        """Whether the entry is still within its retention window."""
        return self.expires_at is None or now < self.expires_at


_Owner = tuple[str, MemoryScope, str]


class MemoryPlane:
    """Scoped, time-limited memory with ownership checks on every operation."""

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
        self._store = store
        self._labels = labels or LabelScheme()
        self._label_for = detector_labels(self._labels)
        self._check = check
        self._entries: dict[_Owner, dict[str, MemoryEntry]] = {}
        self._lock = RLock()
        """Held for each change together with its event, so that they are in one order."""

    # -- for runs -------------------------------------------------------------

    def write(
        self,
        *,
        delegation: SignedDelegation,
        vault: TokenVault,
        scope: MemoryScope,
        key: str,
        value: str,
        provenance: str,
        labels: frozenset[str] = frozenset(),
        case_id: str | None = None,
        confidence: float = 1.0,
        ttl: timedelta | None = None,
        now: datetime | None = None,
    ) -> MemoryEntry:
        """Store an entry for its owner.

        The entry's labels are those given, those of any token in the text, and
        everything the run has read in clear, because the text may restate it. The class of
        the documents it has read goes along for the same reason. Without
        that, a note would carry protected data out of one run and into another with
        nothing to show for it. ``ttl`` can shorten the scope's lifetime, not extend it.
        """
        moment = now or datetime.now(UTC)
        body = open_envelope(delegation, self._check, moment)
        owner = self._owner(body, scope, case_id, writing=True)
        self._same_run(body, vault)
        resolved, found = vault.resolve_tree({"value": value})
        if matched := vault.take_silent_matches():
            if self._signer is None:
                raise ConfigurationError("memory needs the signer to record what was written")
            self._evidence().append(hidden_value_written(self._signer, body, matched))
        carried = labels | found.get("value", frozenset())
        carried |= self._evidence().add_run_labels(body.run_id, frozenset())
        # In the text with its tokens. What a token stands for has its label already, and an
        # answer that depends on it would tell the agent something about the value.
        shapes = self._shapes(value)
        if None in shapes | (named := self._shapes(key) | self._shapes(provenance)):
            self._refused(body, MEMORY_WRITTEN, scope, "undeclared_identifier")
            raise ProtectionRefused(
                "memory may not hold a card code", reason_code="undeclared_identifier"
            )
        for label in sorted(filter(None, carried | shapes | named)):
            if not self._labels.get(label).storable:
                self._refused(body, MEMORY_WRITTEN, scope, "label_not_storable")
                raise ProtectionRefused(
                    f"memory may not hold {label!r}", reason_code="label_not_storable"
                )
        limit = DEFAULT_TTL[scope]
        lifetime = min(ttl, limit) if ttl is not None and limit is not None else ttl or limit
        entry = MemoryEntry(
            key=key,
            value=str(resolved["value"]),
            scope=scope,
            owner=owner[2],
            tenant=body.tenant,
            written_by=body.principal.id,
            written_at=moment,
            provenance=provenance,
            labels=carried,
            shapes=frozenset(filter(None, shapes)),
            data_class=self._evidence().raise_run_class(body.run_id),
            subject=body.subject,
            confidence=confidence,
            # In UTC, or an hour is lost or gained on the night the clocks change.
            expires_at=moment.astimezone(UTC) + lifetime if lifetime is not None else None,
        )
        with self._lock:
            self._record(body, MEMORY_WRITTEN, scope, {"operation": "write"}, {"key": key})
            self._purge(moment)
            self._entries.setdefault(owner, {})[key] = entry
        # The text as it was given, tokens and all. The resolved text would let a run turn
        # any token into its value by writing it down, and a new token for the text would
        # let it compare a guess with the token of the real value.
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
        moment = now or datetime.now(UTC)
        body = open_envelope(delegation, self._check, moment)
        owner = self._owner(body, scope, case_id, writing=False)
        self._same_run(body, vault)
        with self._lock:
            entry = self._entries.get(owner, {}).get(key)
        if entry is not None and not (entry.is_live(moment) and self._visible(entry, body)):
            entry = None
        found = {"returned_count": int(entry is not None)}
        # No note has such a key, because ``write`` refuses it. The record may not have it either.
        asked = key if all(self._may_be_kept(label) for label in self._shapes(key)) else WITHHELD
        self._record(body, MEMORY_READ, scope, found, {"key": asked})
        if entry is None:
            return None
        self._evidence().raise_run_class(body.run_id, entry.data_class)
        return _shown(entry, vault)

    def forget(
        self,
        *,
        delegation: SignedDelegation,
        scope: MemoryScope,
        key: str,
        case_id: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Delete one of the owner's entries. Returns whether anything was there."""
        body = open_envelope(delegation, self._check, now or datetime.now(UTC))
        owner = self._owner(body, scope, case_id, writing=True)
        with self._lock:
            entry = self._entries.get(owner, {}).get(key)
            if entry is None or not self._visible(entry, body):
                return False
            self._record(body, MEMORY_WRITTEN, scope, {"operation": "forget"}, {"key": key})
            del self._entries[owner][key]
        return True

    def forget_run(self, *, delegation: SignedDelegation) -> int:
        """Delete a run's working notes, at its end. Works after the envelope lapsed:
        ending late must not mean the notes stay."""
        if self._check is not None:
            self._check(delegation)
        body = delegation.body
        # Deleted first. If the store is down, a note must not stay because of that.
        with self._lock:
            gone = self._entries.pop((body.tenant, MemoryScope.TASK, body.run_id), {})
        if gone:
            self._record(body, MEMORY_WRITTEN, MemoryScope.TASK, {"operation": "forget"}, {})
        return len(gone)

    # -- for people who curate ------------------------------------------------

    def curate(
        self,
        *,
        tenant: str,
        curator: str,
        key: str,
        value: str,
        provenance: str,
        labels: frozenset[str] = frozenset(),
        authoritative: bool = False,
        now: datetime | None = None,
    ) -> MemoryEntry:
        """Publish an enterprise entry. For an ingestion job with human review.

        It takes no envelope, so nothing an agent holds can call it with authority.
        Never export it as a tool.
        """
        if not curator.strip():
            raise ContractViolation("an enterprise entry needs a named curator")
        for label in labels | self._shapes(value) | self._shapes(key):
            if not self._may_be_kept(label):
                raise ContractViolation(f"memory may not hold {label or 'a card code'!r}")
        moment = now or datetime.now(UTC)
        entry = MemoryEntry(
            key=key,
            value=value,
            scope=MemoryScope.ENTERPRISE,
            owner=tenant,
            tenant=tenant,
            written_by=curator,
            written_at=moment,
            provenance=provenance,
            labels=labels,
            authoritative=authoritative,
        )
        with self._lock:
            self._evidence().append(
                EventDraft(
                    domain=EventDomain.MEMORY,
                    event_type=MEMORY_WRITTEN,
                    run_id="platform",
                    tenant=tenant,
                    actor=curator,
                    payload={"scope": MemoryScope.ENTERPRISE.value, "operation": "curate"},
                    protected={"key": key, "provenance": provenance},
                )
            )
            self._entries.setdefault((tenant, MemoryScope.ENTERPRISE, tenant), {})[key] = entry
        return entry

    # -- internals ------------------------------------------------------------

    def _owner(
        self, body: Delegation, scope: MemoryScope, case_id: str | None, *, writing: bool
    ) -> _Owner:
        """Whose memory this run may touch. The only place ownership is decided."""
        event = MEMORY_WRITTEN if writing else MEMORY_READ
        if (scope is MemoryScope.CASE) != (case_id is not None):
            raise ContractViolation("a case id goes with case memory and nothing else")
        match scope:
            case MemoryScope.TASK:
                return (body.tenant, scope, body.run_id)
            case MemoryScope.USER_PREFERENCE:
                return (body.tenant, scope, body.principal.id)
            case MemoryScope.CASE:
                named = body.constraints.resources
                # An envelope that names no resource does not reach every case.
                if case_id is None or named is None or case_id not in named:
                    self._refused(body, event, scope, "case_not_in_scope")
                    raise _denied("case_not_in_scope")
                return (body.tenant, scope, case_id)
            case MemoryScope.ENTERPRISE:
                if writing:
                    self._refused(body, event, scope, "enterprise_is_read_only")
                    raise _denied("enterprise_is_read_only")
                return (body.tenant, scope, body.tenant)

    def _visible(self, entry: MemoryEntry, body: Delegation) -> bool:
        """Ownership is settled; this keeps one person's data out of another's run."""
        labels = entry.labels | entry.shapes
        if labels and entry.subject is not None and entry.subject != body.subject:
            return False
        return not labels or class_within(
            body, self._labels.data_class(labels), default=DataClass.REGULATED
        )

    def _may_be_kept(self, label: str | None) -> bool:
        return label is not None and self._labels.get(label).storable

    def _shapes(self, text: str) -> frozenset[str | None]:
        """The labels of what the detectors find. ``None`` for a card code that the profile
        has no label for: that one may not be kept, whatever the profile forgot."""
        hits = [(hit.detector, self._label_for(hit.detector)) for hit in detect(text)]
        return frozenset(
            label
            for detector, label in hits
            if label is not None or detector is Detector.CARD_CODE
        )

    def _purge(self, now: datetime) -> None:
        """Drop what ran out. An entry nobody may read any more has no reason to stay.
        The caller holds the lock."""
        for owner, notes in list(self._entries.items()):
            for key in [key for key, entry in notes.items() if not entry.is_live(now)]:
                del notes[key]
            if not notes:
                del self._entries[owner]

    @staticmethod
    def _same_run(body: Delegation, vault: TokenVault) -> None:
        if vault.run_id != body.run_id:
            raise ContractViolation("the token vault belongs to a different run")

    def _evidence(self) -> Store:
        if self._store is None:
            raise ConfigurationError("memory needs the store, or its use would go unrecorded")
        return self._store

    def _refused(
        self, body: Delegation, event: str, scope: MemoryScope, reason_code: str
    ) -> None:
        self._record(
            body,
            event,
            scope,
            {"public_code": PublicCode.NOT_PERMITTED.value},
            {"reason_code": reason_code},
        )

    def _record(
        self,
        body: Delegation,
        event: str,
        scope: MemoryScope,
        payload: Mapping[str, Any],
        protected: Mapping[str, Any],
    ) -> None:
        self._evidence().append(
            EventDraft(
                domain=EventDomain.MEMORY,
                event_type=event,
                run_id=body.run_id,
                tenant=body.tenant,
                actor=body.principal.id,
                payload={
                    "scope": scope.value,
                    "purpose": body.purpose,
                    "delegation_id": body.delegation_id,
                    **payload,
                },
                protected=protected,
                subject_ref=self._subject_ref(body),
            )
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
    written = entry.scope is not MemoryScope.ENTERPRISE
    if entry.labels:
        return replace(
            entry,
            value=vault.protect_all(entry.value, entry.labels | entry.shapes, written=written),
        )
    view = vault.view(
        {"value": entry.value}, {}, written=lambda _: written, fields={"value"}
    )
    return replace(entry, value=str(view.data["value"]))


def _denied(reason_code: str) -> PolicyDenied:
    return PolicyDenied(PublicCode.NOT_PERMITTED.value, reason_code=reason_code)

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

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from threading import RLock
from typing import Any, Final

from ..authority.signer import Signer
from ..canonical import canonical_json, digest
from ..contracts.action import ActionIntent, CredentialGrant
from ..contracts.delegation import Delegation, SignedDelegation
from ..contracts.evidence import EventDomain
from ..contracts.identity import DataClass, same_subject
from ..contracts.labels import LabelScheme
from ..contracts.policy import PublicCode
from ..contracts.risk import Touches
from ..contracts.store import ActionStatus, EventDraft, Store
from ..errors import ConfigurationError, ContractViolation, NotExecuted, PolicyDenied
from ..evidence.events import hidden_value_written, page_tag, subject_ref
from ..ids import new_nonce
from ..protect.detect import Detector, detect, detector_labels
from ..protect.egress import ProtectionRefused, outbound_marks
from ..protect.vault import _TOKEN, WITHHELD, TokenVault
from ..registry.capability import (
    INSIDE,
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    CapabilityRegistry,
    CapabilityResult,
    Text,
    _FrameworkCapability,
)
from .access import EnvelopeCheck, class_within, mark_subject_read, open_envelope, read_subject

MEMORY_READ: Final = "memory.read"
MEMORY_WRITTEN: Final = "memory.written"
_NO_NOTE: Final = (
    "memory: nothing removed, notes live in the memory of one process: "
    "ask the process that holds the note and name a note this run can read"
)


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

    action_id: str | None = None
    sources: tuple[str, ...] = ()
    """What the writing run had read by then, from the platform's record. ``provenance`` is
    what the writer said."""

    def is_live(self, now: datetime) -> bool:
        """Whether the entry is still within its retention window."""
        return self.expires_at is None or now < self.expires_at


_Owner = tuple[str, MemoryScope, str]


def _owner_ref(signer: Signer, tenant: str, scope: str, owner: str) -> str:
    """Keep short owner ids out of the arguments, even against guesses."""
    return signer.tag("subject", canonical_json(["memory", tenant, scope, owner]))


def _memory_arguments(
    signer: Signer, tenant: str, arguments: Mapping[str, Any],
) -> dict[str, Any]:
    """Direct calls and policy cases can name the owner as they did before."""
    args = dict(arguments)
    if "owner" in args and "owner_ref" not in args:
        args["owner_ref"] = _owner_ref(signer, tenant, args.get("scope", ""), args.pop("owner"))
    return args


def _signed_owner(signer: Signer, body: Delegation, arguments: Mapping[str, Any]) -> str:
    """A reference can select only an id already in the signed envelope."""
    owners = (
        (body.principal.id,) if arguments["scope"] == MemoryScope.USER_PREFERENCE
        else body.constraints.resources or ()
    )
    for owner in owners:
        if _owner_ref(signer, body.tenant, arguments["scope"], owner) == arguments["owner_ref"]:
            return owner
    raise PolicyDenied(
        "memory: unknown owner: use the signed-in person or a case in the run's resources",
        reason_code="not_held",
    )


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
        self._read_before: Callable[[str, str], tuple[str, ...]] = lambda run_id, tenant: ()
        self._store = store
        self._labels = labels or LabelScheme()
        self._label_for = detector_labels(self._labels)
        self._check = check
        self._entries: dict[_Owner, dict[str, MemoryEntry]] = {}
        # Only this memory plane can answer a repeat from its entries.
        self._generation = new_nonce()
        self._removed: dict[str, str] = {}
        self._lock = RLock()
        """Held for each change together with its event, so that they are in one order."""

    # -- for runs -------------------------------------------------------------

    def write(
        self,
        *,
        delegation: SignedDelegation,
        vault: TokenVault,
        key: str,
        value: str,
        provenance: str,
        labels: frozenset[str] = frozenset(),
        case_id: str | None = None,
        confidence: float = 1.0,
        ttl: timedelta | None = None,
        now: datetime | None = None,
    ) -> MemoryEntry:
        """Write a working note. Use AgentRun.remember for a lasting note."""
        return self._write(
            delegation=delegation, vault=vault, scope=MemoryScope.TASK, key=key, value=value,
            provenance=provenance, labels=labels, case_id=case_id, confidence=confidence,
            ttl=ttl, now=now,
        )

    def _write(
        self,
        *,
        delegation: SignedDelegation,
        vault: TokenVault | None,
        scope: MemoryScope = MemoryScope.TASK,
        key: str,
        value: str,
        provenance: str,
        labels: frozenset[str] = frozenset(),
        case_id: str | None = None,
        confidence: float = 1.0,
        ttl: timedelta | None = None,
        now: datetime | None = None,
        action_id: str | None = None,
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
        self._check_switches(body)
        owner = self._owner(body, scope, case_id, writing=True)
        carried = labels
        resolved = {"value": value}
        if vault is not None:
            self._same_run(body, vault)
            resolved, found = vault.resolve_tree({"value": value})
            if matched := vault.take_silent_matches():
                if self._signer is None:
                    raise ConfigurationError("memory needs the signer to record what was written")
                self._evidence().append(hidden_value_written(self._signer, body, matched))
            carried |= found.get("value", frozenset())
        seen, level = outbound_marks(
            self._evidence(), body.run_id, body.tenant, body.principal.id,
            self._subject_ref(body), moment,
        )
        if vault is not None:
            # A lasting note has its labels from the guard, taken before the guard's judge
            # read the text. Adding them again would mask the whole note, not the address.
            carried |= seen
        # In the text with its tokens. What a token stands for has its label already, and an
        # answer that depends on it would tell the agent something about the value.
        # Lasting notes have already passed the guard's link check.
        working = scope is MemoryScope.TASK
        # A verified token contains a colon but is not a link scheme.
        scanned = _TOKEN.sub("[token]", value) if vault is not None else value
        shapes = self._shapes(scanned, working=working)
        named = self._shapes(key, working=working) | self._shapes(provenance, working=working)
        if None in shapes | named:
            self._refused(body, MEMORY_WRITTEN, scope, "undeclared_identifier")
            raise ProtectionRefused(
                "memory: undeclared secret: leave out card codes and credentials",
                reason_code="undeclared_identifier",
            )
        for label in sorted(filter(None, carried | shapes | named)):
            if not self._labels.get(label).storable:
                self._refused(body, MEMORY_WRITTEN, scope, "label_not_storable")
                raise ProtectionRefused(
                    f"memory may not hold {label!r}", reason_code="label_not_storable"
                )
        limit = DEFAULT_TTL[scope]
        lifetime = min(ttl, limit) if ttl is not None and limit is not None else ttl or limit
        bound = carried or shapes or named or read_subject(self._evidence(), body.run_id)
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
            data_class=level,
            subject=body.subject if bound else None,
            action_id=action_id,
            sources=self._read_before(body.run_id, body.tenant),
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
        self._check_switches(body)
        owner = self._owner(body, scope, case_id, writing=False)
        if scope in (MemoryScope.USER_PREFERENCE, MemoryScope.CASE):
            key = key.strip()
        self._same_run(body, vault)
        with self._lock:
            entry = self._entries.get(owner, {}).get(key)
        if entry is not None and not (entry.is_live(moment) and self._visible(entry, body)):
            entry = None
        found: dict[str, Any] = {"returned_count": int(entry is not None)}
        if entry is not None and self._signer is not None:
            # A packet names the pages behind a note, also when the note is all a run read.
            found["pages"] = [
                page_tag(self._signer.tag, body.tenant, source.removeprefix("page "))
                for source in entry.sources if source.startswith("page ")
            ]
        # No note has such a key, because ``write`` refuses it. The record may not have it either.
        asked = key if all(self._may_be_kept(label) for label in self._shapes(key)) else WITHHELD
        self._record(body, MEMORY_READ, scope, found, {"key": asked})
        if entry is None:
            return None
        self._evidence().raise_run_class(body.run_id, entry.data_class)
        if entry.subject is not None or entry.labels or entry.shapes:
            mark_subject_read(self._evidence(), body.run_id)
        return _shown(entry, vault)

    def forget(
        self, *, delegation: SignedDelegation, scope: MemoryScope, key: str,
        case_id: str | None = None, now: datetime | None = None,
    ) -> bool:
        """Remove working notes. A lasting change goes through the guard."""
        if scope is not MemoryScope.TASK:
            raise PolicyDenied(
                "memory: lasting deletion: ask for memory.forget", reason_code="not_held"
            )
        return self._forget(
            delegation=delegation, scope=scope, key=key, case_id=case_id, now=now
        )

    def _forget(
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
            if entry.action_id:
                self._removed[digest([owner, key])] = entry.action_id
            del self._entries[owner][key]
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
            self._record(body, MEMORY_WRITTEN, MemoryScope.TASK, {"operation": "forget"}, {})
        return gone

    def _drop_task(self, tenant: str, run_id: str) -> int:
        with self._lock:
            return len(self._entries.pop((tenant, MemoryScope.TASK, run_id), {}))

    def _keep_key(
        self, body: Delegation, owner: _Owner, written: Mapping[str, Any], *, now: datetime,
    ) -> str:
        """Retry the current write. A replacement or a deletion starts a new one."""
        key = written["key"]
        with self._lock:
            entry = self._entries.get(owner, {}).get(key)
            previous = self._removed.get(digest([owner, key]))
        if entry and entry.action_id:
            previous = entry.action_id
            if entry.is_live(now) and entry.written_by == body.principal.id:
                record = self._evidence().action(previous)
                original = record.delegation.body.idempotency_key
                if (
                    original and record.written == written and record.intent.purpose == body.purpose
                    and same_subject(body.subject, record.intent.subject)
                ):
                    return original
        # A pending approval can move to a new worker before the first write.
        # Keep its key so the workflow can resume exactly that request.
        if previous is None:
            for pending in self._evidence().actions(
                tenant=body.tenant, resource=owner[2], status=ActionStatus.WAITING,
                run_id=body.run_id,
            ):
                if (
                    pending.intent.capability == "memory.keep"
                    and same_subject(body.subject, pending.intent.subject)
                    and pending.written == written and pending.intent.purpose == body.purpose
                    and (key_held := pending.delegation.body.idempotency_key)
                ):
                    return key_held
        return digest([self._generation, body.subject, written, previous])

    def _kept(
        self, *, delegation: SignedDelegation, scope: MemoryScope, key: str, case_id: str | None,
        action_id: str, value: str, now: datetime,
    ) -> MemoryEntry:
        """A repeated call must never return a newer note or tokens in clear."""
        owner = self._owner(delegation.body, scope, case_id, writing=False)
        with self._lock:
            entry = self._entries.get(owner, {}).get(key)
        if not entry or entry.action_id != action_id or not entry.is_live(now):
            raise PolicyDenied(
                "memory: note no longer available: recall the current note",
                reason_code="value_missing",
            )
        return replace(entry, value=value)

    def _register(self, registry: CapabilityRegistry) -> None:
        """The team must own the memory domain and allow each effect separately."""
        def handle(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
            record = self._evidence().action(intent.action_id)
            if record.status is not ActionStatus.STARTED or record.intent.digest != intent.digest:
                raise NotExecuted("memory: no matching start: use run.remember")
            args = intent.arguments
            scope = MemoryScope(args["scope"])
            case = intent.resource if scope is MemoryScope.CASE else None
            body = record.delegation.body
            if scope is MemoryScope.USER_PREFERENCE and intent.resource != body.principal.id:
                raise NotExecuted("memory: different owner: use the signed-in person's id")
            if case and case not in (body.constraints.resources or ()):
                raise NotExecuted("memory: unknown case: name the case in the run's resources")
            if intent.capability == "memory.forget":
                if not self._forget(
                    delegation=record.delegation, scope=scope, key=args["key"],
                    case_id=case, now=record.updated_at,
                ):
                    raise NotExecuted(_NO_NOTE)
            else:
                self._write(
                    delegation=record.delegation, vault=None, scope=scope, key=args["key"],
                    value=args["value"], provenance=args["provenance"], case_id=case,
                    ttl=timedelta(microseconds=args["ttl_us"]) if "ttl_us" in args else None,
                    labels=record.read_labels | intent.labels, now=record.updated_at,
                    action_id=intent.action_id,
                )
            return CapabilityResult(external_ref=intent.action_id)

        common = (
            ArgumentSpec("scope", ArgumentType.ENUM, "Owner type",
                         choices=(MemoryScope.USER_PREFERENCE.value, MemoryScope.CASE.value)),
            ArgumentSpec("owner_ref", ArgumentType.STRING, "Reference to a delegated owner",
                         pattern=r"[0-9a-f]{64}"),
            ArgumentSpec("key", ArgumentType.STRING, "Note name",
                         text=Text.FOR_A_PERSON, max_length=256),
        )
        content = (
            ArgumentSpec("value", ArgumentType.STRING, "Note", text=Text.FOR_A_PERSON,
                         accepts_labels=self._labels.ids(), max_length=16384),
            ArgumentSpec("provenance", ArgumentType.STRING, "Where it came from",
                         text=Text.FOR_A_PERSON, max_length=512),
            ArgumentSpec("ttl_us", ArgumentType.INTEGER, "TTL in microseconds", required=False,
                         minimum=1, maximum=timedelta.max // timedelta(microseconds=1)),
        )
        for name, undo, summary, args in (
            ("keep", "forget", "Keep a note", common + content),
            ("forget", "keep", "Remove a note", common),
        ):
            registry.register(_FrameworkCapability(
                id=f"memory.{name}", version="1", domain="memory", owner="platform",
                summary=summary, arguments=args, touches=Touches.RECORD, destinations=INSIDE,
                bindings=ArgumentBindings(resource="owner_ref"), handler=handle,
                verifier=lambda intent, result: result.external_ref == intent.action_id,
                compensation_capability=f"memory.{undo}",
            ))

    # -- for people who curate ------------------------------------------------

    def _curate(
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
                if (action := notes[key].action_id) is not None:
                    self._removed[digest([owner, key])] = action
                del notes[key]
            if not notes:
                del self._entries[owner]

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

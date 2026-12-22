"""The store itself, written once against SQLite's SQL.

``MemoryStore`` and ``SqliteStore`` differ only in where the database lives. That
is deliberate: a hand-written in-memory twin would have its own idea of a
transaction, and tests that passed on it would prove nothing about the real one.

Every write runs under ``BEGIN IMMEDIATE``. That takes the write lock before the
first read, so what a transaction checks is still true when it commits, whichever
thread or process is racing it.
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from types import TracebackType
from typing import Any, Final, Self

from ..canonical import canonical_json, to_rfc3339
from ..contracts.evidence import EventDomain, EvidenceEvent
from ..contracts.human import ApprovalItem, Vote
from ..contracts.limits import LimitCheck
from ..contracts.store import (
    COUNTS_TOWARD_LIMITS,
    HOLDS_KEY,
    ActionRecord,
    ActionStatus,
    ChainHead,
    EventDraft,
)
from ..errors import (
    ContractViolation,
    DigestMismatch,
    EvidenceChainBroken,
    ReplayDetected,
    StoreUnavailable,
)
from ..evidence import events as names
from ..evidence.chain import EMPTY, check_link, event_from_json, protected_digest
from . import _rules, codec

SCHEMA_VERSION: Final = 1
APPLICATION_ID: Final = 0x43575331
"""Marks the file as a Causeway store, so another program's file is refused."""

DISPOSAL_BATCH: Final = names.MAX_OPEN_ITEMS


def _sql_set(statuses: frozenset[ActionStatus]) -> str:
    return ", ".join(f"'{status.value}'" for status in sorted(statuses))


SCHEMA: Final = (
    """
    CREATE TABLE actions (
        n INTEGER PRIMARY KEY AUTOINCREMENT,
        action_id TEXT NOT NULL UNIQUE,
        tenant TEXT NOT NULL,
        capability TEXT NOT NULL,
        principal_id TEXT NOT NULL,
        subject TEXT,
        resource TEXT,
        amount TEXT,
        currency TEXT,
        idempotency_key TEXT,
        status TEXT NOT NULL,
        started_at TEXT,
        body TEXT NOT NULL
    )
    """,
    # The database itself holds the rule that one key has one live action.
    f"""
    CREATE UNIQUE INDEX actions_live_key ON actions (tenant, capability, idempotency_key)
    WHERE idempotency_key IS NOT NULL AND status IN ({_sql_set(HOLDS_KEY)})
    """,
    "CREATE INDEX actions_window ON actions (tenant, capability, started_at)",
    "CREATE INDEX actions_status ON actions (status)",
    "CREATE INDEX actions_resource ON actions (resource)",
    """
    CREATE TABLE nonces (
        nonce TEXT PRIMARY KEY,
        action_id TEXT NOT NULL REFERENCES actions (action_id)
    )
    """,
    """
    CREATE TABLE approvals (
        n INTEGER PRIMARY KEY AUTOINCREMENT,
        approval_id TEXT NOT NULL UNIQUE,
        action_id TEXT NOT NULL REFERENCES actions (action_id),
        queue TEXT NOT NULL,
        spent INTEGER NOT NULL DEFAULT 0,
        body TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE votes (
        n INTEGER PRIMARY KEY AUTOINCREMENT,
        approval_id TEXT NOT NULL REFERENCES approvals (approval_id),
        approver_id TEXT NOT NULL,
        body TEXT NOT NULL,
        UNIQUE (approval_id, approver_id)
    )
    """,
    """
    CREATE TABLE events (
        sequence INTEGER PRIMARY KEY,
        prev_hash TEXT,
        recorded_at TEXT NOT NULL,
        domain TEXT NOT NULL,
        event_type TEXT NOT NULL,
        run_id TEXT NOT NULL,
        tenant TEXT NOT NULL,
        actor TEXT NOT NULL,
        payload TEXT NOT NULL,
        action_id TEXT,
        subject_ref TEXT,
        retention_class TEXT,
        protected_ref TEXT UNIQUE,
        protected_digest TEXT,
        event_hash TEXT NOT NULL
    )
    """,
    "CREATE INDEX events_run ON events (run_id)",
    "CREATE INDEX events_subject ON events (subject_ref)",
    # These two stop mistakes. Someone who can write the file can drop them, and
    # that is what the hashes and the anchors are for.
    """
    CREATE TRIGGER events_no_update BEFORE UPDATE ON events
    BEGIN SELECT RAISE(ABORT, 'evidence is append-only'); END
    """,
    """
    CREATE TRIGGER events_no_delete BEFORE DELETE ON events
    BEGIN SELECT RAISE(ABORT, 'evidence is append-only'); END
    """,
    """
    CREATE TABLE protected (
        ref TEXT PRIMARY KEY REFERENCES events (protected_ref),
        salt TEXT NOT NULL,
        payload TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE holds (
        run_id TEXT NOT NULL,
        hold_id TEXT NOT NULL,
        PRIMARY KEY (run_id, hold_id)
    )
    """,
    "CREATE TABLE runs (run_id TEXT PRIMARY KEY, state TEXT NOT NULL)",
    """
    CREATE TABLE run_labels (
        run_id TEXT NOT NULL,
        label TEXT NOT NULL,
        PRIMARY KEY (run_id, label)
    )
    """,
    "CREATE TABLE switches (scope TEXT PRIMARY KEY)",
)

_EVENT_COLUMNS: Final = (
    "sequence, prev_hash, recorded_at, domain, event_type, run_id, tenant, actor, payload, "
    "action_id, subject_ref, retention_class, protected_ref, protected_digest"
)


def utc_now() -> datetime:
    """The default clock."""
    return datetime.now(UTC)


class SqlStore:
    """Everything the ``Store`` protocol asks for. Subclasses open the database.

    One connection is shared by all threads behind a lock. SQLite allows one writer
    at a time anyway, so more connections would only move the queue.
    """

    def __init__(self, *, clock: Callable[[], datetime] = utc_now) -> None:
        self._clock = clock
        self._pid = os.getpid()
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = self._open()

    # -- provided by the subclass ---------------------------------------------

    @property
    def durable(self) -> bool:
        """Whether state survives a restart."""
        raise NotImplementedError

    def _open(self) -> sqlite3.Connection:
        raise NotImplementedError

    def _after_fork(self) -> None:
        """Called in a forked child, before it first uses the store."""
        raise NotImplementedError

    def _erase_leftovers(self, db: sqlite3.Connection) -> None:
        """Remove copies of deleted rows that the database engine still keeps."""

    # -- connection and transactions ------------------------------------------

    def close(self) -> None:
        """Close the database. Any later call raises ``StoreUnavailable``."""
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.close()

    @staticmethod
    def _create_schema(db: sqlite3.Connection) -> None:
        for statement in SCHEMA:
            db.execute(statement)
        db.execute(f"PRAGMA application_id = {APPLICATION_ID}")
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @contextmanager
    def _transaction(self, mode: str = "IMMEDIATE") -> Iterator[sqlite3.Connection]:
        """All or nothing. Any exception, of any kind, undoes everything."""
        if os.getpid() != self._pid:
            self._after_fork()
        with self._lock:
            db = self._db
            if db is None:
                raise StoreUnavailable("the store is closed")
            try:
                db.execute(f"BEGIN {mode}")
                yield db
                db.execute("COMMIT")
            except BaseException as exc:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                if isinstance(exc, sqlite3.Error):
                    raise StoreUnavailable(f"the store failed: {type(exc).__name__}") from exc
                raise

    def _reading(self) -> AbstractContextManager[sqlite3.Connection]:
        """One consistent snapshot, without taking the write lock."""
        return self._transaction("DEFERRED")

    # -- actions --------------------------------------------------------------

    def create_action(self, record: ActionRecord, events: Sequence[EventDraft]) -> None:
        """Store a new action and spend its nonce. See ``Store.create_action``."""
        _rules.check_new(record)
        intent = record.intent
        body = codec.dumps(record)
        with self._transaction() as db:
            nonce = record.delegation.body.nonce
            if db.execute("SELECT 1 FROM nonces WHERE nonce = ?", (nonce,)).fetchone():
                raise ReplayDetected("this delegation was already used for an action")
            if db.execute(
                "SELECT 1 FROM actions WHERE action_id = ?", (intent.action_id,)
            ).fetchone():
                raise ContractViolation(f"action {intent.action_id} already exists")
            if intent.idempotency_key is not None and self._holder(
                db, intent.tenant, intent.capability, intent.idempotency_key
            ):
                raise ContractViolation("another live action holds this idempotency key")
            db.execute(
                "INSERT INTO actions (action_id, tenant, capability, principal_id, subject,"
                " resource, amount, currency, idempotency_key, status, body)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    intent.action_id,
                    intent.tenant,
                    intent.capability,
                    intent.principal_id,
                    intent.subject,
                    intent.resource,
                    # Text, never REAL: SQLite would add money up in floating point.
                    None if intent.amount is None else str(intent.amount),
                    intent.currency,
                    intent.idempotency_key,
                    record.status.value,
                    body,
                ),
            )
            db.execute("INSERT INTO nonces VALUES (?, ?)", (nonce, intent.action_id))
            for event in events:
                self._append(db, event)

    def action(self, action_id: str) -> ActionRecord:
        """Fetch one action, raising ``ContractViolation`` if it does not exist."""
        with self._reading() as db:
            return self._load_action(db, action_id)

    def action_by_key(self, *, tenant: str, capability: str, key: str) -> ActionRecord | None:
        """The action currently holding an idempotency key, if any."""
        with self._reading() as db:
            body = self._holder(db, tenant, capability, key)
            return None if body is None else codec.loads(body, ActionRecord)

    def actions(
        self,
        *,
        status: ActionStatus | None = None,
        tenant: str | None = None,
        resource: str | None = None,
    ) -> tuple[ActionRecord, ...]:
        """Actions, oldest first. Used for recovery and separation of duties."""
        where, values = _where(
            status=None if status is None else status.value, tenant=tenant, resource=resource
        )
        with self._reading() as db:
            rows = db.execute(f"SELECT body FROM actions{where} ORDER BY n", values).fetchall()
        return tuple(codec.loads(row[0], ActionRecord) for row in rows)

    def move_action(
        self,
        action_id: str,
        *,
        expected: ActionStatus,
        to: ActionStatus,
        events: Sequence[EventDraft] = (),
        **changes: Any,
    ) -> ActionRecord:
        """Compare-and-set one legal transition, with its events.

        ``STARTED`` is refused here. Only ``begin_action`` reaches it, because only
        ``begin_action`` checks the limits and spends the approval.
        """
        if to is ActionStatus.STARTED:
            raise ContractViolation("only begin_action can start an action")
        with self._transaction() as db:
            record = _rules.moved(
                self._load_action(db, action_id),
                expected=expected,
                to=to,
                at=self._clock(),
                changes=changes,
            )
            self._save_action(db, record)
            for event in events:
                self._append(db, event)
        return record

    def begin_action(
        self,
        action_id: str,
        *,
        expected: ActionStatus,
        approval_id: str | None,
        limits: Sequence[LimitCheck],
        now: datetime,
        event: EventDraft,
        **changes: Any,
    ) -> ActionRecord:
        """The commit point. See ``Store.begin_action``.

        An action that has already moved on raises ``ReplayDetected``: that is what
        the loser of a race between two resumes sees. A limit check that does not
        describe this action, or an approval for a different one, is refused.
        """
        if event.event_type != names.ACTION_STARTED or event.action_id != action_id:
            raise ContractViolation("beginning an action records exactly its own start")
        with self._transaction() as db:
            record = self._load_action(db, action_id)
            if record.status is not expected:
                raise ReplayDetected(f"action {action_id} is already {record.status}")
            item, spent = None, False
            if approval_id is not None:
                item, spent = self._load_approval(db, approval_id)
            _rules.check_approval(record, item, spent=spent)
            for check in limits:
                _rules.check_limit_matches(check, record.intent)
                _rules.check_headroom(check, *self._spent(db, check, now))
            if approval_id is not None:
                db.execute("UPDATE approvals SET spent = 1 WHERE approval_id = ?", (approval_id,))
                changes["approval_id"] = approval_id
            record = _rules.moved(
                record, expected=expected, to=ActionStatus.STARTED, at=now, changes=changes
            )
            self._save_action(db, record)
            db.execute(
                "UPDATE actions SET started_at = ? WHERE action_id = ?",
                (to_rfc3339(now), action_id),
            )
            self._append(db, event, by_store=True)
        return record

    def spend(
        self, checks: Sequence[LimitCheck], *, now: datetime
    ) -> Mapping[str, tuple[Decimal, int]]:
        """Current totals for each check's key, for simulation and dashboards.

        When two checks share a key, such as a daily and a monthly limit on one
        person, the larger totals are returned. Ask for one check at a time to tell
        them apart.
        """
        totals: dict[str, tuple[Decimal, int]] = {}
        with self._reading() as db:
            for check in checks:
                amount, count = self._spent(db, check, now)
                held = totals.get(check.key, (Decimal(0), 0))
                totals[check.key] = (max(amount, held[0]), max(count, held[1]))
        return totals

    @staticmethod
    def _spent(db: sqlite3.Connection, check: LimitCheck, now: datetime) -> tuple[Decimal, int]:
        """Amount in the check's currency, and number of actions in any currency.

        A count is not per currency, or paying in a second currency would double it.
        There is no upper bound on time: an action started by a machine whose clock
        runs ahead still counts.
        """
        column = _rules.SCOPE_FIELD[check.limit.scope]
        rows = db.execute(
            "SELECT currency, amount FROM actions WHERE tenant = ? AND capability = ?"
            f" AND {column} = ? AND status IN ({_sql_set(COUNTS_TOWARD_LIMITS)})"
            " AND started_at > ?",
            (check.tenant, check.capability, check.key, to_rfc3339(now - check.limit.window)),
        ).fetchall()
        amounts = [
            Decimal(amount)
            for currency, amount in rows
            if amount is not None and currency == check.currency
        ]
        return _rules.total(amounts), len(rows)

    @staticmethod
    def _holder(
        db: sqlite3.Connection, tenant: str, capability: str, key: str
    ) -> str | None:
        row = db.execute(
            "SELECT body FROM actions WHERE tenant = ? AND capability = ?"
            f" AND idempotency_key = ? AND status IN ({_sql_set(HOLDS_KEY)})",
            (tenant, capability, key),
        ).fetchone()
        return None if row is None else str(row[0])

    @staticmethod
    def _load_action(db: sqlite3.Connection, action_id: str) -> ActionRecord:
        row = db.execute(
            "SELECT body FROM actions WHERE action_id = ?", (action_id,)
        ).fetchone()
        if row is None:
            raise ContractViolation(f"there is no action {action_id!r}")
        return codec.loads(row[0], ActionRecord)

    @staticmethod
    def _save_action(db: sqlite3.Connection, record: ActionRecord) -> None:
        db.execute(
            "UPDATE actions SET status = ?, body = ? WHERE action_id = ?",
            (record.status.value, codec.dumps(record), record.intent.action_id),
        )

    # -- approvals ------------------------------------------------------------

    def save_approval(self, item: ApprovalItem) -> None:
        """Open one approval item. The action it is bound to must already exist."""
        with self._transaction() as db:
            if db.execute(
                "SELECT 1 FROM approvals WHERE approval_id = ?", (item.approval_id,)
            ).fetchone():
                raise ContractViolation(f"approval {item.approval_id} already exists")
            if self._load_action(db, item.action_id).intent.digest != item.action_digest:
                raise DigestMismatch("the approval item describes a different action")
            db.execute(
                "INSERT INTO approvals (approval_id, action_id, queue, body)"
                " VALUES (?, ?, ?, ?)",
                (item.approval_id, item.action_id, item.requirement.queue, codec.dumps(item)),
            )

    def approval(self, approval_id: str) -> tuple[ApprovalItem, tuple[Vote, ...], bool]:
        """An item, every vote cast on it, and whether it has been spent."""
        with self._reading() as db:
            item, spent = self._load_approval(db, approval_id)
            rows = db.execute(
                "SELECT body FROM votes WHERE approval_id = ? ORDER BY n", (approval_id,)
            ).fetchall()
        return item, tuple(codec.loads(row[0], Vote) for row in rows), spent

    def add_vote(self, vote: Vote, event: EventDraft) -> None:
        """Record one vote and its event. One vote per person per item."""
        with self._transaction() as db:
            item, spent = self._load_approval(db, vote.approval_id)
            if spent:
                raise ReplayDetected(f"approval {vote.approval_id} was already spent")
            if (vote.action_digest, vote.packet_digest) != (item.action_digest, item.packet_digest):
                raise DigestMismatch("the vote is about something else")
            if db.execute(
                "SELECT 1 FROM votes WHERE approval_id = ? AND approver_id = ?",
                (vote.approval_id, vote.approver_id),
            ).fetchone():
                raise ContractViolation("this person has already voted on this item")
            db.execute(
                "INSERT INTO votes (approval_id, approver_id, body) VALUES (?, ?, ?)",
                (vote.approval_id, vote.approver_id, codec.dumps(vote)),
            )
            self._append(db, event)

    def approvals(self, *, queue: str | None = None) -> tuple[ApprovalItem, ...]:
        """Unspent items, oldest first."""
        where, values = _where(spent=0, queue=queue)
        with self._reading() as db:
            rows = db.execute(f"SELECT body FROM approvals{where} ORDER BY n", values).fetchall()
        return tuple(codec.loads(row[0], ApprovalItem) for row in rows)

    @staticmethod
    def _load_approval(db: sqlite3.Connection, approval_id: str) -> tuple[ApprovalItem, bool]:
        row = db.execute(
            "SELECT body, spent FROM approvals WHERE approval_id = ?", (approval_id,)
        ).fetchone()
        if row is None:
            raise ContractViolation(f"there is no approval {approval_id!r}")
        return codec.loads(row[0], ApprovalItem), bool(row[1])

    # -- evidence -------------------------------------------------------------

    def append(self, event: EventDraft) -> EvidenceEvent:
        """Append one event to the chain."""
        with self._transaction() as db:
            return self._append(db, event)

    def events(
        self, *, run_id: str | None = None, subject_ref: str | None = None
    ) -> tuple[EvidenceEvent, ...]:
        """Read events in chain order."""
        where, values = _where(run_id=run_id, subject_ref=subject_ref)
        with self._reading() as db:
            rows = db.execute(
                f"SELECT {_EVENT_COLUMNS} FROM events{where} ORDER BY sequence", values
            ).fetchall()
        return tuple(_event(row) for row in rows)

    def head(self) -> ChainHead:
        """The current end of the chain."""
        with self._reading() as db:
            return self._head(db)

    def verify(self) -> None:
        """Recompute the chain, raising ``EvidenceChainBroken`` if it does not hold.

        Also checks the protected detail. A missing payload is accepted only when a
        disposal event in the chain names it.
        """
        with self._reading() as db:
            head = EMPTY
            expected: dict[str, tuple[int, str | None]] = {}
            disposed: set[str] = set()
            for row in db.execute(
                f"SELECT {_EVENT_COLUMNS}, event_hash FROM events ORDER BY sequence"
            ):
                event = _event(row[:-1])
                head = check_link(head, event, row[-1])
                if event.protected_ref is not None:
                    expected[event.protected_ref] = (event.sequence, event.protected_digest)
                if event.event_type == names.PROTECTED_DISPOSED:
                    disposed.update(event.payload["refs"])
            for ref, salt, payload in db.execute("SELECT ref, salt, payload FROM protected"):
                sequence, wanted = expected.pop(ref, (0, None))
                if ref in disposed or protected_digest(_plain(payload), salt) != wanted:
                    raise EvidenceChainBroken(
                        f"protected detail of event {sequence} is not what was recorded"
                    )
            for ref, (sequence, _) in expected.items():
                if ref not in disposed:
                    raise EvidenceChainBroken(
                        f"protected detail of event {sequence} was removed without a disposal"
                    )

    def protected(self, ref: str, *, reader: str, reason: str) -> Mapping[str, Any]:
        """Read restricted detail. The read is itself recorded.

        The record and the read are one transaction: if the event cannot be
        written, nothing is returned.
        """
        if not reader.strip() or not reason.strip():
            raise ContractViolation("reading protected detail needs a reader and a reason")
        with self._transaction() as db:
            row = db.execute(
                f"SELECT {_EVENT_COLUMNS} FROM events WHERE protected_ref = ?", (ref,)
            ).fetchone()
            if row is None:
                raise ContractViolation("there is no protected detail with that reference")
            source = _event(row)
            stored = db.execute(
                "SELECT salt, payload FROM protected WHERE ref = ?", (ref,)
            ).fetchone()
            if stored is None:
                raise ContractViolation("that protected detail has been disposed of")
            payload = _plain(stored[1])
            if protected_digest(payload, stored[0]) != source.protected_digest:
                raise EvidenceChainBroken("that protected detail was changed")
            self._append(
                db,
                EventDraft(
                    domain=EventDomain.HUMAN,
                    event_type=names.PROTECTED_READ,
                    run_id=source.run_id,
                    tenant=source.tenant,
                    actor=reader,
                    payload={
                        "ref": ref,
                        "source_event_type": source.event_type,
                        "source_sequence": source.sequence,
                    },
                    protected={"reason": reason},
                    action_id=source.action_id,
                    subject_ref=source.subject_ref,
                    retention_class=source.retention_class,
                ),
                by_store=True,
            )
        return payload

    def dispose(self, *, before: datetime, retention_class: str, authority: str) -> int:
        """Remove protected detail whose period ended. See ``Store.dispose``.

        The salt goes with the payload, so what is left in the chain cannot be used
        to guess the content back. This covers evidence only: arguments also live in
        the action, approval and run records, which this does not touch.
        """
        if not authority.strip():
            raise ContractViolation("a disposal needs an authority")
        with self._transaction() as db:
            rows = db.execute(
                "SELECT e.tenant, p.ref FROM protected p JOIN events e ON e.protected_ref = p.ref"
                " WHERE e.retention_class = ? AND e.recorded_at < ?"
                " AND NOT EXISTS (SELECT 1 FROM holds h WHERE h.run_id = e.run_id)"
                " ORDER BY e.tenant, e.sequence",
                (retention_class, to_rfc3339(before)),
            ).fetchall()
            by_tenant: dict[str, list[str]] = {}
            for tenant, ref in rows:
                by_tenant.setdefault(tenant, []).append(ref)
            for tenant, refs in by_tenant.items():
                for start in range(0, len(refs), DISPOSAL_BATCH):
                    batch = refs[start : start + DISPOSAL_BATCH]
                    db.executemany("DELETE FROM protected WHERE ref = ?", [(r,) for r in batch])
                    self._append(
                        db,
                        EventDraft(
                            domain=EventDomain.HUMAN,
                            event_type=names.PROTECTED_DISPOSED,
                            run_id=names.PLATFORM,
                            tenant=tenant,
                            actor=authority,
                            payload={
                                "refs": batch,
                                "count": len(batch),
                                "disposed_class": retention_class,
                            },
                        ),
                        by_store=True,
                    )
        if rows:
            with self._lock:
                if self._db is not None:
                    self._erase_leftovers(self._db)
        return len(rows)

    def set_hold(self, *, run_id: str, hold_id: str, active: bool, authority: str) -> None:
        """Place or lift a legal hold on a run's protected detail.

        A run may have several holds, and all must be lifted. Lifting one that does
        not exist is an error: a silent typo would leave the real one in place.
        """
        with self._transaction() as db:
            held = db.execute(
                "SELECT 1 FROM holds WHERE run_id = ? AND hold_id = ?", (run_id, hold_id)
            ).fetchone()
            if active and held is None:
                db.execute("INSERT INTO holds VALUES (?, ?)", (run_id, hold_id))
            elif not active:
                if held is None:
                    raise ContractViolation(f"run {run_id!r} has no hold {hold_id!r}")
                db.execute(
                    "DELETE FROM holds WHERE run_id = ? AND hold_id = ?", (run_id, hold_id)
                )
            tenant = db.execute(
                "SELECT tenant FROM events WHERE run_id = ? ORDER BY sequence LIMIT 1", (run_id,)
            ).fetchone()
            self._append(
                db,
                EventDraft(
                    domain=EventDomain.HUMAN,
                    event_type=names.HOLD_SET if active else names.HOLD_LIFTED,
                    run_id=run_id,
                    tenant=names.PLATFORM if tenant is None else tenant[0],
                    actor=authority,
                    payload={"hold_id": hold_id},
                ),
                by_store=True,
            )

    @staticmethod
    def _head(db: sqlite3.Connection) -> ChainHead:
        row = db.execute(
            "SELECT sequence, event_hash FROM events ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
        return EMPTY if row is None else ChainHead(sequence=row[0], event_hash=row[1])

    def _append(
        self, db: sqlite3.Connection, draft: EventDraft, *, by_store: bool = False
    ) -> EvidenceEvent:
        payload = names.check_draft(draft)
        if draft.event_type in names.STORE_ONLY and not by_store:
            raise ContractViolation(f"only the store writes {draft.event_type}")
        head = self._head(db)
        detail: tuple[str, str, str] | None = None
        ref = content_digest = None
        if draft.protected is not None:
            ref, salt = f"prt_{secrets.token_hex(16)}", secrets.token_hex(16)
            text = canonical_json(draft.protected)
            content_digest = protected_digest(_plain(text), salt)
            detail = (ref, salt, text)
        event = EvidenceEvent(
            sequence=head.sequence + 1,
            prev_hash=head.event_hash,
            recorded_at=self._clock().astimezone(UTC),
            domain=draft.domain,
            event_type=draft.event_type,
            run_id=draft.run_id,
            tenant=draft.tenant,
            actor=draft.actor,
            payload=payload,
            action_id=draft.action_id,
            subject_ref=draft.subject_ref,
            retention_class=draft.retention_class,
            protected_ref=ref,
            protected_digest=content_digest,
        )
        db.execute(
            f"INSERT INTO events ({_EVENT_COLUMNS}, event_hash)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                event.sequence,
                event.prev_hash,
                to_rfc3339(event.recorded_at),
                event.domain.value,
                event.event_type,
                event.run_id,
                event.tenant,
                event.actor,
                canonical_json(payload),
                event.action_id,
                event.subject_ref,
                event.retention_class,
                event.protected_ref,
                event.protected_digest,
                event.event_hash,
            ),
        )
        if detail is not None:
            db.execute("INSERT INTO protected VALUES (?, ?, ?)", detail)
        return event

    # -- runs and switches ----------------------------------------------------

    def save_run(self, run_id: str, state: Mapping[str, Any]) -> None:
        """Checkpoint a workflow run. Contract types and Decimals come back as they were."""
        text = codec.dumps(dict(state))
        with self._transaction() as db:
            db.execute("INSERT OR REPLACE INTO runs VALUES (?, ?)", (run_id, text))

    def load_run(self, run_id: str) -> Mapping[str, Any] | None:
        """Load the last checkpoint."""
        with self._reading() as db:
            row = db.execute("SELECT state FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return None if row is None else codec.loads(row[0], dict)

    def add_run_labels(self, run_id: str, labels: frozenset[str]) -> frozenset[str]:
        """Add labels this run has seen in clear, and return all of them. Only grows."""
        with self._transaction() as db:
            db.executemany(
                "INSERT OR IGNORE INTO run_labels VALUES (?, ?)",
                [(run_id, label) for label in sorted(labels)],
            )
            rows = db.execute("SELECT label FROM run_labels WHERE run_id = ?", (run_id,)).fetchall()
        return frozenset(row[0] for row in rows)

    def set_switch(self, scope: str, *, off: bool, by: str, reason: str) -> None:
        """Turn ``scope`` off or on again. See ``Store.set_switch``."""
        _rules.check_switch(scope)
        if not reason.strip():
            raise ContractViolation("changing a switch needs a reason")
        with self._transaction() as db:
            if off:
                db.execute("INSERT OR IGNORE INTO switches VALUES (?)", (scope,))
            else:
                db.execute("DELETE FROM switches WHERE scope = ?", (scope,))
            self._append(
                db,
                EventDraft(
                    domain=EventDomain.HUMAN,
                    event_type=names.SWITCH_CHANGED,
                    run_id=names.PLATFORM,
                    tenant=names.PLATFORM,
                    actor=by,
                    payload={"scope": scope, "off": off},
                    protected={"reason": reason},
                ),
                by_store=True,
            )

    def switched_off(self, scopes: Sequence[str]) -> str | None:
        """The first of ``scopes`` that is switched off, if any."""
        with self._reading() as db:
            off = {row[0] for row in db.execute("SELECT scope FROM switches")}
        return next((scope for scope in scopes if scope in off), None)


def _where(**filters: Any) -> tuple[str, list[Any]]:
    """A WHERE clause from the filters that are set. Names come from this module only."""
    used = {name: value for name, value in filters.items() if value is not None}
    clause = " AND ".join(f"{name} = ?" for name in used)
    return (f" WHERE {clause}" if clause else ""), list(used.values())


def _plain(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise EvidenceChainBroken("a stored payload cannot be read") from exc
    if not isinstance(value, dict):
        raise EvidenceChainBroken("a stored payload is not an object")
    return value


def _event(row: Sequence[Any]) -> EvidenceEvent:
    data = dict(zip(_EVENT_COLUMNS.split(", "), row, strict=True))
    data["payload"] = _plain(data["payload"])
    return event_from_json(data)

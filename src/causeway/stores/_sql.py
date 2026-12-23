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
import re
import secrets
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import TracebackType
from typing import Any, Final, Self

from ..canonical import canonical_json, to_rfc3339
from ..contracts.evidence import EventDomain, EvidenceEvent
from ..contracts.human import ApprovalItem, Vote
from ..contracts.identity import DataClass, Principal, check_reader
from ..contracts.limits import LimitCheck
from ..contracts.store import (
    COUNTS_TOWARD_LIMITS,
    ENDED_RUNS,
    HOLDS_KEY,
    SETTLED,
    ActionRecord,
    ActionStatus,
    ChainHead,
    EventDraft,
    StartConditions,
)
from ..errors import (
    ContractViolation,
    DigestMismatch,
    EvidenceChainBroken,
    KeyConflict,
    ReplayDetected,
    StoreUnavailable,
)
from ..evidence import events as names
from ..evidence.chain import EMPTY, check_link, event_from_json, protected_digest
from ..ids import new_id
from . import _redact, _rules, codec

SCHEMA_VERSION: Final = 5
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
        action_digest TEXT NOT NULL,
        run_id TEXT NOT NULL,
        tenant TEXT NOT NULL,
        capability TEXT NOT NULL,
        principal_id TEXT NOT NULL,
        subject TEXT,
        resource TEXT,
        resource_tag TEXT,
        amount TEXT,
        currency TEXT,
        idempotency_key TEXT,
        status TEXT NOT NULL,
        started_at TEXT,
        settled_at TEXT,
        retention_class TEXT,
        redacted INTEGER NOT NULL DEFAULT 0,
        body TEXT NOT NULL
    )
    """,
    # The database itself holds the rule that a person's key has one live action.
    f"""
    CREATE UNIQUE INDEX actions_live_key 
    ON actions (tenant, capability, principal_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL AND status IN ({_sql_set(HOLDS_KEY)})
    """,
    "CREATE INDEX actions_window ON actions (tenant, capability, started_at)",
    "CREATE INDEX actions_status ON actions (status)",
    "CREATE INDEX actions_run ON actions (run_id)",
    "CREATE INDEX actions_resource ON actions (resource COLLATE NOCASE)",
    "CREATE INDEX actions_resource_tag ON actions (resource_tag)",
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
        after_the_fact INTEGER NOT NULL,
        spent INTEGER NOT NULL DEFAULT 0,
        body TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE votes (
        n INTEGER PRIMARY KEY AUTOINCREMENT,
        approval_id TEXT NOT NULL REFERENCES approvals (approval_id),
        approver_id TEXT NOT NULL,
        body TEXT NOT NULL
    )
    """,
    "CREATE INDEX votes_item ON votes (approval_id)",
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
        kind TEXT NOT NULL CHECK (kind IN ('run', 'subject')),
        target TEXT NOT NULL,
        hold_id TEXT NOT NULL,
        PRIMARY KEY (kind, target, hold_id)
    )
    """,
    "CREATE TABLE runs (run_id TEXT PRIMARY KEY, saved_at TEXT NOT NULL, state TEXT NOT NULL)",
    "CREATE TABLE settings (name TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """
    CREATE TABLE run_labels (
        run_id TEXT NOT NULL,
        label TEXT NOT NULL,
        PRIMARY KEY (run_id, label)
    )
    """,
    "CREATE TABLE run_classes (run_id TEXT PRIMARY KEY, data_class TEXT NOT NULL)",
    "CREATE TABLE switches (scope TEXT PRIMARY KEY)",
)

_EVENT_COLUMNS: Final = (
    "sequence, prev_hash, recorded_at, domain, event_type, run_id, tenant, actor, payload, "
    "action_id, subject_ref, retention_class, protected_ref, protected_digest"
)


_HELD_SUBJECTS: Final = "(SELECT target FROM holds WHERE kind = 'subject')"
_HELD_RUNS: Final = f"""(
    SELECT target FROM holds WHERE kind = 'run'
    UNION SELECT run_id FROM events
    WHERE subject_ref IN {_HELD_SUBJECTS} AND run_id <> '{names.PLATFORM}'
)"""
"""A hold on a person holds the whole run: a vote or a denial in it may not name them.
The platform's own events are not a run, so there only the event itself is held."""

_DEFAULT_RETENTION: Final = "default_retention"
_RETENTION_DAYS: Final = "retention_days"
_LONGEST_WINDOW: Final = "longest_limit_window_us"
_NOT_CLEAN: Final = "disposed_text_left"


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
        """Remove copies of deleted rows that the database engine still keeps.

        The setting ``_NOT_CLEAN`` is there until that is done. It is written together with
        the disposal, so a process that dies or exits in between leaves the work to the next.
        """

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
                db, intent.tenant, intent.capability, intent.principal_id, intent.idempotency_key
            ):
                raise KeyConflict("another live action holds this idempotency key")
            db.execute(
                "INSERT INTO actions (action_id, action_digest, run_id, tenant, capability, "
                " principal_id, subject, resource, resource_tag, amount, currency,"
                " idempotency_key, status, body)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    intent.action_id,
                    # Now, while the salt exists. Disposal destroys it.
                    intent.digest,
                    intent.run_id,
                    intent.tenant,
                    intent.capability,
                    intent.principal_id,
                    intent.subject,
                    intent.resource,
                    record.resource_tag or None,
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

    def action_by_key(
        self, *, tenant: str, capability: str, principal_id: str, key: str
    ) -> ActionRecord | None:
        """The action currently holding this person's idempotency key, if any."""
        with self._reading() as db:
            body = self._holder(db, tenant, capability, principal_id, key)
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
            record = self._save_action(db, record)
            for event in events:
                self._append(db, event)
        return record

    def begin_action(
        self,
        action_id: str,
        *,
        expected: ActionStatus,
        approval_id: str | None,
        conditions: StartConditions,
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
            (proposed,) = db.execute(
                "SELECT action_digest FROM actions WHERE action_id = ?", (action_id,)
            ).fetchone()
            if record.intent.digest != proposed:
                raise DigestMismatch("the stored action is not the one that was proposed")
            now = self._still_holds(db, record, approval_id, conditions)
            self._note_windows(db, conditions.limits)
            if approval_id is not None:
                db.execute("UPDATE approvals SET spent = 1 WHERE approval_id = ?", (approval_id,))
                changes["approval_id"] = approval_id
            approvers = _rules.good_yes(self._votes(db, approval_id), now) if approval_id else ()
            record = _rules.moved(
                record, expected=expected, to=ActionStatus.STARTED, at=now, changes=changes
            )
            record = self._save_action(db, replace(record, approvers=approvers))
            db.execute(
                "UPDATE actions SET started_at = ? WHERE action_id = ?",
                (to_rfc3339(now), action_id),
            )
            self._append(db, event, by_store=True)
        return record

    def _still_holds(
        self,
        db: sqlite3.Connection,
        record: ActionRecord,
        approval_id: str | None,
        conditions: StartConditions,
    ) -> datetime:
        """Everything that can change after the decision is read again inside
        ``begin_action``'s transaction.

        Add to this function, not beside it. Between the guard's last look and this
        transaction lies a call to a credential broker, which can take seconds. A denial, a
        switch or a cancellation that is on file by now must win. Returns the time it all
        held.
        """
        intent = record.intent
        item, spent = None, False
        votes: list[Vote] = []
        if approval_id is not None:
            item, spent = self._load_approval(db, approval_id)
            votes = self._votes(db, approval_id)
        _rules.check_approval(record, item, spent=spent)
        run = db.execute("SELECT state FROM runs WHERE run_id = ?", (intent.run_id,)).fetchone()
        _rules.check_not_stopped(
            run_status=None if run is None else codec.loads(run[0], dict).get("status"),
            switched_off=self._switched_off(db, conditions.switches),
        )
        now = conditions.clock()  # after the lock was taken, however long that took
        behind = self._people_behind(db, record, conditions.conflicts_with)
        _rules.check_people(record, item, votes, behind=behind, now=now)
        _rules.check_fresh(
            record,
            envelope=item is None,
            grant=conditions.grant_expires_at,
            facts=conditions.facts_expire_at,
            now=now,
        )
        for check in conditions.limits:
            _rules.check_limit_matches(check, intent)
            _rules.check_headroom(check, *self._spent(db, check, now))
        return now

    def people_behind(self, action_id: str, capabilities: frozenset[str]) -> frozenset[str]:
        """Who did one of these on the same resource. See ``Store.people_behind``."""
        with self._reading() as db:
            return self._people_behind(db, self._load_action(db, action_id), capabilities)

    @staticmethod
    def _people_behind(
        db: sqlite3.Connection, record: ActionRecord, capabilities: frozenset[str]
    ) -> frozenset[str]:
        intent = record.intent
        if intent.resource is None or not capabilities:
            return frozenset()
        marks = ", ".join("?" * len(capabilities))
        did = (
            "SELECT action_id, principal_id FROM actions WHERE tenant = ? AND action_id <> ?"
            f" AND (resource = ? COLLATE NOCASE OR resource_tag = ?) AND capability IN ({marks})"
            f" AND status NOT IN ({_sql_set(_rules.CAME_TO_NOTHING)})"
        )
        values = (
            intent.tenant,
            intent.action_id,
            intent.resource,
            record.resource_tag,
            *sorted(capabilities),
        )
        rows = db.execute(
            f"WITH did AS ({did}) SELECT principal_id FROM did UNION SELECT v.approver_id"
            " FROM did JOIN approvals p ON p.action_id = did.action_id"
            " JOIN votes v ON v.approval_id = p.approval_id",
            values,
        )
        return frozenset(row[0] for row in rows)

    @staticmethod
    def _votes(db: sqlite3.Connection, approval_id: str) -> list[Vote]:
        rows = db.execute(
            "SELECT body FROM votes WHERE approval_id = ? ORDER BY n", (approval_id,)
        ).fetchall()
        return [codec.loads(row[0], Vote) for row in rows]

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
        An id in capitals is the same id, because most systems of record see it so.
        There is no upper bound on time: an action started by a machine whose clock
        runs ahead still counts.
        """
        column = _rules.SCOPE_FIELD[check.limit.scope]
        rows = db.execute(
            "SELECT currency, amount FROM actions WHERE tenant = ? AND capability = ?"
            f" AND {column} = ? COLLATE NOCASE AND status IN ({_sql_set(COUNTS_TOWARD_LIMITS)})"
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
        db: sqlite3.Connection, tenant: str, capability: str, principal_id: str, key: str
    ) -> str | None:
        row = db.execute(
            "SELECT body FROM actions WHERE tenant = ? AND capability = ? AND principal_id = ?"
            f" AND idempotency_key = ? AND status IN ({_sql_set(HOLDS_KEY)})",
            (tenant, capability, principal_id, key),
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

    def _save_action(self, db: sqlite3.Connection, record: ActionRecord) -> ActionRecord:
        """Write the record. One that settles gets its retention class fixed here."""
        settled_at = None
        if record.status in SETTLED:
            settled_at = to_rfc3339(record.updated_at)
            if record.retention_class is None:
                record = replace(record, retention_class=self._setting(db, _DEFAULT_RETENTION))
        if record.retention_class is not None:
            names.check_identifier("retention_class", record.retention_class)
        db.execute(
            "UPDATE actions SET status = ?, settled_at = ?, retention_class = ?, body = ?"
            " WHERE action_id = ?",
            (
                record.status.value,
                settled_at,
                record.retention_class,
                codec.dumps(record),
                record.intent.action_id,
            ),
        )
        return record

    def _note_windows(self, db: sqlite3.Connection, limits: Sequence[LimitCheck]) -> None:
        """Remember the longest limit window ever used, for ``dispose``."""
        known = timedelta(microseconds=int(self._setting(db, _LONGEST_WINDOW) or 0))
        longest = max((check.limit.window for check in limits), default=known)
        if longest > known:
            self._set(db, _LONGEST_WINDOW, str(longest // timedelta(microseconds=1)))

    @staticmethod
    def _setting(db: sqlite3.Connection, name: str) -> str | None:
        row = db.execute("SELECT value FROM settings WHERE name = ?", (name,)).fetchone()
        return None if row is None else str(row[0])

    @staticmethod
    def _set(db: sqlite3.Connection, name: str, value: str) -> None:
        db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (name, value))

    # -- approvals ------------------------------------------------------------

    def save_approval(self, item: ApprovalItem) -> None:
        """Open one approval item. The action it is bound to must already exist."""
        with self._transaction() as db:
            if db.execute(
                "SELECT 1 FROM approvals WHERE approval_id = ?", (item.approval_id,)
            ).fetchone():
                raise ContractViolation(f"approval {item.approval_id} already exists")
            action = self._load_action(db, item.action_id)
            if action.intent.digest != item.action_digest:
                raise DigestMismatch("the approval item describes a different action")
            _rules.check_votable(item, action)
            db.execute(
                "INSERT INTO approvals (approval_id, action_id, queue, after_the_fact, body)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    item.approval_id,
                    item.action_id,
                    item.requirement.queue,
                    item.after_the_fact,
                    codec.dumps(item),
                ),
            )

    def approval(self, approval_id: str) -> tuple[ApprovalItem, tuple[Vote, ...], bool]:
        """An item, every vote cast on it, and whether it has been spent."""
        with self._reading() as db:
            item, spent = self._load_approval(db, approval_id)
            votes = self._votes(db, approval_id)
        return item, tuple(votes), spent

    def add_vote(
        self, vote: Vote, event: EventDraft, *, cast_before: int | None = None
    ) -> None:
        """Record one vote and its event. See ``Store.add_vote``."""
        with self._transaction() as db:
            item, spent = self._load_approval(db, vote.approval_id)
            if spent:
                raise ReplayDetected(f"approval {vote.approval_id} was already spent")
            action = self._load_action(db, item.action_id)
            if action.redacted:
                raise ContractViolation("what this item was about has been disposed of")
            _rules.check_votable(item, action)
            if (vote.action_digest, vote.packet_digest) != (item.action_digest, item.packet_digest):
                raise DigestMismatch("the vote is about something else")
            _rules.check_vote_again(
                item, self._votes(db, vote.approval_id), vote, cast_before=cast_before
            )
            db.execute(
                "INSERT INTO votes (approval_id, approver_id, body) VALUES (?, ?, ?)",
                (vote.approval_id, vote.approver_id, codec.dumps(vote)),
            )
            self._append(db, event)

    def approvals(self, *, queue: str | None = None) -> tuple[ApprovalItem, ...]:
        """Items somebody can still decide, oldest first. See ``Store.approvals``."""
        where, values = _where(spent=0, queue=queue)
        with self._reading() as db:
            rows = db.execute(
                f"SELECT body FROM approvals{where} AND action_id NOT IN"
                " (SELECT action_id FROM actions WHERE redacted = 1)"
                " AND action_id IN (SELECT action_id FROM actions WHERE CASE after_the_fact"
                f" WHEN 1 THEN status NOT IN ({_sql_set(_rules.NEVER_RAN)})"
                f" ELSE status IN ({_sql_set(_rules.VOTABLE)}) END) ORDER BY n",
                values,
            ).fetchall()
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
        """Append one event to the chain. See ``Store.append`` for a platform's start."""
        with self._transaction() as db:
            self._check_start(db, event)
            return self._append(db, event)

    @staticmethod
    def _check_start(db: sqlite3.Connection, event: EventDraft) -> None:
        if event.event_type == names.PLATFORM_STARTED:
            earlier = db.execute(
                "SELECT payload FROM events WHERE run_id = ? AND event_type = ?",
                (names.PLATFORM, names.PLATFORM_STARTED),
            )
            _rules.check_start(event, [codec.loads(row[0], dict) for row in earlier])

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

        Also checks the protected detail. A missing payload, or an action without its
        content, is accepted only when a disposal event in the chain names it.
        """
        with self._reading() as db:
            head = EMPTY
            expected: dict[str, tuple[int, str | None]] = {}
            disposed: set[str] = set()
            blanked: set[str] = set()
            for row in db.execute(
                f"SELECT {_EVENT_COLUMNS}, event_hash FROM events ORDER BY sequence"
            ):
                event = _event(row[:-1])
                head = check_link(head, event, row[-1])
                if event.protected_ref is not None:
                    expected[event.protected_ref] = (event.sequence, event.protected_digest)
                if event.event_type == names.PROTECTED_DISPOSED:
                    disposed.update(event.payload["refs"])
                    blanked.update(event.payload["action_ids"])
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
            for (action_id,) in db.execute("SELECT action_id FROM actions WHERE redacted = 1"):
                if action_id not in blanked:
                    raise EvidenceChainBroken(f"action {action_id} was blanked without a disposal")

    def protected(self, ref: str, *, reader: Principal, reason: str) -> Mapping[str, Any]:
        """Read restricted detail. The read is itself recorded.

        The record and the read are one transaction: if the event cannot be
        written, nothing is returned.
        """
        check_reader(reader)
        if not reason.strip():
            raise ContractViolation("reading protected detail needs a reader and a reason")
        with self._transaction() as db:
            row = db.execute(
                f"SELECT {_EVENT_COLUMNS} FROM events WHERE protected_ref = ?", (ref,)
            ).fetchone()
            if row is None:
                raise ContractViolation("there is no protected detail with that reference")
            source = _event(row)
            foreign = source.tenant != reader.tenant
            if foreign:
                draft = names.reader_refused(
                    reader, run_id=source.run_id, tenant=source.tenant, ref=ref
                )
                self._append(db, draft)
            else:
                payload = self._read_protected(db, source, reader, reason)
        if foreign:  # out here, so that the record of it is kept
            raise ContractViolation("that protected detail belongs to another tenant")
        return payload

    def _read_protected(
        self, db: sqlite3.Connection, source: EvidenceEvent, reader: Principal, reason: str
    ) -> Mapping[str, Any]:
        ref = source.protected_ref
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
                actor=reader.id,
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
        """Remove what was kept under one class and settled before ``before``.

        See ``Store.dispose``. An event about a stored action follows that action: its
        class and its settlement decide, not the event's own. Otherwise the arguments
        in the proposal, written before any rule was known, would go before the rest.

        The longest limit window is the longest one any started action was checked
        against. Before introducing a longer limit, check what was already disposed.
        """
        if not authority.strip():
            raise ContractViolation("a disposal needs an authority")
        cutoff = to_rfc3339(before)
        with self._transaction() as db:
            window = timedelta(microseconds=int(self._setting(db, _LONGEST_WINDOW) or 0))
            if window and before > self._clock() - window:
                raise ContractViolation("the cutoff is inside a limit's window; use an earlier one")
            if (days := self._setting(db, _RETENTION_DAYS)) is not None:
                _rules.check_kept_long_enough(
                    retention_class, _plain(days), before=before, now=self._clock()
                )
            removed: dict[str, dict[str, list[str]]] = {}

            def note(tenant: str, kind: str, item: str) -> None:
                lists = removed.setdefault(tenant, {"refs": [], "action_ids": [], "run_ids": []})
                lists[kind].append(item)

            for tenant, action_id in self._blank_actions(db, cutoff, retention_class):
                note(tenant, "action_ids", action_id)
            for tenant, ref in self._drop_details(db, cutoff, retention_class):
                note(tenant, "refs", ref)
            for tenant, run_id in self._drop_runs(db, cutoff, retention_class):
                note(tenant, "run_ids", run_id)
            total = 0
            for tenant, lists in removed.items():
                longest = max(len(items) for items in lists.values())
                total += sum(len(items) for items in lists.values())
                for start in range(0, longest, DISPOSAL_BATCH):
                    batch = {k: v[start : start + DISPOSAL_BATCH] for k, v in lists.items()}
                    self._append(
                        db,
                        EventDraft(
                            domain=EventDomain.HUMAN,
                            event_type=names.PROTECTED_DISPOSED,
                            run_id=names.PLATFORM,
                            tenant=tenant,
                            actor=authority,
                            payload={
                                **batch,
                                "count": len(batch["refs"]),
                                "action_count": len(batch["action_ids"]),
                                "run_count": len(batch["run_ids"]),
                                "disposed_class": retention_class,
                            },
                        ),
                        by_store=True,
                    )
            if total:
                # A new value each time: whoever cleaned up after the last disposal then
                # cannot take away the mark of this one.
                self._set(db, _NOT_CLEAN, new_id("dsp"))
        if total:
            with self._lock:
                if self._db is not None:
                    self._erase_leftovers(self._db)
        return total

    def _blank_actions(
        self, db: sqlite3.Connection, cutoff: str, retention_class: str
    ) -> list[tuple[str, str]]:
        rows = db.execute(
            "SELECT tenant, action_id, action_digest, status FROM actions a"
            f" WHERE redacted = 0 AND status IN ({_sql_set(SETTLED)})"
            f" AND retention_class = ? AND settled_at < ? AND run_id NOT IN {_HELD_RUNS}"
            " ORDER BY tenant, n",
            (retention_class, cutoff),
        ).fetchall()
        rows = [
            row
            for row in rows
            if row[3] in _rules.NEVER_RAN or not self._under_review(db, row[1])
        ]
        for _, action_id, action_digest, _ in rows:
            blank = _redact.action(self._load_action(db, action_id), action_digest=action_digest)
            db.execute(
                "UPDATE actions SET subject = NULL, resource = NULL, amount = NULL,"
                " currency = NULL, redacted = 1, body = ? WHERE action_id = ?",
                (codec.dumps(blank), action_id),
            )
            for approval_id, body in db.execute(
                "SELECT approval_id, body FROM approvals WHERE action_id = ?", (action_id,)
            ).fetchall():
                item = _redact.approval(codec.loads(body, ApprovalItem))
                db.execute(
                    "UPDATE approvals SET body = ? WHERE approval_id = ?",
                    (codec.dumps(item), approval_id),
                )
                for n, cast in db.execute(
                    "SELECT n, body FROM votes WHERE approval_id = ?", (approval_id,)
                ).fetchall():
                    vote = _redact.vote(codec.loads(cast, Vote))
                    db.execute("UPDATE votes SET body = ? WHERE n = ?", (codec.dumps(vote), n))
        return [(row[0], row[1]) for row in rows]

    def _under_review(self, db: sqlite3.Connection, action_id: str) -> bool:
        """Whether an emergency still waits for its review, or for the rest of it. What the
        reviewers have to look at may not go before they are done."""
        reviews = db.execute(
            "SELECT approval_id, body FROM approvals WHERE action_id = ? AND after_the_fact = 1",
            (action_id,),
        ).fetchall()
        return any(
            not _rules.is_answered(codec.loads(body, ApprovalItem), self._votes(db, approval_id))
            for approval_id, body in reviews
        )

    @staticmethod
    def _drop_details(
        db: sqlite3.Connection, cutoff: str, retention_class: str
    ) -> list[tuple[str, str]]:
        rows = db.execute(
            "SELECT e.tenant, p.ref FROM protected p JOIN events e ON e.protected_ref = p.ref"
            " LEFT JOIN actions a ON a.action_id = e.action_id"
            " WHERE e.recorded_at < ? AND CASE WHEN a.action_id IS NULL"
            "  THEN e.retention_class = ?"
            "  ELSE a.redacted = 1 AND a.retention_class = ? END"
            f" AND e.run_id NOT IN {_HELD_RUNS}"
            f" AND (e.subject_ref IS NULL OR e.subject_ref NOT IN {_HELD_SUBJECTS})"
            " ORDER BY e.tenant, e.sequence",
            (cutoff, retention_class, retention_class),
        ).fetchall()
        db.executemany("DELETE FROM protected WHERE ref = ?", [(ref,) for _, ref in rows])
        return rows

    def _drop_runs(
        self, db: sqlite3.Connection, cutoff: str, retention_class: str
    ) -> list[tuple[str, str]]:
        """The state of ended runs, once every action of the run is gone. One that has not
        ended can still go on, and would then have lost its place, its budget and its owner.
        A run that never acted has only the default class to go by.

        How the run ended stays for good, and nothing else. Its id can be used again, and
        without this note the same id would start afresh."""
        notes = {codec.dumps({"status": status}) for status in ENDED_RUNS}
        ended = ", ".join(f"'{status}'" for status in sorted(ENDED_RUNS))
        rows = db.execute(
            "SELECT coalesce((SELECT tenant FROM events e WHERE e.run_id = r.run_id LIMIT 1), ?),"
            " r.run_id FROM runs r WHERE r.saved_at < ?"
            f" AND json_extract(r.state, '$.status') IN ({ended})"
            " AND NOT EXISTS (SELECT 1 FROM actions a WHERE a.run_id = r.run_id AND redacted = 0)"
            " AND CASE WHEN EXISTS (SELECT 1 FROM actions a WHERE a.run_id = r.run_id)"
            "  THEN EXISTS (SELECT 1 FROM actions a WHERE a.run_id = r.run_id"
            "   AND a.retention_class = ?)"
            "  ELSE ? = ? END"
            f" AND r.run_id NOT IN {_HELD_RUNS}"
            f" AND r.state NOT IN ({', '.join('?' * len(notes))})",
            (
                names.PLATFORM,
                cutoff,
                retention_class,
                retention_class,
                self._setting(db, _DEFAULT_RETENTION),
                *sorted(notes),
            ),
        ).fetchall()
        for _, run_id in rows:
            (state,) = db.execute("SELECT state FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            note = codec.dumps({"status": str(codec.loads(state, dict)["status"])})
            db.execute("UPDATE runs SET state = ? WHERE run_id = ?", (note, run_id))
        return rows

    def use_default_retention(
        self,
        class_id: str,
        *,
        days: Mapping[str, int | None] | None = None,
        start: EventDraft | None = None,
    ) -> None:
        """Set the class for events and actions that no rule gave one, and with ``days``
        the shortest time of every class. See ``Store.use_default_retention``.

        Kept in the database, so every process that opens the file agrees. It applies
        from now on: an event's class is part of its hash and cannot be changed.
        """
        names.check_identifier("retention class", class_id)
        with self._transaction() as db:
            if start is not None:
                self._check_start(db, start)
                self._append(db, start)
            self._set(db, _DEFAULT_RETENTION, class_id)
            if days is not None:
                # Another application may share this store and know other classes.
                known = _plain(self._setting(db, _RETENTION_DAYS) or "{}")
                self._set(db, _RETENTION_DAYS, canonical_json({**known, **days}))

    def set_hold(
        self,
        *,
        hold_id: str,
        active: bool,
        authority: str,
        run_id: str | None = None,
        subject_ref: str | None = None,
    ) -> None:
        """Place or lift a legal hold on one run or one person. See ``Store.set_hold``.

        Holds add up, and all must be lifted. Lifting one that does not exist is an
        error: a silent typo would leave the real one in place.
        """
        if (run_id is None) == (subject_ref is None):
            raise ContractViolation("a hold is on one run or on one person")
        if subject_ref is not None:
            names.check_subject_ref(subject_ref)
        key = ("run" if run_id is not None else "subject", run_id or subject_ref, hold_id)
        with self._transaction() as db:
            held = db.execute(
                "SELECT 1 FROM holds WHERE kind = ? AND target = ? AND hold_id = ?", key
            ).fetchone()
            if active and held is None:
                db.execute("INSERT INTO holds VALUES (?, ?, ?)", key)
            elif not active:
                if held is None:
                    raise ContractViolation(f"there is no such hold {hold_id!r} to lift")
                db.execute("DELETE FROM holds WHERE kind = ? AND target = ? AND hold_id = ?", key)
            tenant = db.execute(
                "SELECT tenant FROM events WHERE run_id = ? ORDER BY sequence LIMIT 1", (run_id,)
            ).fetchone()
            self._append(
                db,
                EventDraft(
                    domain=EventDomain.HUMAN,
                    event_type=names.HOLD_SET if active else names.HOLD_LIFTED,
                    run_id=names.PLATFORM if run_id is None else run_id,
                    tenant=names.PLATFORM if tenant is None else tenant[0],
                    actor=authority,
                    payload={"hold_id": hold_id},
                    subject_ref=subject_ref,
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
            retention_class=draft.retention_class or self._setting(db, _DEFAULT_RETENTION),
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
        """Checkpoint a run. Contract types and Decimals come back as they were."""
        text = codec.dumps(dict(state))
        with self._transaction() as db:
            self._run_going(db, run_id)
            self._put_run(db, run_id, text)

    def swap_run(
        self,
        run_id: str,
        state: Mapping[str, Any],
        *,
        was: Mapping[str, Any] | None,
        event: EventDraft | None = None,
    ) -> bool:
        """Checkpoint a run unless somebody else did since. See ``Store.swap_run``."""
        text = codec.dumps(dict(state))
        expected = None if was is None else codec.dumps(dict(was))
        with self._transaction() as db:
            stored = self._run_going(db, run_id)
            if stored != expected:
                return False
            self._put_run(db, run_id, text)
            if event is not None:
                self._append(db, event)
        return True

    @staticmethod
    def _run_going(db: sqlite3.Connection, run_id: str) -> str | None:
        """The stored checkpoint, if any. Refuses for a run that has ended."""
        row = db.execute("SELECT state FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        if codec.loads(row[0], dict).get("status") in ENDED_RUNS:
            raise ContractViolation(f"run {run_id} has ended")
        return str(row[0])

    def _put_run(self, db: sqlite3.Connection, run_id: str, text: str) -> None:
        db.execute(
            "INSERT OR REPLACE INTO runs VALUES (?, ?, ?)",
            (run_id, to_rfc3339(self._clock()), text),
        )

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

    def raise_run_class(
        self, run_id: str, data_class: DataClass = DataClass.PUBLIC
    ) -> DataClass:
        """The highest class this run has read, once ``data_class`` counts too. Only grows."""
        asking = data_class is DataClass.PUBLIC
        with self._reading() if asking else self._transaction() as db:
            row = db.execute(
                "SELECT data_class FROM run_classes WHERE run_id = ?", (run_id,)
            ).fetchone()
            held = DataClass.PUBLIC if row is None else DataClass(row[0])
            if data_class.rank <= held.rank:
                return held
            db.execute(
                "INSERT OR REPLACE INTO run_classes VALUES (?, ?)", (run_id, data_class.value)
            )
        return data_class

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
                    # An open field holds no spaces, so the exact name is with the reason.
                    payload={"scope": re.sub(r"\s", "_", scope), "off": off},
                    protected={"reason": reason, "scope": scope},
                ),
                by_store=True,
            )

    def switched_off(self, scopes: Sequence[str]) -> str | None:
        """The first of ``scopes`` that is switched off, if any."""
        with self._reading() as db:
            return self._switched_off(db, scopes)

    @staticmethod
    def _switched_off(db: sqlite3.Connection, scopes: Sequence[str]) -> str | None:
        off = {row[0] for row in db.execute("SELECT scope FROM switches")}
        return next((scope for scope in scopes if scope in off), None)


def _where(**filters: Any) -> tuple[str, list[Any]]:
    """A WHERE clause from the filters that are set. Names come from this module only."""
    used = {name: value for name, value in filters.items() if value is not None}
    clause = " AND ".join(f"{name} = ?" for name in used)
    return (f" WHERE {clause}" if clause else ""), list(used.values())


_UNREADABLE: Final = object()


def _plain(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except ValueError:
        value = _UNREADABLE
    if value is _UNREADABLE:
        # Not chained: a JSON error carries the whole text it failed on.
        raise EvidenceChainBroken("a stored payload cannot be read")
    if not isinstance(value, dict):
        raise EvidenceChainBroken("a stored payload is not an object")
    return value


def _event(row: Sequence[Any]) -> EvidenceEvent:
    data = dict(zip(_EVENT_COLUMNS.split(", "), row, strict=True))
    data["payload"] = _plain(data["payload"])
    return event_from_json(data)

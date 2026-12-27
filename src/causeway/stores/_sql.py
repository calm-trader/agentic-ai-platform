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
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import TracebackType
from typing import Any, Final, Self
from urllib.parse import unquote

from ..canonical import canonical_json, to_rfc3339
from ..contracts.action import (
    ActionIntent,
    ExecutionReceipt,
    ResultClass,
    named_ids,
    resource_key,
)
from ..contracts.evidence import EventDomain, EvidenceEvent
from ..contracts.human import ApprovalItem, DecisionOutcome, Vote
from ..contracts.identity import DataClass, Principal, check_reader, person_key, subject_key
from ..contracts.limits import LimitCheck, LimitScope, limit_key
from ..contracts.risk import Touches
from ..contracts.store import (
    COUNTS_TOWARD_LIMITS,
    ENDED_RUNS,
    HOLDS_KEY,
    ONLY_WITH_ITS_CHANGE,
    OPEN_OUTCOMES,
    SETTLED,
    TOLD_BY,
    ActionHistory,
    ActionRecord,
    ActionStatus,
    ActionSummary,
    AddressLinks,
    AddressUndos,
    ChainHead,
    EventDraft,
    StartConditions,
    Undo,
    UndoNames,
    address_restorations,
    asked_again,
    net_total,
    recorded_undo,
    undo_states,
)
from ..errors import (
    ContractViolation,
    DigestMismatch,
    EvidenceChainBroken,
    KeyConflict,
    LimitReached,
    PolicyDenied,
    ReplayDetected,
    StoreUnavailable,
)
from ..evidence import events as names
from ..evidence.chain import EMPTY, check_link, event_from_json, protected_digest
from ..ids import new_id
from . import _redact, _rules, codec

SCHEMA_VERSION: Final = 10
STORED_FORMS: Final = {
    9: "d79b27cabe1c4c1f2a40c41630a293036cd0a3e1fc44e33604451dd525f06360",
    10: "5875d726d3c96120c40291f4dda3b229ac01f150dd7b5314c6e8c8ecb15dcc45",
}
APPLICATION_ID: Final = 0x43575331
BACKUP_ID: Final = 0x43575342
"""The mark of a backup, until a person turns the switch ``all`` on in it."""
"""Marks the file as a Causeway store, so another program's file is refused."""

DISPOSAL_BATCH: Final = names.MAX_OPEN_ITEMS
_ADDRESS_WINDOW: Final = timedelta(hours=72)


def _sql_set(statuses: frozenset[ActionStatus]) -> str:
    return ", ".join(f"'{status.value}'" for status in sorted(statuses))


FORMER_KEYS: Final = """
    CREATE TABLE IF NOT EXISTS former_keys (
        tag TEXT NOT NULL,
        capability TEXT NOT NULL,
        action_id TEXT NOT NULL REFERENCES actions (action_id),
        PRIMARY KEY (tag, capability, action_id)
    )
"""
SUBJECT_FORM = "subject_key TEXT NOT NULL DEFAULT ''"
SUBJECT_KEYS = (
    "CREATE INDEX IF NOT EXISTS actions_party ON actions (tenant, subject_key, started_at)"
)
SUBJECT_COLUMN = "subject_tag TEXT NOT NULL DEFAULT ''"
_LINKS = (
    "capability, json_extract(body, '$.fields.compensation'), "
    "json_extract(body, '$.fields.undoes.$set')"
)
_COUNTED = f"status IN ({_sql_set(COUNTS_TOWARD_LIMITS)})"
_ADDRESS = (
    "(json_extract(body, '$.fields.writes_address')"
    " OR json_extract(body, '$.fields.can_restore_address'))"
)
# Only declarations. No party, resource or reply id belongs here.
ADDRESS_LINKS: Final = (
    "CREATE INDEX IF NOT EXISTS actions_address_links"
    f" ON actions (tenant, {_LINKS}, {_ADDRESS}) WHERE {_COUNTED}"
)
_DECIDED_AT = "json_extract(body, '$.fields.decided_at.$datetime')"
# Direct store clients can have only the subject reference.
_PARTY = "coalesce(json_extract(body, '$.fields.party_tag'), subject_tag)"
PARTY_INDEXES = (
    f"CREATE INDEX IF NOT EXISTS actions_party_links ON actions (tenant, {_PARTY}, {_LINKS},"
    f" currency, amount) WHERE {_COUNTED}",
    f"CREATE INDEX IF NOT EXISTS actions_party_request ON actions (tenant, {_PARTY}, resource_tag)",
)
HISTORY_INDEXES = (
    "CREATE INDEX IF NOT EXISTS votes_person"
    f" ON votes (approver_id COLLATE NOCASE, {_DECIDED_AT})",
    "CREATE INDEX IF NOT EXISTS actions_key ON actions (tenant, idempotency_key)"
    " WHERE idempotency_key IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS actions_subject"
    " ON actions (tenant, subject COLLATE NOCASE, started_at)",
    "CREATE INDEX IF NOT EXISTS actions_target"
    " ON actions (tenant, resource COLLATE NOCASE, started_at)",
    "CREATE INDEX IF NOT EXISTS actions_person"
    " ON actions (tenant, principal_key, started_at)",
    "CREATE INDEX actions_person_tag ON actions (tenant, principal_tag, started_at)"
    " WHERE redacted = 1",
    "CREATE INDEX actions_erased ON actions (tenant, started_at) WHERE redacted = 1",
    "CREATE INDEX IF NOT EXISTS actions_time ON actions (tenant, started_at)",
    "CREATE INDEX IF NOT EXISTS approvals_action ON approvals (action_id)",
    "CREATE INDEX IF NOT EXISTS events_actor_subject"
    " ON events (tenant, actor, event_type, coalesce(subject_ref, ''))",
)


SCHEMA: Final = (
    f"""
    CREATE TABLE actions (
        n INTEGER PRIMARY KEY AUTOINCREMENT,
        action_id TEXT NOT NULL UNIQUE,
        action_digest TEXT NOT NULL,
        run_id TEXT NOT NULL,
        tenant TEXT NOT NULL,
        capability TEXT NOT NULL,
        principal_id TEXT NOT NULL,
        principal_key TEXT,
        principal_tag TEXT,
        subject TEXT,
        resource TEXT,
        resource_tag TEXT,
        review_scope TEXT,
        amount TEXT,
        currency TEXT,
        idempotency_key TEXT,
        status TEXT NOT NULL,
        started_at TEXT,
        settled_at TEXT,
        retention_class TEXT,
        redacted INTEGER NOT NULL DEFAULT 0,
        body TEXT NOT NULL,
        {SUBJECT_COLUMN},
        {SUBJECT_FORM}
    )
    """,
    # The database itself holds the rule that a person's key has one live action.
    f"""
    CREATE UNIQUE INDEX actions_live_key 
    ON actions (tenant, capability, principal_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL AND status IN ({_sql_set(HOLDS_KEY)})
    """,
    FORMER_KEYS,
    """
    CREATE TABLE action_parties (
        action_id TEXT NOT NULL REFERENCES actions (action_id),
        tenant TEXT NOT NULL,
        party_key TEXT,
        party_tag TEXT
    )
    """,
    "CREATE INDEX parties_action ON action_parties (action_id)",
    "CREATE INDEX parties_key ON action_parties (tenant, party_key)",
    "CREATE INDEX parties_tag ON action_parties (tenant, party_tag)",
    "CREATE INDEX actions_window ON actions (tenant, capability, started_at)",
    "CREATE INDEX actions_status ON actions (status)",
    "CREATE INDEX actions_run ON actions (run_id)",
    "CREATE INDEX actions_resource ON actions (resource COLLATE NOCASE)",
    "CREATE INDEX actions_resource_tag ON actions (resource_tag)",
    "CREATE INDEX actions_review ON actions (review_scope)",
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
    *HISTORY_INDEXES,
    *PARTY_INDEXES,
    ADDRESS_LINKS,
    SUBJECT_KEYS,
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
        seen TEXT NOT NULL,
        PRIMARY KEY (run_id, label)
    )
    """,
    """
    CREATE TABLE run_classes (
        run_id TEXT NOT NULL,
        data_class TEXT NOT NULL,
        seen TEXT NOT NULL,
        PRIMARY KEY (run_id, data_class)
    )
    """,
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
        self._tag: Callable[[str, str], str] | None = None
        self._releases: tuple[int, dict[str, _rules.Release]] = (0, {})
        """The release of each app that decides, as far as the starts were read."""
        self._pid = os.getpid()
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = self._connect()

    def _connect(self) -> sqlite3.Connection:
        db = self._open()
        db.create_function("person_key", 1, person_key, deterministic=True)
        db.create_function("principal_limit", 1, lambda value: limit_key(
            LimitScope.PRINCIPAL, value), deterministic=True)
        return db

    # -- provided by the subclass ---------------------------------------------

    @property
    def durable(self) -> bool:
        """Whether state survives a restart."""
        raise NotImplementedError

    def alone(self) -> bool:
        """Whether nobody else has this data open. See ``Store.alone``."""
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
        _rules.check_told(intent, names.ACTION_PROPOSED, events, to=record.status)
        body = codec.dumps(record)
        principal = limit_key(LimitScope.PRINCIPAL, intent.principal_id)
        # Statements cite amounts for policy and approval. Only payments spend money.
        money = record.touches is None or Touches.MONEY in record.touches
        with self._transaction() as db:
            nonce = record.delegation.body.nonce
            if db.execute("SELECT 1 FROM nonces WHERE nonce = ?", (nonce,)).fetchone():
                raise ReplayDetected("this delegation was already used for an action")
            if db.execute(
                "SELECT 1 FROM actions WHERE action_id = ?", (intent.action_id,)
            ).fetchone():
                raise ContractViolation(f"action {intent.action_id} already exists")
            keys = {name: pair[0] for name, pair in record.former_tags.items()}
            keys[intent.capability] = intent.idempotency_key
            for name, key in keys.items():
                if key is not None and self._holder(
                    db, intent.tenant, name, intent.principal_id, key,
                ):
                    raise KeyConflict("another live action holds this idempotency key")
            db.execute(
                "INSERT INTO actions (action_id, action_digest, run_id, tenant, capability, "
                " principal_id, subject, resource, resource_tag, review_scope, amount, currency,"
                " idempotency_key, status, body, subject_tag, subject_key, principal_key,"
                " principal_tag) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    intent.action_id,
                    # Now, while the salt exists. Disposal destroys it.
                    intent.digest,
                    intent.run_id,
                    intent.tenant,
                    intent.capability,
                    intent.principal_id,
                    intent.subject,
                    resource_key(intent.resource) if intent.resource is not None else None,
                    record.resource_tag or None,
                    _rules.review_scope(record, self._tag),
                    # Text, never REAL: SQLite would add money up in floating point.
                    str(intent.amount) if money and intent.amount is not None else None,
                    intent.currency,
                    intent.idempotency_key,
                    record.status.value,
                    body,
                    record.subject_tag or "",
                    intent.party or "",
                    principal,
                    self._principal_tag(intent.tenant, principal),
                ),
            )
            # A worker still using an old name must find this action too.
            for name, (key, _) in record.former_tags.items():
                if key is not None:
                    db.execute("INSERT INTO former_keys VALUES (?, ?, ?)",
                               (key, name, intent.action_id))
            db.execute("INSERT INTO nonces VALUES (?, ?)", (nonce, intent.action_id))
            for event in events:
                self._append(db, event, with_change=True)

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
        run_id: str | None = None,
        subject: str | None = None,
    ) -> tuple[ActionRecord, ...]:
        """Actions, oldest first. Used for recovery and separation of duties."""
        where, values = _where(
            status=None if status is None else status.value, tenant=tenant,
            run_id=run_id,
            redacted=0 if resource is not None or subject is not None else None,
            resource=resource_key(resource) if resource is not None else None,
            subject_key=subject_key(subject),
        )
        with self._reading() as db:
            rows = db.execute(f"SELECT body FROM actions{where} ORDER BY n", values).fetchall()
        return tuple(codec.loads(row[0], ActionRecord) for row in rows)

    def overview(self, statuses: Collection[ActionStatus]) -> tuple[ActionSummary, ...]:
        """Actions in these states, without their content. See ``Store.overview``."""
        with self._reading() as db:
            rows = db.execute(
                "SELECT action_id, run_id, tenant, capability,"
                " json_extract(body, '$.fields.intent.fields.capability_version'), status,"
                " json_extract(body, '$.fields.updated_at.\"$datetime\"') AS since"
                f" FROM actions WHERE status IN ({_sql_set(frozenset(statuses))})"
                " ORDER BY since, n"
            ).fetchall()
        return tuple(
            ActionSummary(
                action_id=row[0],
                run_id=row[1],
                tenant=row[2],
                capability=row[3],
                capability_version=row[4],
                status=ActionStatus(row[5]),
                since=datetime.fromisoformat(row[6]),
            )
            for row in rows
        )

    @staticmethod
    def _delivery(
        db: sqlite3.Connection, record: ActionRecord, reply: dict[str, Any],
    ) -> ActionRecord:
        """Bind each reply once, whether it came from dispatch or lookup."""
        record = SqlStore._item_slot(db, record, reply.pop("given_item", record.given_item))
        ref = reply.pop("given_ref", record.given_ref)
        _rules.check_reference(record, ref)
        return replace(record, given_ref=ref)

    @staticmethod
    def _item_slot(
        db: sqlite3.Connection, record: ActionRecord, index: int | None,
    ) -> ActionRecord:
        """Only recorded progress can open a new slot for a reply."""
        if index == record.given_item:
            return record
        if type(index) is int and 0 <= index < len(record.item_tags):
            if record.given_item is None and index == 0:
                return replace(record, given_item=index)
            row = db.execute(
                "SELECT payload FROM events WHERE run_id = ? AND action_id = ?"
                " AND event_type = ? ORDER BY json_extract(payload, '$.index') DESC LIMIT 1",
                (record.intent.run_id, record.intent.action_id, names.ITEM_DONE),
            ).fetchone()
            if row:
                last = json.loads(row[0])
                if last["outcome"] == "done" and last["index"] + 1 == index:
                    return replace(record, given_item=index, given_ref=None)
        raise ContractViolation("reference: wrong delivery: check the original item")

    def move_action(
        self,
        action_id: str,
        *,
        expected: ActionStatus,
        to: ActionStatus,
        events: Sequence[EventDraft],
        approval: ApprovalItem | None = None,
        **changes: Any,
    ) -> ActionRecord:
        """Compare-and-set one legal transition, with the event that tells it and, when it
        starts to wait, the question it waits for. See ``Store.move_action``.

        ``STARTED`` is refused here. Only ``begin_action`` reaches it, because only
        ``begin_action`` checks the limits and spends the approval.
        """
        if to is ActionStatus.STARTED:
            raise ContractViolation("only begin_action can start an action")
        with self._transaction() as db:
            before = self._load_action(db, action_id)
            before = self._delivery(db, before, changes)
            record = _rules.moved(
                before, expected=expected, to=to, at=self._clock(), changes=changes
            )
            if TOLD_BY[expected, to] == names.ACTION_RECONCILED:
                events = [
                    _rules.counted(record, e) if e.event_type == names.ACTION_RECONCILED else e
                    for e in events
                ]
            _rules.check_told(record.intent, TOLD_BY[expected, to], events, to=to)
            _rules.check_question(to, approval, events)
            if approval is not None:
                self._open_item(db, approval, before)
                record = replace(record, approval_id=approval.approval_id)
            record = self._save_action(db, record)
            for event in events:
                self._append(db, event, with_change=True)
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
        with self._transaction() as db:
            record = self._load_action(db, action_id)
            _rules.check_told(
                record.intent, names.ACTION_STARTED, [event], to=ActionStatus.STARTED
            )
            if (expected is ActionStatus.WAITING and record.status is ActionStatus.DENIED
                    and record.reason_code == "approval_denied"):
                raise PolicyDenied("approval: denied: check votes", reason_code="approval_denied")
            if record.status is not expected:
                raise ReplayDetected(f"action {action_id} is already {record.status}")
            (proposed,) = db.execute(
                "SELECT action_digest FROM actions WHERE action_id = ?", (action_id,)
            ).fetchone()
            if record.intent.digest != proposed:
                raise DigestMismatch("the stored action is not the one that was proposed")
            now = self._still_holds(db, record, approval_id, conditions)
            if record.tier and record.tier.has_side_effect:
                undos = self._restorations(db, record.intent.tenant, conditions.address_undos)
                if record.intent.capability in undos:
                    record = replace(record, can_restore_address=True)
            self._note_windows(db, conditions.limits)
            if approval_id is not None:
                db.execute("UPDATE approvals SET spent = 1 WHERE approval_id = ?", (approval_id,))
            approvers = _rules.good_yes(self._votes(db, approval_id), now) if approval_id else ()
            record = _rules.moved(
                record, expected=expected, to=ActionStatus.STARTED, at=now, changes=changes
            )
            record = replace(
                record, approvers=approvers, approval_id=approval_id,
                quantities={
                    c.limit.of: record.intent.arguments[c.limit.of]
                    for c in conditions.limits if c.limit.of
                },
                start_sequence=self._head(db).sequence + 1,
            )
            record = self._save_action(db, record)
            db.execute(
                "UPDATE actions SET started_at = ? WHERE action_id = ?",
                (to_rfc3339(now), action_id),
            )
            # A later release can name this start as a possible restoration.
            # The subject and resource already have their own indexes.
            intent = record.intent
            if intent.party_arguments and (record.tier is None or record.tier.has_side_effect):
                extra = {resource_key(v) for v in named_ids(intent, change=True)}
                extra.discard(intent.party or "")
                if intent.resource:
                    extra.discard(resource_key(intent.resource))
                db.executemany(
                    "INSERT INTO action_parties VALUES (?, ?, ?, ?)",
                    ((action_id, intent.tenant, key, names.party_tag(self._tag, intent.tenant, key)
                      if self._tag else None) for key in extra),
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
        self._check_run(db, intent.run_id, self._switched_off(db, conditions.switches))
        now = conditions.clock()  # after the lock was taken, however long that took
        behind = self._people_behind(db, record, conditions.conflicts_with)
        _rules.check_people(record, item, votes, behind=behind, now=now)
        _rules.check_fresh(
            record,
            envelope=item is None,
            build=conditions.build,
            waiver=conditions.waiver_ends_at,
            grant=conditions.grant_expires_at,
            facts=conditions.facts_expire_at,
            now=now,
        )
        self._check_release(db, intent.capability, conditions.release, now)
        listed = set(item.address_changes) if item else set()
        voters = set(map(person_key, _rules.good_yes(votes, now)))
        for change, _ in self._address_warnings(db, record, now, conditions.address_undos):
            action = change.intent.action_id
            if (item is None or action not in listed
                    or (change.item_tags
                        and change.list_start != item.packet.address_starts.get(action))):
                raise PolicyDenied(
                    "address: changed since the decision: ask for a new approval",
                    reason_code="stale_decision",
                )
            if voters.intersection(map(person_key, change.behind_address)):
                raise PolicyDenied(
                    "address: a person behind the change approved: ask another reviewer",
                    reason_code="separation_of_duties",
                )
        if record.touches and Touches.MONEY in record.touches:
            self._check_payment(db, intent)
        if intent.capability == "say.quote" and self._tag:
            page = names.page_tag(self._tag, intent.tenant, intent.arguments["citation"])
            if db.execute(
                "SELECT 1 FROM events WHERE run_id = ? AND event_type = ?"
                " AND json_extract(payload, '$.page') = ?",
                (names.RETRIEVAL_WITHDRAWN, names.RETRIEVAL_WITHDRAWN, page),
            ).fetchone():
                raise PolicyDenied(
                    "quotation: page withdrawn: cite a currently reviewed page",
                    reason_code="source_not_reviewed",
                )
        if intent.capability.startswith("say.") and "action" in intent.arguments:
            source = self._load_action(db, intent.arguments["action"])
            self._action_history(db, source, conditions.undo_names).check_statement()
        for check in conditions.limits:
            _rules.check_limit_matches(check, intent)
            check = replace(check, action_id=intent.action_id)
            _rules.check_headroom(check, *self._spent(db, check, now, conditions.undo_names))
        return now

    def action_history(
        self, source: ActionRecord, undo_names: UndoNames = recorded_undo,
    ) -> ActionHistory:
        with self._reading() as db:
            return self._action_history(db, source, undo_names)

    @staticmethod
    def _action_history(
        db: sqlite3.Connection, source: ActionRecord, undo_names: UndoNames,
    ) -> ActionHistory:
        intent = source.intent
        if source.status not in HOLDS_KEY:
            later = _retries(db, source)
            return ActionHistory(retried=asked_again(source, later))
        if not source.start_sequence:
            return ActionHistory()
        if source.redacted and source.subject_tag and not source.party_tag:
            return ActionHistory(Undo.UNCLEAR)
        scope = (source.intent.tenant, _party_of(source))
        related = _related(db, scope, {source.intent.capability}, undo_names, source)
        records = _history(db, scope, related, source=source) if related else (source,)
        states = undo_states(records, undo_names)
        return ActionHistory(states[intent.action_id], intent.action_id in states.shared)

    def check_payment(self, intent: ActionIntent) -> None:
        with self._reading() as db:
            self._check_payment(db, intent)

    def _check_payment(self, db: sqlite3.Connection, intent: ActionIntent) -> None:
        # A shared resource can belong to another subject. With either resource
        # missing only payments of this subject can match.
        resource = resource_key(intent.resource) if intent.resource is not None else None
        rows = db.execute(
            "SELECT body FROM actions WHERE currency IS ? AND amount IS NOT NULL"
            f" AND status IN ({_sql_set(OPEN_OUTCOMES)}) AND n IN ("
            " SELECT n FROM actions WHERE tenant = ? AND resource = ? COLLATE NOCASE"
            " UNION ALL SELECT n FROM actions WHERE tenant = ?"
            " AND subject_key = ?"
            " AND (resource IS NULL OR ? IS NULL))",
            (intent.currency, intent.tenant, resource, intent.tenant, intent.party or "", resource),
        )
        _rules.check_payment(intent, (codec.loads(row[0], ActionRecord) for row in rows))

    def _check_release(
        self, db: sqlite3.Connection, capability: str, worker: tuple[str, str] | None,
        now: datetime,
    ) -> None:
        """Refuse a worker whose rules or whose name for this capability were replaced.

        It does not know the new name, so its limits would miss what was done under it.
        """
        seen, releases = self._releases
        for sequence, payload in db.execute(
            "SELECT sequence, payload FROM events"
            " WHERE run_id = ? AND event_type = ? AND sequence > ? ORDER BY sequence",
            (names.PLATFORM, names.PLATFORM_STARTED, seen),
        ).fetchall():
            start = codec.loads(payload, dict)
            app = start.get("app", "")
            seen, releases = sequence, {
                **releases, app: _rules.next_release(releases.get(app), start)
            }
        self._releases = seen, releases
        name = _rules.scope_in_the_open(capability)
        if not any(name in r.names for r in releases.values()) and any(
            name in r.gone for r in releases.values()
        ):
            raise PolicyDenied(
                "capability: renamed or retired by a newer release: restart this worker",
                reason_code="stale_code",
            )
        if worker is None:
            return
        newest = releases.get(worker[0])
        if newest is not None and not newest.allows(worker[1], now):
            raise PolicyDenied(
                "release: a newer release of this app has started: restart this worker, or go "
                "back to its rules under a new AppSpec.version",
                reason_code="stale_code",
            )

    def start_item(self, action_id: str, at: datetime) -> None:
        with self._transaction() as db:
            record = self._load_action(db, action_id)
            if record.status is not ActionStatus.STARTED or not record.item_tags:
                raise ContractViolation("list: no active delivery: check the record")
            self._save_action(db, replace(record, last_item_start=at,
                                          item_starts=record.item_starts + 1))

    def address_links(self, tenants: frozenset[str] | None = None) -> tuple[AddressLinks, ...]:
        """Each tenant has its own graph, including when the app serves all tenants."""
        with self._reading() as db:
            if tenants is None:
                tenants = frozenset(row[0] for row in db.execute(
                    f"SELECT DISTINCT tenant FROM actions WHERE {_COUNTED}"
                ))
            return tuple(self._address_links(db, tenant) for tenant in tenants)

    @staticmethod
    def _address_links(db: sqlite3.Connection, tenant: str) -> AddressLinks:
        # An unmarked return may be the only link to its own undo.
        rows = db.execute(
            f"SELECT DISTINCT {_LINKS}, {_ADDRESS} FROM actions WHERE {_COUNTED} AND tenant = ?",
            (tenant,),
        )
        return tuple((name, undo, frozenset(json.loads(originals)), bool(marked))
                     for name, undo, originals, marked in rows)

    def _restorations(
        self, db: sqlite3.Connection, tenant: str, current: AddressUndos,
    ) -> frozenset[str]:
        links = self._address_links(db, tenant)
        if callable(current):
            return current(links)
        # Older callers supply the set of current names without a registry.
        return address_restorations(links, set(), known=current)

    def address_warnings(
        self, action_id: str, now: datetime, address_undos: AddressUndos,
    ) -> tuple[tuple[ActionRecord, datetime], ...]:
        with self._reading() as db:
            return self._address_warnings(db, self._load_action(db, action_id), now, address_undos)

    def _address_warnings(
        self, db: sqlite3.Connection, record: ActionRecord, now: datetime,
        address_undos: AddressUndos,
    ) -> tuple[tuple[ActionRecord, datetime], ...]:
        """A start counts in either role. A return never cancels an earlier start."""
        if not record.checks_address:
            return ()
        intent = record.intent
        undos = self._restorations(db, intent.tenant, address_undos)
        ids = named_ids(intent)
        keys = {resource_key(value) for value in ids}
        subject, people = self._party_match(intent.tenant, "subject", keys)
        resource, targets = self._party_match(intent.tenant, "resource", keys)
        extra, arguments = self._party_match(intent.tenant, "party", keys)
        latest = (
            "max(started_at, coalesce(json_extract(body,"
            " '$.fields.last_item_start.$datetime'), started_at))"
        )
        where = (
            f"tenant = ? AND {_COUNTED} AND {latest} > ?"
            f" AND ({_ADDRESS} OR capability IN (SELECT value FROM json_each(?)))"
        )
        values = (intent.tenant, to_rfc3339(now - _ADDRESS_WINDOW), json.dumps(sorted(undos)))
        if self._tag is None and db.execute(
            f"SELECT 1 FROM actions WHERE redacted = 1 AND {where}", values,
        ).fetchone():
            raise ContractViolation(
                "address: missing tag key: open the store through Platform.build"
            )
        rows = db.execute(
            f"SELECT body, {latest} AS latest FROM actions NOT INDEXED WHERE {where}"
            f" AND n IN ({subject} UNION ALL {resource} UNION ALL {extra})"
            " ORDER BY latest DESC, json_extract(body, '$.fields.start_sequence') DESC",
            (*values, *people, *targets, *arguments),
        )
        return tuple((codec.loads(body, ActionRecord), datetime.fromisoformat(at))
                     for body, at in rows)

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
        # Look up the row ids from the two resource indexes. Otherwise SQLite
        # can choose to walk every use of a capability in this tenant.
        did = (
            "SELECT action_id, principal_id FROM actions NOT INDEXED"
            " WHERE tenant = ? AND action_id <> ?"
            " AND n IN (SELECT n FROM actions WHERE tenant = ?"
            " AND redacted = 0 AND resource = ? COLLATE NOCASE"
            " UNION ALL SELECT n FROM actions WHERE resource_tag = ?)"
            f" AND capability IN ({marks})"
            f" AND status NOT IN ({_sql_set(_rules.CAME_TO_NOTHING)})"
        )
        values = (
            intent.tenant,
            intent.action_id,
            intent.tenant,
            resource_key(intent.resource),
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
        self, checks: Sequence[LimitCheck], *, now: datetime,
        undo_names: UndoNames = recorded_undo,
    ) -> Mapping[str, tuple[Decimal, int]]:
        """Current totals for each check's key, for simulation and dashboards.

        When two checks share a key, such as a daily and a monthly limit on one
        person, the larger totals are returned. Ask for one check at a time to tell
        them apart.
        """
        totals: dict[str, tuple[Decimal, int]] = {}
        with self._reading() as db:
            for check in checks:
                amount, count = self._spent(db, check, now, undo_names)
                held = totals.get(check.key, (Decimal(0), 0))
                totals[check.key] = (max(amount, held[0]), max(count, held[1]))
        return totals

    def _principal_tag(self, tenant: str, key: str) -> str | None:
        return self._tag("party", canonical_json(["principal", tenant, key])) if self._tag else None

    def _party_match(
        self, tenant: str, column: str, keys: set[str], since: str | None = None,
    ) -> tuple[str, list[str]]:
        """Compare live keys and retained tags in separate spaces."""
        tags: set[str] = set()
        if column == "principal_id":
            live, saved = "principal_key", "principal_tag"
            tags.update(t for key in keys if (t := self._principal_tag(tenant, key)))
        else:
            live = "subject_key" if column == "subject" else "resource COLLATE NOCASE"
            saved = f"{column} COLLATE NOCASE"
            if self._tag is not None:
                tag = names.resource_tag if column == "resource" else names.party_tag
                tags.update(tag(self._tag, tenant, key) for key in keys)
        if self._tag and keys and (not tags or "" in tags):
            what = "limit" if since else "address"
            raise ContractViolation(
                f"{what}: missing tag key: open the store through Platform.build"
            )
        raw, kept = json.dumps(sorted(keys)), json.dumps(sorted(tags))
        if column == "party":
            return (
                "SELECT n FROM actions WHERE action_id IN ("
                " SELECT action_id FROM action_parties WHERE tenant = ?"
                " AND party_key IN (SELECT value FROM json_each(?))"
                " UNION ALL SELECT action_id FROM action_parties WHERE tenant = ?"
                " AND party_tag IN (SELECT value FROM json_each(?)))",
                [tenant, raw, tenant, kept],
            )
        window = " AND started_at > ?" if since else ""
        bounds = [tenant, since] if since else [tenant]
        return (
            f"SELECT n FROM actions WHERE tenant = ?{window} AND redacted = 0"
            f" AND {live} IN (SELECT value FROM json_each(?))"
            f" UNION ALL SELECT n FROM actions WHERE tenant = ?{window} AND redacted = 1"
            f" AND {saved} IN (SELECT value FROM json_each(?))",
            [*bounds, raw, *bounds, kept],
        )

    def _spent(
        self, db: sqlite3.Connection, check: LimitCheck, now: datetime, undo_names: UndoNames,
    ) -> tuple[Decimal, int]:
        """Amount in the check's currency, and number of actions in any currency.

        A count is not per currency, or paying in a second currency would double it.
        An id in capitals is the same id, because most systems of record see it so.
        There is no upper bound on time: an action started by a machine whose clock
        runs ahead still counts.
        """
        column = _rules.SCOPE_FIELD[check.limit.scope]
        match = f"{column} = ?"
        values = [check.tenant, to_rfc3339(now - check.limit.window)]
        if column != "tenant":
            match, parties = self._party_match(
                check.tenant, column, {check.comparison_key}, values[1],
            )
            retained = column
            if column == "principal_id":
                # A bare store can erase before a limit exists. Only those untagged
                # rows need the audit id. Signed starts always have a tag.
                retained = "principal_tag"
                match += (
                    " UNION ALL SELECT n FROM actions WHERE tenant = ? AND started_at > ?"
                    " AND redacted = 1"
                    " AND principal_tag IS NULL AND principal_limit(principal_id) = ?"
                )
                parties.extend([*values, check.comparison_key])
            match = f"n IN ({match})"
            values.extend(parties)
            if self._tag is None and db.execute(
                f"SELECT 1 FROM actions WHERE tenant = ? AND started_at > ?"
                f" AND redacted = 1 AND {retained} IS NOT NULL", values[:2],
            ).fetchone():
                raise ContractViolation(
                    "limit: missing tag key: open the store through Platform.build"
                )
        else:
            values.append(check.key)
        query = f" WHERE tenant = ? AND started_at > ? AND {match} AND {_COUNTED}"
        if column != "tenant":
            # Look up the matching row ids. Scanning every start in the window is unbounded.
            query = " NOT INDEXED" + query
        if check.capability is None:
            query += " AND amount IS NOT NULL"
        else:
            family = (check.capability, *check.formerly)
            query += f" AND capability IN ({','.join('?' * len(family))})"
            values.extend(family)
        unit = check.limit.of
        if unit is None and check.currency is None:
            (count,) = db.execute("SELECT count(*) FROM actions" + query, values).fetchone()
            return Decimal(0), count

        # Count every call, including other currencies. Read amounts as text:
        # SQLite's sum would round them to floating point.
        value = "json_extract(body, '$.fields.quantities')" if unit else "amount"
        rows = db.execute(
            f"SELECT action_id, {_PARTY}, capability, currency, {value} FROM actions" + query,
            values,
        )
        counted: set[str] = set()
        amounts: dict[str, list[tuple[str, Decimal | int]]] = {}
        for action_id, subject, name, currency, raw in rows:
            counted.add(action_id)
            if raw is None or (not unit and currency != check.currency):
                continue
            amount = codec.loads(raw, dict).get(unit) if unit else Decimal(raw)
            if amount is not None:
                amounts.setdefault(subject, []).append((name, amount))

        proposal = self._load_action(db, check.action_id) if check.action_id else None
        if proposal:
            amounts.setdefault(_party_of(proposal), [])
        plain: list[tuple[str, Decimal | int]] = []
        records: list[ActionRecord] = []
        for subject, entries in amounts.items():
            scope = (check.tenant, subject)
            wanted = {name for name, _ in entries}
            current = proposal if proposal and _party_of(proposal) == subject else None
            if current:
                wanted.add(current.intent.capability)
            related = _related(db, scope, wanted, undo_names, current, currency=check.currency)
            plain.extend(entry for entry in entries if entry[0] not in related)
            if related:
                records.extend(_history(db, scope, related, check))
        total = net_total(records, counted, proposal, check, undo_names, plain=plain)
        return total, len(counted)

    @staticmethod
    def _holder(
        db: sqlite3.Connection, tenant: str, capability: str, principal_id: str, key: str
    ) -> str | None:
        row = db.execute(
            "SELECT body FROM actions WHERE tenant = ? AND capability = ? AND principal_id = ?"
            f" AND idempotency_key = ? AND status IN ({_sql_set(HOLDS_KEY)})"
            " UNION ALL SELECT a.body FROM former_keys f JOIN actions a USING (action_id)"
            " WHERE f.tag = ? AND f.capability = ? AND a.tenant = ? AND a.principal_id = ?"
            f" AND a.status IN ({_sql_set(HOLDS_KEY)})",
            (tenant, capability, principal_id, key, key, capability, tenant, principal_id),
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
        if record.status in SETTLED or record.accepted_by_person:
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

    def _window(self, db: sqlite3.Connection) -> timedelta:
        return timedelta(microseconds=int(self._setting(db, _LONGEST_WINDOW) or 0))

    def _note_windows(self, db: sqlite3.Connection, limits: Sequence[LimitCheck]) -> None:
        """Remember the longest limit window ever used, for ``dispose``."""
        known = self._window(db)
        longest = max((check.limit.window for check in limits), default=known)
        if longest > known:
            self._set(db, _LONGEST_WINDOW, str(longest // timedelta(microseconds=1)))

    @staticmethod
    def _setting(db: sqlite3.Connection, name: str) -> str | None:
        row = db.execute("SELECT value FROM settings WHERE name = ?", (name,)).fetchone()
        return None if row is None else str(row[0])

    def _set(self, db: sqlite3.Connection, name: str, value: str) -> None:
        if self._setting(db, name) != value:
            db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (name, value))

    # -- approvals ------------------------------------------------------------

    def save_review(self, item: ApprovalItem, event: EventDraft) -> None:
        """Open one review after the fact, with its event. See ``Store.save_review``."""
        if not item.after_the_fact:
            raise ContractViolation("an approval is opened by the move of its action to waiting")
        _rules.check_item_event(item, event, names.EMERGENCY_REVIEW_OPENED)
        with self._transaction() as db:
            self._open_item(db, item, self._load_action(db, item.action_id))
            self._append(db, event, with_change=True)

    @staticmethod
    def _review_scope(action: ActionRecord) -> tuple[str, tuple[str, ...]]:
        # The keyed scope covers the record. Check its capability names separately
        # so a rename works even after the subject and arguments have gone.
        family = (action.intent.capability, *action.former_tags)
        terms = (
            "a.review_scope = (SELECT review_scope FROM actions WHERE action_id = ?)"
            f" AND a.capability IN ({','.join('?' * len(family))})"
        )
        return terms, (action.intent.action_id, *family)

    def denials(self, intent: ActionIntent) -> tuple[tuple[ActionRecord, Vote], ...]:
        with self._reading() as db:
            action = self._load_action(db, intent.action_id)
            return self._denials(db, *self._review_scope(action))

    def refusal(self, intent: ActionIntent, request_tag: str) -> ActionRecord | None:
        # A key belongs to a principal even when the next request changes the resource.
        with self._reading() as db:
            denials = self._denials(
                db, "a.run_id = ? AND a.tenant = ? AND a.capability = ? AND a.principal_id = ?",
                (intent.run_id, intent.tenant, intent.capability, intent.principal_id),
                index="actions_run",
            )
            return _rules.refused_request(intent, request_tag, denials)

    def _denials(
        self, db: sqlite3.Connection, terms: str, values: tuple[str | None, ...],
        *, index: str = "actions_review",
    ) -> tuple[tuple[ActionRecord, Vote], ...]:
        rows = db.execute(
            f"SELECT a.body, v.body FROM actions a INDEXED BY {index}"
            " JOIN approvals p ON p.action_id = a.action_id"
            f" JOIN votes v ON v.approval_id = p.approval_id WHERE {terms}"
            " AND a.status = 'denied' AND p.after_the_fact = 0 ORDER BY v.n",
            values,
        )
        return tuple(
            (codec.loads(body, ActionRecord), vote) for body, cast in rows
            if (vote := codec.loads(cast, Vote)).outcome is DecisionOutcome.DENIED
        )

    def _check_requests(
        self, db: sqlite3.Connection, item: ApprovalItem, action: ActionRecord,
    ) -> None:
        """Check the packet and competing requests while holding the write lock."""
        intent, now = action.intent, item.requested_at
        denials = self._denials(db, *self._review_scope(action))
        if other := _rules.refused_request(intent, action.request_tag, denials, action.former_tags):
            raise _rules.denied_by_person(other.intent.action_id)
        recent = sum(v.decided_at > now - timedelta(days=1) for _, v in denials)
        if recent >= 3 and action.delegation.body.break_glass is None:
            raise LimitReached(
                "approval: three refusals in a day: wait until the first is a day old"
            )
        if recent and self._unanswered(db, action, now):
            raise LimitReached(
                "approval: a request is still open: wait for its answer or expiry"
            )
        history = _rules.earlier_noes(intent, now, denials)
        offset = len(item.address_changes)
        if history != item.packet.facts[offset:offset + len(history)]:
            raise PolicyDenied(
                "approval: another person just said no: prepare the packet again"
            )

    def _unanswered(
        self, db: sqlite3.Connection, action: ActionRecord, now: datetime,
    ) -> bool:
        terms, values = self._review_scope(action)
        waiting = db.execute(
            "SELECT p.body FROM actions a INDEXED BY actions_review"
            " JOIN approvals p ON p.action_id = a.action_id"
            f" WHERE {terms} AND (a.run_id = ? OR person_key(a.principal_id) = ?)"
            " AND a.status = 'waiting' AND p.after_the_fact = 0 AND p.spent = 0",
            (*values, action.intent.run_id, person_key(action.intent.principal_id)),
        )
        for (body,) in waiting:
            item = codec.loads(body, ApprovalItem)
            if item.expires_at > now:
                voters = _rules.good_yes(self._votes(db, item.approval_id), now)
                if len(voters) < item.requirement.quorum:
                    return True
        return False

    def _open_item(self, db: sqlite3.Connection, item: ApprovalItem, action: ActionRecord) -> None:
        if db.execute(
            "SELECT 1 FROM approvals WHERE approval_id = ?", (item.approval_id,)
        ).fetchone():
            raise ContractViolation(f"approval {item.approval_id} already exists")
        intent = action.intent
        if (item.action_id, item.action_digest) != (intent.action_id, intent.digest):
            raise DigestMismatch("the approval item describes a different action")
        if (item.run_id, item.tenant) != (intent.run_id, intent.tenant):
            raise ContractViolation("the approval item names another run or tenant")
        _rules.check_votable(item, action)
        if not item.after_the_fact:
            self._check_requests(db, item, action)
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

    def settle_action(
        self, record: ActionRecord, event: EventDraft, receipt: ExecutionReceipt, quorum: int
    ) -> None:
        """A first vote cannot release the key, even if another process is voting."""
        intent = record.intent
        with self._transaction() as db:
            current = self._load_action(db, intent.action_id)
            if (current != record or current.settled_by_person
                    or current.status not in (ActionStatus.UNKNOWN, ActionStatus.UNVERIFIED)):
                raise ContractViolation("settlement: action changed: read the record again")
            _rules.check_about(intent.action_id, intent.run_id, intent.tenant, event)
            settlers = set(map(person_key, record.settlers))
            if event.event_type != names.SETTLEMENT or person_key(event.actor) in settlers:
                raise ContractViolation("settlement: already voted: ask another person")
            self._append(db, event, with_change=True)
            record = replace(record, settlers=record.settlers | {event.actor})
            happened = event.payload["happened"]
            if not happened and len(settlers) + 1 < quorum:
                self._save_action(db, record)
                return
            status, receipt = _rules.settled_receipt(receipt, happened)
            reason = "settled_by_person"
            if happened and receipt.verified is None:
                reason = "not_checked"
            elif happened and record.reason_code == "wrong_record":
                reason = "wrong_record"
            closing = replace(
                event, domain=EventDomain.TOOL, event_type=names.ACTION_RECONCILED,
                payload=_rules.settlement_outcome(status, receipt), protected=None,
            )
            _rules.check_told(intent, TOLD_BY[record.status, status], [closing], to=status)
            self._save_action(db, replace(
                record, status=status, settled_by_person=True, updated_at=self._clock(),
                reason_code=reason,
                receipt=None if status is ActionStatus.NOT_EXECUTED else receipt,
            ))
            self._append(db, closing, with_change=True)

    def verify_settled(
        self, record: ActionRecord, verified: bool | None, event: EventDraft, **reply: Any,
    ) -> None:
        """A pending check can learn an id without changing the settled delivery."""
        with self._transaction() as db:
            current = self._load_action(db, record.intent.action_id)
            if (current != record or not current.settled_by_person or current.redacted
                    or not current.verification_pending or not current.receipt):
                raise ContractViolation("settlement: no check pending: read the record again")
            receipt = current.receipt
            fields = reply.pop("pending_fields", {})
            clear = reply.pop("clear_labels", current.clear_labels)
            output = reply.pop("output", receipt.output)
            released = reply.pop("released", current.released)
            for detail in reply.pop("disclosures", ()):
                intent = current.intent
                _rules.check_about(intent.action_id, intent.run_id, intent.tenant, detail)
                self._append(db, detail)
            index = reply.get("given_item")
            pending = receipt.items_done
            if reply and (type(index) is not type(pending) or index != pending):
                raise ContractViolation("reference: wrong delivery: use the pending receipt index")
            current = self._delivery(db, current, reply)
            receipt = replace(receipt, output=output)
            current = replace(current, receipt=receipt, pending_fields=fields,
                              clear_labels=clear, released=released)
            if verified is None:
                if current != record:
                    self._save_action(db, current)  # Keep the partial reply.
                return
            if (current.status not in (ActionStatus.PART_DONE, ActionStatus.SUCCEEDED)
                    or type(verified) is not bool):
                raise ContractViolation("list: no check pending: read the record again")
            receipt = replace(receipt, verified=verified)
            if verified:
                assert receipt.items_done is not None
                partial = current.status is ActionStatus.PART_DONE
                result = ResultClass.PART_DONE if partial else ResultClass.SUCCESS
                receipt = replace(receipt, items_done=receipt.items_done + 1, result_class=result)
            closing = replace(event, payload=_rules.settlement_outcome(current.status, receipt))
            _rules.check_told(current.intent, names.ACTION_RECONCILED, [closing], to=current.status)
            self._save_action(db, replace(
                current, receipt=receipt,
                reason_code="settled_by_person" if verified else "unverified",
                updated_at=self._clock(),
            ))
            self._append(db, closing, with_change=True)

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
            _rules.check_item_event(item, event, names.VOTE_CAST, outcome=vote.outcome.value)
            if event.actor != vote.approver_id:
                raise ContractViolation("the event names somebody else as the voter")
            if vote.outcome is DecisionOutcome.APPROVED:
                (said,) = db.execute(
                    "SELECT count(*) FROM votes v WHERE person_key(approver_id) = ?"
                    f" AND {_DECIDED_AT} > ?"
                    " AND json_extract(body, '$.fields.outcome.$enum[1]') = ?"
                    " AND ? = (SELECT json_extract(p.body, '$.fields.tenant') FROM approvals p"
                    " WHERE p.approval_id = v.approval_id)",
                    (person_key(vote.approver_id), to_rfc3339(vote.decided_at - timedelta(hours=1)),
                     DecisionOutcome.APPROVED.name, item.tenant),
                ).fetchone()
                if said >= item.requirement.max_per_hour:
                    raise ContractViolation(
                        f"this person said yes {said} times in the last hour, and more is not "
                        "reading: ask another reviewer, or set max_per_hour for this queue"
                    )
            db.execute(
                "INSERT INTO votes (approval_id, approver_id, body) VALUES (?, ?, ?)",
                (vote.approval_id, vote.approver_id, codec.dumps(vote)),
            )
            self._append(db, event, with_change=True)
            if vote.outcome is DecisionOutcome.DENIED and not item.after_the_fact:
                denied = _rules.moved(
                    action, expected=ActionStatus.WAITING, to=ActionStatus.DENIED,
                    at=self._clock(), changes={"reason_code": "approval_denied"},
                )
                self._save_action(db, denied)
                self._append(db, replace(
                    event, event_type=names.POLICY_DENIED, domain=EventDomain.POLICY,
                    payload={"public_code": "denied", "retryable": False},
                    protected={"reason_code": "approval_denied"},
                ), with_change=True)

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

    def append(
        self, event: EventDraft, *,
        given_ref: str | int | None = None, given_item: int | None = None,
    ) -> EvidenceEvent:
        """Append one event to the chain. See ``Store.append`` for a platform's start."""
        with self._transaction() as db:
            self._check_start(db, event)
            reply = None
            if given_item is not None or given_ref is not None:
                if (event.event_type != names.ITEM_DONE or type(given_item) is not int
                        or given_item != event.payload.get("index")):
                    raise ContractViolation("reference: wrong event: supply item progress")
                reply = dict(given_item=given_item, given_ref=given_ref)
            if (event.event_type.startswith("app.")
                    or event.event_type == names.DELEGATION_ATTENUATED):
                self._check_run(db, event.run_id)
            return self._append(db, event, reply=reply)

    def _progress(self, db: sqlite3.Connection, draft: EventDraft) -> EvidenceEvent | None:
        """Return the first link for this item before changing the reply or chain."""
        row = db.execute(
            f"SELECT {_EVENT_COLUMNS} FROM events WHERE run_id = ? AND action_id = ?"
            " AND event_type = ? AND json_extract(payload, '$.index') = ?"
            " ORDER BY sequence LIMIT 1",
            (draft.run_id, draft.action_id, names.ITEM_DONE, draft.payload["index"]),
        ).fetchone()
        if row is None:
            return None
        previous = _event(row)
        # An omitted class was fixed at the first append, even if the default changed.
        draft = replace(draft, retention_class=draft.retention_class or previous.retention_class)
        if canonical_json(self._progress_draft(db, previous)) != canonical_json(draft):
            raise ContractViolation("progress: item already recorded: repeat the original event")
        return previous  # A committed retry.

    def _progress_draft(self, db: sqlite3.Connection, previous: EvidenceEvent) -> EventDraft:
        detail = self._protected_payload(db, previous) if previous.protected_ref else None
        return EventDraft(
            previous.domain, previous.event_type, previous.run_id, previous.tenant,
            previous.actor, previous.payload, detail, previous.action_id, previous.subject_ref,
            previous.retention_class,
        )

    def _check_start(
        self, db: sqlite3.Connection, event: EventDraft, shares_with: frozenset[str] = frozenset()
    ) -> None:
        if event.event_type == names.PLATFORM_STARTED:
            if "app" in event.payload and "environment" in event.payload:
                self._stamp(
                    db, event.payload["app"], event.payload["environment"], shares_with
                )
            earlier = db.execute(
                "SELECT payload FROM events WHERE run_id = ? AND event_type = ? ORDER BY sequence",
                (names.PLATFORM, names.PLATFORM_STARTED),
            )
            _rules.check_start(
                event, [codec.loads(row[0], dict) for row in earlier],
                lambda name: db.execute(
                    f"SELECT 1 FROM actions WHERE capability = ? AND {_COUNTED}", (unquote(name),)
                ).fetchone() is not None,
            )

    def events(
        self,
        *,
        run_id: str | None = None,
        subject_ref: str | None = None,
        after: int | None = None,
        limit: int | None = None,
    ) -> tuple[EvidenceEvent, ...]:
        """Read events in chain order, or a page of them. See ``Store.events``.

        The sequence is the table's own key, so a page starts where it should and reads
        nothing before it. Numbers are given out under the write lock, so none turns up late.
        """
        _rules.check_page(after, limit)
        where, values = _where(run_id=run_id, subject_ref=subject_ref)
        if after is not None:
            where += f" {'AND' if where else 'WHERE'} sequence > ?"
            values.append(after)
        with self._reading() as db:
            rows = db.execute(
                f"SELECT {_EVENT_COLUMNS} FROM events{where} ORDER BY sequence LIMIT ?",
                [*values, -1 if limit is None else limit],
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

    @staticmethod
    def _protected_payload(db: sqlite3.Connection, source: EvidenceEvent) -> Mapping[str, Any]:
        stored = db.execute(
            "SELECT salt, payload FROM protected WHERE ref = ?", (source.protected_ref,)
        ).fetchone()
        if stored is None:
            raise ContractViolation("that protected detail has been disposed of")
        payload = _plain(stored[1])
        if protected_digest(payload, stored[0]) != source.protected_digest:
            raise EvidenceChainBroken("that protected detail was changed")
        return payload

    def _read_protected(
        self, db: sqlite3.Connection, source: EvidenceEvent, reader: Principal, reason: str
    ) -> Mapping[str, Any]:
        payload = self._protected_payload(db, source)
        self._append(
            db,
            EventDraft(
                domain=EventDomain.HUMAN,
                event_type=names.PROTECTED_READ,
                run_id=source.run_id,
                tenant=source.tenant,
                actor=reader.id,
                payload={
                    "ref": source.protected_ref,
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
            window = self._window(db)
            if (days := self._setting(db, _RETENTION_DAYS)) is not None:
                _rules.check_kept_long_enough(
                    retention_class, _plain(days), before=before, now=self._clock()
                )
            removed: dict[str, dict[str, list[str]]] = {}

            def note(tenant: str, kind: str, item: str) -> None:
                lists = removed.setdefault(tenant, {"refs": [], "action_ids": [], "run_ids": []})
                lists[kind].append(item)

            for tenant, action_id in self._blank_actions(db, cutoff, retention_class, window):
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

    def _erase_parties(self, db: sqlite3.Connection, intent: ActionIntent) -> bool:
        """Keep only tags. A bare store may have had no tag key at start."""
        action = intent.action_id
        missing = False
        for row, key in db.execute(
            "SELECT rowid, party_key FROM action_parties WHERE action_id = ?"
            " AND coalesce(party_tag, '') = ''", (action,)
        ).fetchall():
            tag = names.party_tag(self._tag, intent.tenant, key) if self._tag else None
            if not tag:
                missing = True
            db.execute("UPDATE action_parties SET party_tag = ? WHERE rowid = ?", (tag, row))
        db.execute("UPDATE action_parties SET party_key = NULL WHERE action_id = ?", (action,))
        return missing

    def _blank_actions(
        self, db: sqlite3.Connection, cutoff: str, retention_class: str, window: timedelta,
    ) -> list[tuple[str, str]]:
        rows = db.execute(
            "SELECT tenant, action_id, action_digest, status, started_at, principal_tag"
            " FROM actions a"
            " WHERE redacted = 0"
            f" AND retention_class = ? AND settled_at < ? AND run_id NOT IN {_HELD_RUNS}"
            " ORDER BY tenant, n",
            (retention_class, cutoff),
        ).fetchall()
        rows = [
            row
            for row in rows
            if row[3] in _rules.NEVER_RAN or not self._under_review(db, row[1])
        ]
        now = self._clock()
        for _, action_id, action_digest, _, started, principal in rows:
            record = self._load_action(db, action_id)
            intent = record.intent
            counted = record.status in COUNTS_TOWARD_LIMITS
            subject = record.party_tag
            resource = record.resource_tag
            if counted and self._tag:
                if intent.party and not subject:
                    subject = names.party_tag(self._tag, intent.tenant, intent.party)
                if intent.resource and not resource:
                    resource = names.resource_tag(self._tag, intent.tenant, intent.resource)
                if not principal:
                    principal = self._principal_tag(
                        intent.tenant, limit_key(LimitScope.PRINCIPAL, intent.principal_id)
                    )
            missing_party = False
            if counted and ((intent.party and not subject) or (intent.resource and not resource)):
                missing_party = True
            if counted:
                missing_party = self._erase_parties(db, intent) or missing_party
            else:
                principal = None
                db.execute("DELETE FROM action_parties WHERE action_id = ?", (action_id,))
            if counted and (missing_party or not principal):
                first = datetime.fromisoformat(started)
                latest = max(first, record.last_item_start or first)
                recent = missing_party and latest > now - _ADDRESS_WINDOW
                if first > now - window or (recent and (
                    record.writes_address or record.can_restore_address
                    or intent.capability in self._restorations(db, intent.tenant, frozenset())
                )):
                    raise ContractViolation(
                        "disposal: missing tag inside a window: open through Platform.build"
                    )
            blank = _redact.action(record, action_digest=action_digest)
            keep_amount = counted and (blank.intent.amount is not None or self._tag is not None)
            db.execute(
                "UPDATE actions SET subject = ?, subject_key = '', resource = ?,"
                " principal_key = NULL, principal_tag = ?,"
                " amount = CASE WHEN ? THEN amount END, currency = CASE WHEN ? THEN currency END,"
                " redacted = 1, body = ? WHERE action_id = ?",
                (subject if counted else None, resource or None if counted else None,
                 principal or None, keep_amount, keep_amount, codec.dumps(blank), action_id),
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

    @staticmethod
    def _other_builds(
        db: sqlite3.Connection, build: str, tenants: frozenset[str] | None = None,
    ) -> int:
        """Read only the build. Older files lack fields needed for a full action."""
        return int(db.execute(
            "SELECT count(*) FROM actions WHERE status = ?"
            " AND json_extract(body, '$.fields.intent.fields.build') IS NOT ?"
            " AND (? OR tenant IN (SELECT value FROM json_each(?)))",
            (ActionStatus.WAITING.value, build, tenants is None, json.dumps(sorted(tenants or ()))),
        ).fetchone()[0])

    def use_default_retention(
        self,
        class_id: str,
        *,
        days: Mapping[str, int | None] | None = None,
        start: EventDraft | Callable[[datetime], EventDraft] | None = None,
        shares_with: frozenset[str] = frozenset(),
        build: str = "",
        tenants: frozenset[str] | None = None,
        tag: Callable[[str, str], str] | None = None,
    ) -> None:
        """Set the class for events and actions that no rule gave one, and with ``days``
        the shortest time of every class. See ``Store.use_default_retention``.

        Kept in the database, so every process that opens the file agrees. It applies
        from now on: an event's class is part of its hash and cannot be changed.
        """
        names.check_identifier("retention class", class_id)
        with self._transaction() as db:
            if start is not None:
                now = self._clock().astimezone(UTC)
                if callable(start):
                    start = start(now)
                self._check_start(db, start, shares_with)
                if start.event_type == names.PLATFORM_STARTED:
                    # Another worker can put an action on hold right up to this transaction.
                    count = self._other_builds(db, build, tenants) if build else None
                    payload = {**start.payload, "waiting_under_other_build": count}
                    start = replace(start, payload=payload)
                self._append(db, start, recorded_at=now)
            self._set(db, _DEFAULT_RETENTION, class_id)
            if days is not None:
                # Another application may share this store and know other classes.
                known = _plain(self._setting(db, _RETENTION_DAYS) or "{}")
                self._set(db, _RETENTION_DAYS, canonical_json({**known, **days}))

        if tag is not None:
            self._tag = tag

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
        self,
        db: sqlite3.Connection,
        draft: EventDraft,
        *,
        recorded_at: datetime | None = None,
        by_store: bool = False,
        with_change: bool = False,
        reply: dict[str, Any] | None = None,
    ) -> EvidenceEvent:
        """``with_change`` says that the change this event tells is in this transaction."""
        payload = names.check_draft(draft)
        if draft.event_type in ONLY_WITH_ITS_CHANGE and not (with_change or by_store):
            raise ContractViolation(f"{draft.event_type} is written with the change it tells")
        if draft.event_type in names.STORE_ONLY and not by_store:
            raise ContractViolation(f"only the store writes {draft.event_type}")
        if draft.event_type == names.ITEM_DONE:
            index = payload.get("index")
            if not draft.action_id or type(index) is not int:
                raise ContractViolation("progress: missing action or index: supply both")
            record = self._load_action(db, draft.action_id)
            intent = record.intent
            _rules.check_about(intent.action_id, intent.run_id, intent.tenant, draft)
            if reply:
                # The original id on the action will move on to the next item.
                stamp = protected_digest(
                    {"event": draft, "ref": reply["given_ref"]}, intent.salt,
                )
                draft = replace(draft, protected={**(draft.protected or {}), "reply_digest": stamp})
            if previous := self._progress(db, draft):
                return previous
            if record.status is not ActionStatus.STARTED:
                raise ContractViolation("reference: action closed: check the record")
            if reply:
                self._save_action(db, self._delivery(db, record, reply))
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
            recorded_at=recorded_at if recorded_at is not None else self._clock().astimezone(UTC),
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

    def marks_since(
        self, tenant: str, principal_id: str, subject: str | None, since: datetime
    ) -> tuple[frozenset[str], DataClass]:
        """The labels and highest class read across matching runs since this time."""
        # Only the first mint owns the run. A later mint may have lost a race for its id.
        if subject is not None:
            names.check_subject_ref(subject)
        owners = "SELECT run_id FROM events e WHERE tenant = ? AND actor = ? AND event_type = ?"
        args = [tenant, principal_id, names.DELEGATION_MINTED]
        if subject is not None:
            owners += " AND coalesce(subject_ref, '') IN ('', ?)"
            args.append(subject)
        owners += " AND sequence = (SELECT min(sequence) FROM events WHERE run_id = e.run_id)"
        args.append(to_rfc3339(since))
        with self._reading() as db:
            labels = db.execute(
                f"SELECT label FROM run_labels WHERE run_id IN ({owners}) AND seen >= ?", args
            )
            classes = db.execute(
                f"SELECT data_class FROM run_classes WHERE run_id IN ({owners}) AND seen >= ?", args
            )
            return frozenset(row[0] for row in labels), _highest(classes)

    def stamp(self, app: str, environment: str, shares_with: frozenset[str]) -> None:
        """Record or check which application and environment own the store."""
        with self._transaction() as db:
            self._stamp(db, app, environment, shares_with)

    def _stamp(
        self, db: sqlite3.Connection, app: str, environment: str, shares_with: frozenset[str]
    ) -> None:
        if not isinstance(shares_with, frozenset):
            raise ContractViolation(
                "store: sharing needs exact app names: use shares_store_with=frozenset({...})"
            )
        held = self._setting(db, "owner")
        if held is None:
            self._set(db, "owner", canonical_json([app, environment]))
            return
        owner, where = json.loads(held)
        if where != environment or (owner != app and owner not in shares_with):
            raise ContractViolation(
                f"store: this store belongs to {owner} in {where}: use a separate store"
            )

    def swap_run(
        self,
        run_id: str,
        state: Mapping[str, Any],
        *,
        was: Mapping[str, Any] | None,
        event: EventDraft | None = None,
        alive: str | None = None,
    ) -> bool:
        """Checkpoint a run unless somebody else did since. See ``Store.swap_run``."""
        text = codec.dumps(dict(state))
        expected = None if was is None else codec.dumps(dict(was))
        with self._transaction() as db:
            if alive is not None:
                self._check_run(db, alive)
            stored = self._run_going(db, run_id)
            if stored != expected:
                return False
            # An operator checked these actions. A start or a new approval
            # between that check and this write calls for a fresh decision.
            if event and event.domain is EventDomain.HUMAN and event.event_type == names.RUN_FAILED:
                current = dict(db.execute(
                    "SELECT action_id, status FROM actions WHERE run_id = ?", (run_id,)
                ))
                if current != (event.protected or {}).get("actions"):
                    return False
            self._put_run(db, run_id, text)
            if event is not None:
                self._append(db, event)
        return True

    @staticmethod
    def _check_run(db: sqlite3.Connection, run_id: str, switched_off: str | None = None) -> None:
        row = db.execute("SELECT state FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        _rules.check_not_stopped(
            run_status=None if row is None else codec.loads(row[0], dict).get("status"),
            switched_off=switched_off,
        )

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
            if labels:
                seen = to_rfc3339(self._clock())
                db.executemany(
                    "INSERT INTO run_labels VALUES (?, ?, ?)"
                    " ON CONFLICT DO UPDATE SET seen = max(seen, excluded.seen)",
                    [(run_id, label, seen) for label in sorted(labels)],
                )
            rows = db.execute("SELECT label FROM run_labels WHERE run_id = ?", (run_id,)).fetchall()
        return frozenset(row[0] for row in rows)

    def raise_run_class(
        self, run_id: str, data_class: DataClass = DataClass.PUBLIC
    ) -> DataClass:
        """The highest class this run has read, once ``data_class`` counts too. Only grows."""
        asking = data_class is DataClass.PUBLIC
        with self._reading() if asking else self._transaction() as db:
            # Refresh just the class read, even if a higher one was read yesterday.
            if not asking:
                db.execute(
                    "INSERT INTO run_classes VALUES (?, ?, ?)"
                    " ON CONFLICT DO UPDATE SET seen = max(seen, excluded.seen)",
                    (run_id, data_class.value, to_rfc3339(self._clock())),
                )
            return _highest(db.execute(
                "SELECT data_class FROM run_classes WHERE run_id = ?", (run_id,)
            ))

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
                    payload={"scope": _rules.scope_in_the_open(scope), "off": off},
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


def _party_of(record: ActionRecord) -> str:
    """The value of ``_PARTY`` for this record."""
    return record.party_tag or record.subject_tag or ""


def _retries(db: sqlite3.Connection, source: ActionRecord) -> Iterator[ActionRecord]:
    """A retry can use an old key for another subject or a new key for the same request."""
    yield source
    intent = source.intent
    keys = [intent.idempotency_key, *(pair[0] for pair in source.former_tags.values())]
    family = [intent.capability, *source.former_tags]
    rows = db.execute(
        "SELECT body FROM actions WHERE n > (SELECT n FROM actions WHERE action_id = ?)"
        f" AND status IN ({_sql_set(HOLDS_KEY)}) AND n IN ("
        f" SELECT n FROM actions WHERE tenant = ? AND {_PARTY} = ? AND resource_tag IS ?"
        " AND (? = '' OR coalesce(json_extract(body, '$.fields.written_tag'), '') IN ('', ?))"
        " AND (capability IN (SELECT value FROM json_each(?))"
        # The codec wraps maps with a dollar-prefixed key. Let asked_again check those.
        " OR EXISTS (SELECT 1 FROM json_each(body, '$.fields.former_tags')"
        " WHERE key IN (?, '$map')))"
        " UNION ALL SELECT n FROM actions WHERE tenant = ?"
        " AND idempotency_key IN (SELECT value FROM json_each(?))"
        " UNION ALL SELECT a.n FROM former_keys f JOIN actions a USING (action_id)"
        " WHERE f.tag = ? AND f.capability = ? AND a.tenant = ?)",
        (intent.action_id, intent.tenant, _party_of(source), source.resource_tag or None,
         source.written_tag, source.written_tag, json.dumps(family), intent.capability,
         intent.tenant, json.dumps(keys), intent.idempotency_key, intent.capability, intent.tenant),
    )
    for (body,) in rows:
        yield codec.loads(body, ActionRecord)


def _related(
    db: sqlite3.Connection, scope: tuple[str, str], wanted: set[str], undo_names: UndoNames,
    proposal: ActionRecord | None = None, *, currency: str | None = None,
) -> set[str]:
    """Keep only families joined by a possible undo. An undo may itself be undone,
    and two different payments may share one return.
    """
    query = (
        f"SELECT DISTINCT {_LINKS} FROM actions WHERE tenant = ? AND {_PARTY} = ?"
        f" AND {_COUNTED}"
    )
    if currency is not None:
        query += " AND amount IS NOT NULL AND currency = ?"
    rows = db.execute(query, (*scope, currency) if currency is not None else scope)
    edges: dict[str, set[str]] = {}
    present = set()

    def link(name: str, other: str) -> None:
        edges.setdefault(name, set()).add(other)
        edges.setdefault(other, set()).add(name)

    for name, compensation, undoes in rows:
        present.add(name)
        for other in undo_names(name, compensation):
            link(name, other)
        for other in json.loads(undoes):
            link(name, other)
    if proposal:
        name = proposal.intent.capability
        present.add(name)
        for other in proposal.undoes:
            link(name, other)
    found: set[str] = set()
    todo = list(wanted)
    while todo:
        name = todo.pop()
        for other in edges.get(name, ()):
            if other in present and other not in found:
                found.add(other)
                todo.append(other)
    return found


def _history(
    db: sqlite3.Connection, scope: tuple[str, str], related: set[str],
    check: LimitCheck | None = None, *, source: ActionRecord | None = None,
) -> Iterator[ActionRecord]:
    # A return may have a different resource, requester or start window.
    query = (
        f"SELECT body FROM actions WHERE tenant = ? AND {_PARTY} = ? AND {_COUNTED}"
        " AND capability IN (SELECT value FROM json_each(?))"
    )
    values: list[str | None] = [*scope, json.dumps(sorted(related))]
    if source:
        # Keep the report's own snapshot even if an open action just closed.
        yield source
        query += " AND action_id <> ?"
        values.append(source.intent.action_id)
    if check and check.limit.of:
        query += " AND json_extract(body, '$.fields.quantities') <> '{}'"
    elif check:
        query += " AND amount IS NOT NULL AND currency = ?"
        values.append(check.currency)
    for body, in db.execute(query, values):
        yield codec.loads(body, ActionRecord)


def _highest(rows: sqlite3.Cursor) -> DataClass:
    return max((DataClass(row[0]) for row in rows), key=lambda c: c.rank, default=DataClass.PUBLIC)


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

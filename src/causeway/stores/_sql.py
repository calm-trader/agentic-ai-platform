"""The store itself, written once against SQLite's SQL.

``MemoryStore`` and ``SqliteStore`` differ only in where the database lives. That
is deliberate: a hand-written in-memory twin would have its own idea of a
transaction, and tests that passed on it would prove nothing about the real one.

Every write takes the lock before its first read. A start reuses a limit check
only when SQLite still has the exact snapshot that answered it.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import secrets
import sqlite3
import threading
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext, suppress
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import TracebackType
from typing import Any, Final, Self

from .. import strict
from ..authority.signer import row_tag
from ..canonical import UtcClock, canonical_json, to_rfc3339, utc
from ..contracts.action import (
    ActionIntent,
    ExecutionReceipt,
    named_ids,
    resource_key,
)
from ..contracts.delegation import SignedDelegation
from ..contracts.evidence import EventDomain, EvidenceEvent
from ..contracts.human import ApprovalItem, DecisionOutcome, Vote
from ..contracts.identity import (
    DataClass,
    Identity,
    Principal,
    check_reader,
    person_key,
    same_subject,
    subject_key,
)
from ..contracts.limits import LimitCheck, LimitScope, limit_key
from ..contracts.operations import Premise, Quote
from ..contracts.store import (
    ONLY_WITH_ITS_CHANGE,
    ActionHistory,
    ActionRecord,
    ActionStatus,
    ActionSummary,
    AddressLinks,
    AddressUndos,
    Admission,
    ChainHead,
    EventDraft,
    ModelReservation,
    ReviewCheck,
    Snapshot,
    StartConditions,
    Store,
    Undo,
    UndoNames,
    address_restorations,
    asked_again,
    check_source,
    net_total,
    recorded_undo,
    statement_tag,
    undo_states,
)
from ..errors import (
    BudgetExhausted,
    ConfigurationError,
    ContractViolation,
    DelegationExpired,
    DigestMismatch,
    EarlierDelivery,
    EvidenceChainBroken,
    FactUnavailable,
    KeyConflict,
    LimitReached,
    PolicyDenied,
    ReplayDetected,
    StoreUnavailable,
)
from ..evidence import events as names
from ..evidence.chain import EMPTY, check_link, event_from_json, protected_digest
from ..ids import new_id
from ..life import action as life
from ..life import approval as questions
from ..life import custody as care
from ..life import model as billing
from ..life import release as releases
from ..life import run as runs
from ..life import signin as sessions
from . import _custody, _redact, _rules, codec


def store_failure(exc: sqlite3.Error | OSError, where: str = "store") -> StoreUnavailable:
    """Use the primary SQLite result even when it gives an extended code."""
    code = getattr(exc, "sqlite_errorcode", 0) & 0xff
    number = getattr(exc, "errno", None)
    if code == sqlite3.SQLITE_FULL or number == errno.ENOSPC:
        advice = "disk full: free space and start again"
    elif code == sqlite3.SQLITE_READONLY or number in (errno.EROFS, errno.EACCES, errno.EPERM):
        advice = "disk or store is read-only: fix permissions and start again"
    elif code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        advice = "store busy: wait for the other worker and try again"
    elif code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
        advice = ("unreadable store: keep the file and its log, check space and permissions "
                  "and start again. Restore a backup only if damage is confirmed")
    else:
        advice = f"store failed ({type(exc).__name__}): check space and permissions and start again"
    return StoreUnavailable(f"{where}: {advice}")


_warned: dict[tuple[int, tuple[str, str], str], object] = {}


def installed(store: Store, app: str) -> releases.Release | None:
    if isinstance(store, SqlStore):
        return store.installed(app)
    return releases.derive(releases.starts(store.events(run_id=names.PLATFORM))).get(app)


def require_release(active: releases.Release | None, worker: tuple[str, str]) -> None:
    """Both the platform and the store report a displaced worker once per process."""
    try:
        releases.require(active, worker[1])
    except PolicyDenied as exc:
        token = object()
        first = _warned.setdefault((os.getpid(), worker, exc.reason_code), token)
        if first is token:
            with suppress(Exception):  # A logging failure cannot change a refusal.
                logging.getLogger("causeway.store").warning(
                    "worker release replaced (stale_code): restart with the current release"
                )
        raise


SCHEMA_VERSION: Final = 11
STORED_FORMS: Final = {
    9: "d79b27cabe1c4c1f2a40c41630a293036cd0a3e1fc44e33604451dd525f06360",
    11: "a2e8e70ce72ba4ffad3c0462545a3ebbef2ee6bc1d6626fbe8e59d82a956e0ae",
    10: "5875d726d3c96120c40291f4dda3b229ac01f150dd7b5314c6e8c8ecb15dcc45",
}
APPLICATION_ID: Final = 0x43575331
BACKUP_ID: Final = 0x43575342
"""The mark of a backup, until a person turns the switch ``all`` on in it."""
"""Marks the file as a Causeway store, so another program's file is refused."""

DISPOSAL_BATCH: Final = names.MAX_OPEN_ITEMS
_ADDRESS_WINDOW: Final = timedelta(hours=72)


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


def _selection(labels: Collection[ActionStatus]) -> str:
    return "status IN (" + ", ".join(f"'{s}'" for s in life.filter_labels(labels)) + ")"


_KNOWN = _selection(set(ActionStatus))
_LIVE = _selection(life.HOLDS_KEY)
_COUNTED = _selection(life.COUNTS_TOWARD_LIMITS)
_OPEN = _selection(life.OPEN_OUTCOMES)
_VOTING = _selection(life.VOTABLE)
_UNFINISHED = _selection(life.VOTABLE | life.OPEN_OUTCOMES)
_CASE_WORK = ("run_id = ? OR idempotency_key IN (SELECT json_extract(payload, '$.case_part')"
             " FROM events WHERE run_id = ? AND event_type = 'tool.action_duplicate')")
_RAN = "NOT " + _selection(life.NEVER_RAN)
_SPEND = "UPDATE approvals SET spent = 1 WHERE approval_id = ?"
_WAITING = "status = 'waiting'"
_DENIED = "status = 'denied'"
_BLANK = "redacted = 1"
_INTACT = "redacted = 0"
_SAVE = ("UPDATE actions SET status = ?, settled_at = ?, retention_class = ?, body = ?,"
        " verification_pending = ? WHERE action_id = ?")
_ERASE = "redacted = 1, verification_pending = 0, body = ?"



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
# Earlier writers could leave the summary bit set when disposing of the action.
_PENDING = "CASE WHEN redacted THEN 0 ELSE verification_pending END"
# Direct store clients can have only the subject reference.
_PARTY = "coalesce(json_extract(body, '$.fields.party_tag'), subject_tag)"
PARTY_INDEXES = (
    f"CREATE INDEX IF NOT EXISTS actions_party_links ON actions (tenant, {_PARTY}, {_LINKS},"
    f" currency, amount) WHERE {_COUNTED}",
    f"CREATE INDEX IF NOT EXISTS actions_party_request ON actions (tenant, {_PARTY}, resource_tag)",
)
HISTORY_INDEXES = (
    "CREATE INDEX IF NOT EXISTS events_call"
    " ON events (run_id, json_extract(payload, '$.call_id'), sequence) WHERE domain = 'model'",
    "CREATE INDEX IF NOT EXISTS events_case"
    " ON events (json_extract(payload, '$.case_ref'))"
    f" WHERE event_type = '{runs.START}'",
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
    f" WHERE {_BLANK}",
    f"CREATE INDEX actions_erased ON actions (tenant, started_at) WHERE {_BLANK}",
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
        status TEXT NOT NULL CHECK ({_KNOWN}),
        binding INTEGER NOT NULL DEFAULT 1 CHECK (binding IN (0, 1)),
        started_at TEXT,
        verification_pending INTEGER NOT NULL DEFAULT 0,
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
    WHERE binding AND idempotency_key IS NOT NULL AND {_LIVE}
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
    f"CREATE INDEX action_age ON actions(settled_at) WHERE {_INTACT}",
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
    "CREATE INDEX approval_action ON approvals (action_id)",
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
        run_rows TEXT NOT NULL,
        action_rows TEXT NOT NULL,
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
        ref TEXT PRIMARY KEY REFERENCES events (protected_ref) DEFERRABLE INITIALLY DEFERRED,
        salt TEXT NOT NULL,
        payload TEXT NOT NULL,
        at TEXT NOT NULL,
        run_id TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE holds (
        kind TEXT NOT NULL CHECK (kind IN ('run', 'subject')),
        target TEXT NOT NULL,
        hold_id TEXT NOT NULL,
        since TEXT NOT NULL,
        PRIMARY KEY (kind, target, hold_id)
    )
    """,
    "CREATE TABLE run_owners (run_id TEXT PRIMARY KEY, owner_tag TEXT NOT NULL,"
    " audience TEXT NOT NULL, tenant TEXT NOT NULL, expires TEXT NOT NULL)",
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
    "action_id, subject_ref, retention_class, protected_ref, protected_digest, "
    "run_rows, action_rows"
)


_CASE: Final = "event_type = ? AND json_extract(payload, '$.case_ref') = ?"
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
        self._clocks: dict[str, tuple[Callable[[], datetime], ...]] = {}
        self._tag: Callable[[str, str], str] | None = None
        self._reviews: dict[str, ReviewCheck] = {}
        self._releases: tuple[int, dict[str, releases.Release]] = (0, {})
        """The release of each app that decides, as far as the starts were read."""
        self._pid = os.getpid()
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = self._connect()

    def _connect(self) -> sqlite3.Connection:
        self._timers: dict[str, set[str]] = {}
        db = self._open()
        db.text_factory = _text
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

    def _create_schema(self, db: sqlite3.Connection) -> None:
        for statement in SCHEMA:
            db.execute(statement)
        self._set(db, "action_row_key", secrets.token_hex(32))
        _custody.install(db)
        db.execute(f"PRAGMA application_id = {APPLICATION_ID}")
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def _begin(self, db: sqlite3.Connection, mode: str) -> None:
        self._expiry: tuple[str, datetime | None, datetime] | None = None
        self._timer_change: tuple[str, set[str]] | None = None
        self._dirty_runs: set[str] = set()
        self._dirty_settings: set[str] = set()
        self._saved_at: datetime | None = None
        db.execute(f"BEGIN {mode}")
        self._unsealed = mode == "IMMEDIATE" and _custody.pending(db)

    @contextmanager
    def _transaction(self, mode: str = "IMMEDIATE") -> Iterator[sqlite3.Connection]:
        """All or nothing. Any exception, of any kind, undoes everything."""
        if os.getpid() != self._pid:
            self._after_fork()
        with self._lock:
            db = self._db
            if db is None:
                raise StoreUnavailable("the store is closed")
            if bool(db.in_transaction):
                raise StoreUnavailable("store: nested transaction: finish the outer write first")
            try:
                self._begin(db, mode)
                yield db
                if self._dirty_runs or self._dirty_settings:
                    self._append(db, EventDraft(EventDomain.AGENT, names.CHECKPOINT,
                                                names.PLATFORM, names.PLATFORM, "store"),
                                 by_store=True, recorded_at=self._saved_at)
                db.execute("COMMIT")
                self._keep_timers()
            except BaseException as exc:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                if self._expiry:
                    # The refused start rolled back. Expiry must survive even a clock rewind.
                    from ..runtime.budgets import observe_session

                    observe_session(self, *self._expiry)
                if isinstance(exc, sqlite3.Error):
                    raise store_failure(exc) from exc
                raise

    def _keep_timers(self) -> None:
        if self._timer_change is None:
            return
        key, timers = self._timer_change
        if timers:
            self._timers[key] = timers
        else:
            self._timers.pop(key, None)

    def _reading(self) -> AbstractContextManager[sqlite3.Connection]:
        """One consistent snapshot, without taking the write lock."""
        return self._transaction("DEFERRED")

    # -- actions --------------------------------------------------------------

    def bind_clock(self, audience: str, clock: Callable[[], datetime]) -> None:
        with self._lock:
            known = self._clocks.get(audience, ())
            clock = UtcClock(clock)
            if clock not in known:
                self._clocks[audience] = (*known, clock)

    def _owner_tag(self, caller: SignedDelegation) -> str:
        if self._tag is None:
            raise ContractViolation("run: no signing key: start the platform first")
        return self._tag("idempotency", caller.body.owner)

    def owns_run(self, run_id: str, audience: str) -> bool:
        with self._reading() as db:
            return db.execute(
                "SELECT 1 FROM run_owners WHERE run_id = ? AND audience = ?", (run_id, audience)
            ).fetchone() is not None

    def begin_run(
        self, event: EventDraft, caller: SignedDelegation, *, release: tuple[str, str] | None,
    ) -> None:
        body = caller.body
        if (body.depth or event.event_type != names.DELEGATION_MINTED
                or (body.run_id, body.tenant, body.principal.id)
                != (event.run_id, event.tenant, event.actor)):
            raise ContractViolation("run: mismatched owner: supply the root delegation")
        owner_tag = self._owner_tag(caller)
        with self._transaction() as db:
            row = db.execute(
                "SELECT owner_tag FROM run_owners WHERE run_id = ?", (event.run_id,)
            ).fetchone()
            if row and row[0] != owner_tag:
                raise ContractViolation(
                    "run id: original details differ: reopen with the original app, tenant, "
                    "person, subject, purpose, tools and limits or start a new run for new work"
                )
            if release is not None:
                self._check_release(db, release)
                if not row and (plan := self._setting(db, "schedule:" + release[0])):
                    self._set(db, "plan:" + body.run_id, plan)
            if not row:
                db.execute("INSERT INTO run_owners VALUES (?, ?, ?, ?, ?)",
                           (body.run_id, owner_tag, body.audience, body.tenant,
                            to_rfc3339(body.expires_at)))
                self._dirty_runs.add(body.run_id)
            self._append(db, event)
        if row and self.durable:
            # A peer opening after alone() changes the snapshot and wins the swap.
            key = f"{body.run_id}/tools"
            with self._lock:
                account = self.load_run(key)
                if account and (timers := account.get("clocks")):
                    abandoned = timers.keys() - self._timers.get(key, set())
                    if abandoned and self.alone():
                        live = {k: v for k, v in timers.items() if k not in abandoned}
                        self.swap_run(key, {**account, "clocks": live}, was=account)

    def _check_owner(self, db: sqlite3.Connection, run_id: str, caller: SignedDelegation) -> None:
        row = db.execute("SELECT owner_tag FROM run_owners WHERE run_id = ?", (run_id,)).fetchone()
        if caller.body.run_id != run_id or not row or row[0] != self._owner_tag(caller):
            raise ContractViolation("run: wrong owner: use the original delegation")

    def _check_action_owner(self, db: sqlite3.Connection, record: ActionRecord) -> None:
        if self._clocks or db.execute(
            "SELECT 1 FROM run_owners WHERE run_id = ?", (record.intent.run_id,)
        ).fetchone():
            self._check_owner(db, record.intent.run_id, record.delegation)
            self._clock_for(record.delegation.body.audience)

    def _clock_for(self, audience: str) -> Callable[[], datetime]:
        if audience not in self._clocks:
            raise ContractViolation("run: no clock for this app: start its platform")
        clocks = self._clocks[audience]
        # A second worker with a slow clock must not reopen what has expired.
        return lambda: max(utc(clock()) for clock in clocks)

    @staticmethod
    def _case_subject(db: sqlite3.Connection, case: str, subject: str | None) -> None:
        """Only an effect that may have landed binds its run's subject."""
        known = db.execute(
            f"SELECT subject_ref FROM events WHERE {_CASE} AND EXISTS ("
            "SELECT 1 FROM actions a WHERE a.run_id = events.run_id"
            f" AND a.idempotency_key IS NOT NULL AND a.{_LIVE}) LIMIT 1",
            (runs.START, case),
        ).fetchone()
        if known and not same_subject(known[0], subject):
            raise ContractViolation(
                "workflow.case: subject differs: use the original subject or check the case number"
            )

    def create_action(self, record: ActionRecord, events: Sequence[EventDraft]) -> None:
        """Store a new action and spend its nonce. See ``Store.create_action``."""
        events = tuple(events)
        life.propose(record, events)
        intent = record.intent
        body = codec.dumps(record)
        index = _index(record)
        if self._clocks and record.touches is None:
            raise ContractViolation("action: missing touches: declare what it can change")
        with self._transaction() as db:
            state = self._check_run(db, intent.run_id)
            self._check_action_owner(db, record)
            if (case := state.get("case")) and intent.idempotency_key:
                subject, = db.execute(
                    "SELECT subject_ref FROM events WHERE run_id = ? AND event_type = ?",
                    (intent.run_id, runs.START),
                ).fetchone()
                self._case_subject(db, case, subject)
                if _rules.refused_request(intent, record.case_content, self._case_noes(db, intent)):
                    raise KeyConflict("case: request refused: ask the case owner")
            self._check_release(db, record.release)
            nonce = record.delegation.body.nonce
            if db.execute("SELECT 1 FROM nonces WHERE nonce = ?", (nonce,)).fetchone():
                raise ReplayDetected("this delegation was already used for an action")
            if db.execute(
                "SELECT 1 FROM actions WHERE action_id = ?", (intent.action_id,)
            ).fetchone():
                raise ContractViolation(f"action {intent.action_id} already exists")
            for name, (key, tag) in _request_keys(record).items():
                if key is None:
                    continue
                held = self._holder(db, intent.tenant, name, intent.principal_id, key, True)
                if held:
                    prior = codec.loads(held, ActionRecord)
                    if not _rules.can_retry(prior, (name, tag)):
                        raise KeyConflict("another request holds this idempotency key")
                    db.execute("UPDATE actions SET binding = 0 WHERE action_id = ?",
                               (prior.intent.action_id,))
                    self._index_change(db, prior)
            if self._tag:
                for form in names.party_forms(self._tag, intent):
                    self._person(db, intent.run_id, form)
            self._minimum(db, "action", intent.action_id, intent.run_id, record.retention_class)
            index.update(
                action_id=intent.action_id, run_id=intent.run_id, tenant=intent.tenant,
                retention_class=record.retention_class,
                review_scope=_rules.review_scope(record, self._tag), status=record.status.value,
                body=body, principal_tag=self._principal_tag(intent.tenant, index["principal_key"]),
            )
            db.execute(
                f"INSERT INTO actions ({', '.join(index)}) VALUES ({', '.join('?' * len(index))})",
                tuple(index.values()),
            )
            # A worker still using an old name must find this action too.
            db.executemany("INSERT INTO former_keys VALUES (?, ?, ?)", _former_keys(record))
            db.execute("INSERT INTO nonces VALUES (?, ?)", (nonce, intent.action_id))
            for event in events:
                self._append(db, event, with_change=True)

    def action(self, action_id: str) -> ActionRecord:
        """Fetch one action, raising ``ContractViolation`` if it does not exist."""
        with self._reading() as db:
            return self._load_action(db, action_id)

    def action_by_key(
        self, *, tenant: str, capability: str, principal_id: str, key: str, history: bool = False,
    ) -> ActionRecord | None:
        with self._reading() as db:
            body = self._holder(db, tenant, capability, principal_id, key, history)
            return None if body is None else codec.loads(body, ActionRecord)

    def actions(
        self,
        *,
        status: ActionStatus | None = None,
        tenant: str | None = None,
        resource: str | None = None,
        run_id: str | None = None,
        subject: str | None = None,
        case: str | None = None,
    ) -> tuple[ActionRecord, ...]:
        """Actions, oldest first. Used for recovery and separation of duties."""
        where, values = _where(
            status=life.filter_value(status), tenant=tenant,
            run_id=run_id,
            redacted=0 if resource is not None or subject is not None else None,
            resource=resource_key(resource) if resource is not None else None,
            subject_key=subject_key(subject),
        )
        if case is not None:
            where += (" AND " if where else " WHERE ") + (
                f"run_id IN (SELECT run_id FROM events WHERE {_CASE})"
            )
            values.extend((runs.START, case))
        with self._reading() as db:
            rows = db.execute(
                f"SELECT body, status, redacted, {_PENDING} FROM actions{where} ORDER BY n", values,
            ).fetchall()
        return tuple(map(_decode_action, rows))

    def overview(self, statuses: Collection[ActionStatus]) -> tuple[ActionSummary, ...]:
        """Actions in these states, without their content. See ``Store.overview``."""
        with self._reading() as db:
            rows = db.execute(
                "SELECT action_id, run_id, tenant, capability,"
                " json_extract(body, '$.fields.intent.fields.capability_version'), status,"
                " json_extract(body, '$.fields.updated_at.\"$datetime\"') AS since,"
                f" {_PENDING}"
                f" FROM actions WHERE {_selection(statuses)}"
                " ORDER BY since, n"
            ).fetchall()
        return tuple(life.summary(row) for row in rows)

    @contextmanager
    def _lookup_write(
        self, record: ActionRecord, take: bool, person: str | None = None,
    ) -> Iterator[tuple[sqlite3.Connection, ActionRecord, datetime, list[EventDraft]]]:
        # SQLite can test for peers only outside a transaction. A peer that joins
        # afterwards still has to win the same revision under the write lock.
        if os.getpid() != self._pid:
            self._after_fork()
        with self._lock:
            claimed = take and life.interruption(record)[0] == "abandon"
            alone = claimed and self.alone()
            with self._transaction() as db:
                current = self._load_action(db, record.intent.action_id)
                now = self._clock()
                takeover = claimed and current == record
                drafts: list[EventDraft] = []
                if takeover:
                    from ..gateway.transaction_guard import _runs_here
                    alone = alone and not _runs_here(record.intent.action_id, int(person is None))
                    current, drafts = life.takeover(current, now, alone, person)
                yield db, current, now, drafts

    def observe(
        self, record: ActionRecord, *, checking: datetime | None, event: EventDraft | None = None,
        **reply: Any,
    ) -> ActionRecord:
        """Keep a late observation even if the action moved while the caller waited."""
        take = reply.pop("take", False)
        with self._lookup_write(record, take) as (db, current, now, prior):
            updated, drafts, fresh = life.observe(
                current, current if prior else record, now if take else checking, event, reply, now,
            )
            changed = updated != current or fresh
            if changed:
                updated = self._save_action(db, updated)
            for draft in prior + drafts:
                self._append(db, draft, with_change=changed)
            if fresh:
                return updated
        raise ContractViolation("action: check changed during lookup: read the record again")

    def move_action(
        self,
        action_id: str,
        *,
        revision: int,
        events: Sequence[EventDraft],
        approval: ApprovalItem | None = None,
        **changes: Any,
    ) -> ActionRecord:
        """Compare-and-set one legal transition, with the event that tells it and, when it
        starts to wait, the question it waits for. See ``Store.move_action``.

        ``STARTED`` is refused here. Only ``begin_action`` reaches it, because only
        ``begin_action`` checks the limits and spends the approval.
        """
        with self._transaction() as db:
            before = self._load_action(db, action_id)
            record, events = life.move(before, revision=revision, at=self._clock(),
                                       changes=changes, events=events, approval=approval)
            if approval is not None:
                if questions.review(approval):
                    raise ContractViolation("nobody waits for a review after the fact")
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
        revision: int,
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
        # Compute limits on a read snapshot. A later clock can only shorten a
        # window. Repeat under the write lock if the snapshot or clock moved back.
        stamp = None
        if self.durable and conditions.limits:
            with self._reading() as db:
                record = self._load_action(db, action_id)
                if record.revision == revision:
                    stamp = _version_of_data(db)
                    observed, _ = self._still_holds(db, record, approval_id, conditions)
        with self._transaction() as db:
            record = self._load_action(db, action_id)
            life.check_start(record, revision, approval_id)
            (proposed,) = db.execute(
                "SELECT action_digest FROM actions WHERE action_id = ?", (action_id,)
            ).fetchone()
            if record.intent.digest != proposed:
                raise DigestMismatch("the stored action is not the one that was proposed")
            pending = conditions
            if stamp is not None and stamp == _version_of_data(db):
                pending = replace(conditions, limits=())
            now, approvers = self._still_holds(db, record, approval_id, pending)
            if pending is not conditions and now < observed:
                now, approvers = self._still_holds(db, record, approval_id, conditions)
            if record.tier and record.tier.has_side_effect:
                undos = self._restorations(db, record.intent.tenant, conditions.address_undos)
                if record.intent.capability in undos:
                    record = replace(record, can_restore_address=True)
            self._note_windows(db, conditions.limits)
            if approval_id is not None:
                db.execute(_SPEND, (approval_id,))
            outbound = changes.pop("outbound", None)
            record, _ = life.move(record, revision=revision, at=now, changes=changes,
                                  events=[event], starting=True)
            record = replace(
                record, approvers=approvers, approval_id=approval_id,
                quantities={
                    c.limit.of: record.intent.arguments[c.limit.of]
                    for c in conditions.limits if c.limit.of
                },
                start_sequence=self._head(db).sequence + 1,
                started_at=now, permitted=record.released, outbound=outbound,
                released=None, rendering=conditions.rendering,
            )
            record = self._save_action(db, record)
            db.execute(
                "UPDATE actions SET started_at = ? WHERE action_id = ?",
                (to_rfc3339(now), action_id),
            )
            db.executemany(
                "INSERT INTO action_parties VALUES (?, ?, ?, ?)",
                ((action_id, tenant, key, names.party_tag(self._tag, tenant, key)
                  if self._tag else None) for action_id, tenant, key in _party_keys(record)),
            )
            self._append(db, event, by_store=True, with_change=True)
        return record

    def _still_holds(
        self,
        db: sqlite3.Connection,
        record: ActionRecord,
        approval_id: str | None,
        conditions: StartConditions,
    ) -> tuple[datetime, tuple[str, ...]]:
        """Everything that can change after the decision is read again inside
        ``begin_action``'s transaction.

        Add to this function, not beside it. Between the guard's last look and this
        transaction lies a call to a credential broker, which can take seconds. A denial, a
        switch or a cancellation that is on file by now must win. Returns the time it all
        held.
        """
        self._check_disputes(db, record)
        intent = record.intent
        item, spent = None, False
        votes: list[Vote] = []
        if approval_id is not None:
            item, spent = self._load_approval(db, approval_id)
            votes = self._votes(db, approval_id)
        questions.check_approval(record, item, spent, life.repeat(record) == "resume")
        self._check_action_owner(db, record)
        scopes = (*record.switches, *conditions.switches)
        stopped = self._switched_off(db, (*scopes, f"capability:{intent.capability}"))
        signed = conditions.caller or record.delegation
        caller = signed.body.run_id
        state = self._check_run(db, intent.run_id, stopped)
        if caller != intent.run_id:
            state = self._check_run(db, caller)
        from ..runtime.workflow import check_step

        check_step(signed.body.run_id, intent.capability, state=state)
        if record.release is not None and record.release != conditions.release:
            raise PolicyDenied(
                "release: worker changed: ask under the current release", reason_code="stale_code",
            )
        if self._clocks and conditions.grant_expires_at is None:
            raise ContractViolation("start: missing grant: supply its expiry")
        clock = (self._clock_for(record.delegation.body.audience)
                 if self._clocks else UtcClock(conditions.clock))
        observed = clock()
        self._check_release(db, conditions.release)
        if state.get("case") and intent.idempotency_key and intent.resource is not None:
            self._check_finished(db,
                f"run_id IN (SELECT run_id FROM events WHERE {_CASE}) AND action_id <> ?"
                " AND idempotency_key IS NOT NULL AND resource = ? COLLATE NOCASE",
                runs.START, state["case"], intent.action_id, resource_key(intent.resource))
        behind = self._people_behind(db, record, conditions.conflicts_with)
        warnings = self._address_warnings(db, record, observed, conditions.address_undos)
        for check in conditions.limits:
            _rules.check_limit_matches(check, intent)
            check = replace(check, action_id=intent.action_id)
            usage = self._spent(db, check, observed, conditions.undo_names)
            _rules.check_headroom(check, *usage)
        if record.payment:
            self._check_payment(db, intent)
        if intent.capability.startswith("say.") and "action" in intent.arguments:
            source = self._load_action(db, intent.arguments["action"])
            self._action_history(db, source, conditions.undo_names).check_statement()
        now = clock()  # History may have taken the rest of the grant.
        if conditions.limits and now < observed:
            raise StoreUnavailable("clock: moved back during the limit check: retry the start")
        approvers = questions.check_people(record, item, votes, behind=behind, now=now)

        if self._session(db, caller, signed, now) != "admit":
            raise DelegationExpired("session: no longer current: sign in again")
        if conditions.caller_until is not None and now >= conditions.caller_until:
            raise DelegationExpired("caller: expired before start: renew the delegation")
        _rules.check_fresh(
            record,
            envelope=item is None,
            build=conditions.build,
            waiver=conditions.waiver_ends_at,
            grant=conditions.grant_expires_at,
            facts=conditions.facts_expire_at,
            now=now,
        )
        if conditions.check_time is not None:
            conditions.check_time(save=False)
        if conditions.facts_through is not None and now > conditions.facts_through:
            raise FactUnavailable("fact: too old to start: check the record again")
        listed = set(item.address_changes) if item else set()
        voters = set(map(person_key, approvers))
        for change, _ in warnings:
            from ..human.decisions import address_reference

            action = address_reference(change, record.delegation.body.audience, intent.action_id)
            if item is None or action not in listed:
                raise PolicyDenied(
                    "address: changed since the decision: close the old request before a new vote",
                    reason_code="stale_decision",
                )
            if voters.intersection(map(person_key, change.behind_address)):
                raise PolicyDenied(
                    "address: a person behind the change approved: ask another reviewer",
                    reason_code="separation_of_duties",
                )
        self._check_statement(db, intent, conditions, now)
        return now, approvers

    def _check_statement(
        self, db: sqlite3.Connection, intent: ActionIntent,
        conditions: StartConditions, now: datetime,
    ) -> None:
        premise = conditions.premise
        if conditions.rendering_tag is not None and (
            not self._tag or conditions.rendering is None
            or statement_tag(self._tag, conditions.rendering) != conditions.rendering_tag
        ):
            raise ContractViolation("statement: rendering changed: supply the approved words")
        if intent.capability == "say.quote":
            if (not self._tag or not isinstance(premise, Quote) or now >= premise.before
                    or premise.text_tag != conditions.rendering_tag
                    or premise.page_tag != names.page_tag(
                        self._tag, intent.tenant, intent.arguments["citation"]
                    )):
                raise PolicyDenied(
                    "quotation: no current review: cite a reviewed page",
                    reason_code="source_not_reviewed",
                )
            self._check_pages(db, [premise.page_tag], quote=True)
        elif intent.capability.startswith("say.") and "action" in intent.arguments:
            source = self._load_action(db, intent.arguments["action"])
            if (life.erased(source) or not isinstance(premise, Premise)
                    or premise.source_id != source.intent.action_id
                    or premise.rendering_tag != conditions.rendering_tag):
                raise PolicyDenied(
                    "statement: missing source: render the words again", reason_code="stale_source",
                )
            check_source(source, premise.required, now)
            if source.revision != premise.revision:
                raise PolicyDenied(
                    "statement: source changed: render the words again", reason_code="stale_source",
                )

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
        if life.account(source) == "release":
            later = _retries(db, source)
            return ActionHistory(retried=asked_again(source, later))
        if not source.start_sequence:
            return ActionHistory()
        if life.erased(source) and source.subject_tag and not source.party_tag:
            return ActionHistory(Undo.UNCLEAR)
        scope = (source.intent.tenant, _party_of(source))
        related = _related(db, scope, {source.intent.capability}, undo_names, source)
        records = _history(db, scope, related, source=source) if related else (source,)
        states = undo_states(records, undo_names)
        return ActionHistory(states[intent.action_id])

    def check_payment(self, intent: ActionIntent) -> None:
        with self._reading() as db:
            self._check_payment(db, intent)

    def _check_payment(self, db: sqlite3.Connection, intent: ActionIntent) -> None:
        # A shared resource can belong to another subject. With either resource
        # missing only payments of this subject can match.
        resource = resource_key(intent.resource) if intent.resource is not None else None
        rows = db.execute(
            "SELECT body FROM actions WHERE currency IS ? AND amount IS NOT NULL"
            f" AND {_OPEN} AND n IN ("
            " SELECT n FROM actions WHERE tenant = ? AND resource = ? COLLATE NOCASE"
            " UNION ALL SELECT n FROM actions WHERE tenant = ?"
            " AND subject_key = ?"
            " AND (resource IS NULL OR ? IS NULL))",
            (intent.currency, intent.tenant, resource, intent.tenant, intent.party or "", resource),
        )
        _rules.check_payment(intent, (codec.loads(row[0], ActionRecord) for row in rows))

    def _check_release(
        self, db: sqlite3.Connection, worker: tuple[str, str] | None,
    ) -> None:
        if worker is None:
            return  # Standalone store.
        require_release(self._current(db).get(worker[0]), worker)

    def installed(self, app: str) -> releases.Release | None:
        """Use the same start history for operations without a store write."""
        with self._reading() as db:
            return self._current(db).get(app)

    def _current(self, db: sqlite3.Connection) -> dict[str, releases.Release]:
        seen, prefix = self._releases
        rows = db.execute(
            "SELECT sequence, payload FROM events"
            " WHERE run_id = ? AND event_type = ? AND sequence > ? ORDER BY sequence",
            (names.PLATFORM, names.PLATFORM_STARTED, seen),
        ).fetchall()
        if rows:
            prefix = releases.derive((codec.loads(payload, dict) for _, payload in rows), prefix)
            self._releases = rows[-1][0], prefix
        return prefix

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
            record = self._load_action(db, action_id)
            return self._address_warnings(db, record, utc(now), address_undos)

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
        where = (
            f"tenant = ? AND {_COUNTED} AND started_at > ?"
            f" AND ({_ADDRESS} OR capability IN (SELECT value FROM json_each(?)))"
        )
        values = (intent.tenant, to_rfc3339(now - _ADDRESS_WINDOW), json.dumps(sorted(undos)))
        if self._tag is None and db.execute(
            f"SELECT 1 FROM actions WHERE {_BLANK} AND {where}", values,
        ).fetchone():
            raise ContractViolation(
                "address: missing tag key: open the store through Platform.build"
            )
        rows = db.execute(
            f"SELECT body, started_at FROM actions NOT INDEXED WHERE {where}"
            f" AND n IN ({subject} UNION ALL {resource} UNION ALL {extra})"
            " ORDER BY started_at DESC, json_extract(body, '$.fields.start_sequence') DESC",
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
            f" AND {_INTACT} AND resource = ? COLLATE NOCASE"
            " UNION ALL SELECT n FROM actions WHERE resource_tag = ?)"
            f" AND capability IN ({marks})"
            f" AND {_LIVE}"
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
            " JOIN votes v ON v.approval_id = p.approval_id"
            " WHERE json_extract(v.body, '$.fields.outcome.$enum[1]') = ?",
            (*values, DecisionOutcome.APPROVED.name),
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
        now = utc(now)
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
            f"SELECT n FROM actions WHERE tenant = ?{window} AND {_INTACT}"
            f" AND {live} IN (SELECT value FROM json_each(?))"
            f" UNION ALL SELECT n FROM actions WHERE tenant = ?{window} AND {_BLANK}"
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
        if check.currency is not None:
            check = replace(check, currency=Identity.currency(check.currency))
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
                    f" AND {_BLANK}"
                    " AND principal_tag IS NULL AND principal_limit(principal_id) = ?"
                )
                parties.extend([*values, check.comparison_key])
            match = f"n IN ({match})"
            values.extend(parties)
            if self._tag is None and db.execute(
                f"SELECT 1 FROM actions WHERE tenant = ? AND started_at > ?"
                f" AND {_BLANK} AND {retained} IS NOT NULL", values[:2],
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
            if not unit and (raw is None or currency != check.currency):
                continue
            amount = codec.loads(raw, dict).get(unit) if unit and raw else None
            if not unit:
                amount = Decimal(raw)
            elif amount is None:
                # A worker on the previous release may still have started another call.
                saved = _measured(self._load_action(db, action_id), unit)
                amount = saved.quantities[unit]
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
                records.extend(_history(db, scope, related, check, since=now - check.limit.window))
        total = net_total(records, counted, proposal, check, undo_names, plain=plain)
        return total, len(counted)

    @staticmethod
    def _check_disputes(db: sqlite3.Connection, record: ActionRecord) -> None:
        intent = record.intent
        for name, (key, _) in _request_keys(record).items():
            if key and SqlStore._holder(db, intent.tenant, name, intent.principal_id, key,
                                        exclude=intent.action_id):
                raise EarlierDelivery(life.EARLIER)

    @staticmethod
    def _holder(
        db: sqlite3.Connection, tenant: str, capability: str, principal_id: str, key: str,
        history: bool = False, *, exclude: str = "",
    ) -> str | None:
        # Prefer the newest live attempt. Excluding a proposed retry exposes any older
        # obligation that reopened between proposal and admission, also under former names.
        if _rules.case_key(key):
            params: tuple[str, ...]
            query = "SELECT * FROM actions WHERE tenant = ? AND idempotency_key = ?"
            params = (tenant, key)
        else:
            query = (
                "SELECT * FROM actions WHERE tenant = ? AND capability = ?"
                " AND principal_id = ? AND idempotency_key = ?"
                " UNION ALL SELECT a.* FROM former_keys f JOIN actions a USING (action_id)"
                " WHERE f.tag = ? AND f.capability = ? AND a.tenant = ? AND a.principal_id = ?"
            )
            params = (tenant, capability, principal_id, key, key, capability, tenant, principal_id)
        row = db.execute(
            f"SELECT body, status, redacted, {_PENDING}, {_LIVE} AS held FROM ({query})"
            " WHERE action_id <> ? ORDER BY held DESC, n DESC LIMIT 1", (*params, exclude),
        ).fetchone()
        if not row:
            return None
        _decode_action(row[:4])
        return str(row[0]) if history or row[4] else None

    @staticmethod
    def _load_action(db: sqlite3.Connection, action_id: str) -> ActionRecord:
        row = db.execute(
            f"SELECT body, status, redacted, {_PENDING} FROM actions WHERE action_id = ?",
            (action_id,),
        ).fetchone()
        if row is None:
            raise ContractViolation(f"there is no action {action_id!r}")
        return _decode_action(row)

    def _save_action(self, db: sqlite3.Connection, record: ActionRecord) -> ActionRecord:
        """Write the record. One that settles gets its retention class fixed here."""
        life.validate(record)
        record = replace(record, revision=record.revision + 1)
        settled_at = to_rfc3339(record.updated_at) if life.finished(record) else None
        if settled_at and record.retention_class is None:
            record = replace(record, retention_class=self._default(db, record.intent.run_id))
        if record.retention_class is not None:
            names.check_identifier("retention_class", record.retention_class)
            self._minimum(
                db, "action", record.intent.action_id, record.intent.run_id, record.retention_class
            )
        db.execute(
            _SAVE,
            (
                record.status.value,
                settled_at,
                record.retention_class,
                codec.dumps(record),
                record.verification_pending,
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
        changed = db.execute(
            "INSERT INTO settings VALUES (?, ?) ON CONFLICT(name) DO UPDATE"
            " SET value=excluded.value WHERE value != excluded.value", (name, value)
        ).rowcount
        if changed and _run_setting(name):
            self._dirty_settings.add(name)

    @staticmethod
    def _terms(
        db: sqlite3.Connection, run_id: str, key: str | None = None,
    ) -> tuple[dict[str, str], dict[str, Any], str | None]:
        """Read the opening plan and the current terms in one indexed lookup."""
        plan = "plan:" + run_id
        settings = dict(db.execute(
            "SELECT name, value FROM settings WHERE name IN (?, ?, ?, ?)",
            (plan, _DEFAULT_RETENTION, key, _RETENTION_DAYS if key else None),
        ))
        opening = _plain(settings[plan]) if settings.get(plan) else {}
        default = str(opening["default"]) if plan in settings else settings.get(_DEFAULT_RETENTION)
        return settings, opening, default

    def _default(self, db: sqlite3.Connection, run_id: str) -> str | None:
        return self._terms(db, run_id)[2]

    def _minimum(
        self, db: sqlite3.Connection, kind: str, identifier: str, run_id: str,
        rule: str | None = None,
    ) -> None:
        """Keep the longer promise made to this run or in force at this write."""
        key = f"minimum:{kind}:{identifier}"
        settings, opening, default = self._terms(db, run_id, key)
        prior = settings.get(key)
        current = _plain(settings.get(_RETENTION_DAYS) or "{}")
        value = care.minimum(prior, rule or default, opening.get("days", {}), current)
        if value != prior:
            self._set(db, key, value)

    # -- approvals ------------------------------------------------------------

    def save_review(self, item: ApprovalItem, event: EventDraft) -> None:
        """Open one review after the fact, with its event. See ``Store.save_review``."""
        if not questions.review(item):
            raise ContractViolation("an approval is opened by the move of its action to waiting")
        life.check_item_event(item, event, names.EMERGENCY_REVIEW_OPENED)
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
        args = (action.intent.action_id, *family)
        key = action.intent.idempotency_key
        if key and _rules.case_key(key):
            return f"(({terms}) OR a.idempotency_key = ?)", (*args, key)
        return terms, args

    def denials(self, intent: ActionIntent) -> tuple[tuple[ActionRecord, Vote], ...]:
        with self._reading() as db:
            if _rules.case_key(intent.idempotency_key) and not db.execute(
                "SELECT 1 FROM actions WHERE action_id = ?", (intent.action_id,)
            ).fetchone():
                return self._case_noes(db, intent)
            action = self._load_action(db, intent.action_id)
            return self._denials(db, *self._review_scope(action))

    def _case_noes(
        self, db: sqlite3.Connection, intent: ActionIntent,
    ) -> tuple[tuple[ActionRecord, Vote], ...]:
        return self._denials(db, "a.idempotency_key = ?", (intent.idempotency_key,))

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
            f" AND a.{_DENIED} AND p.after_the_fact = 0 ORDER BY v.n",
            values,
        )
        return tuple(
            (codec.loads(body, ActionRecord), vote) for body, cast in rows
            if questions.denied(vote := codec.loads(cast, Vote))
        )

    def _check_requests(
        self, db: sqlite3.Connection, item: ApprovalItem, action: ActionRecord,
    ) -> None:
        """Check the packet and competing requests while holding the write lock."""
        intent, now = action.intent, item.requested_at
        denials = self._denials(db, *self._review_scope(action))
        tag = action.case_content or action.request_tag
        if other := _rules.refused_request(intent, tag, denials, action.former_tags):
            raise _rules.denied_by_person(other.intent.action_id)
        recent = sum(questions.cast_at(v) > now - timedelta(days=1) for _, v in denials)
        if recent >= 3 and action.delegation.body.break_glass is None:
            raise LimitReached(
                "approval: three refusals in a day: wait until the first is a day old"
            )
        if recent and self._unanswered(db, action, now):
            raise LimitReached(
                "approval: a request is still open: wait for its answer or expiry"
            )
        from ..human.decisions import packet_noes

        history = packet_noes(intent, now, denials, action.delegation.body.audience)
        offset = len(item.address_changes)
        if history != item.packet.facts[offset:offset + len(history)]:
            raise PolicyDenied(
                "approval: another person just said no: check the refusal before proceeding"
            )

    def _unanswered(
        self, db: sqlite3.Connection, action: ActionRecord, now: datetime,
    ) -> bool:
        terms, values = self._review_scope(action)
        waiting = db.execute(
            "SELECT p.body, p.spent FROM actions a INDEXED BY actions_review"
            " JOIN approvals p ON p.action_id = a.action_id"
            f" WHERE {terms} AND (a.run_id = ? OR person_key(a.principal_id) = ?)"
            f" AND a.{_WAITING} AND p.after_the_fact = 0",
            (*values, action.intent.run_id, person_key(action.intent.principal_id)),
        )
        for body, spent in waiting:
            item = codec.loads(body, ApprovalItem)
            if questions.pending(item, self._votes(db, item.approval_id), spent, now):
                return True
        return False

    @staticmethod
    def _check_open(item: ApprovalItem, action: ActionRecord) -> None:
        questions.check_open(item, life.review(action), life.erased(action))

    def _open_item(self, db: sqlite3.Connection, item: ApprovalItem, action: ActionRecord) -> None:
        if db.execute(
            "SELECT 1 FROM approvals WHERE approval_id = ?", (item.approval_id,)
        ).fetchone():
            raise ContractViolation(f"approval {item.approval_id} already exists")
        self._check_open(item, action)
        _check_item(action, item)
        review = questions.review(item)
        if not review:
            self._check_release(db, action.release)
            self._check_requests(db, item, action)
        db.execute(
            "INSERT INTO approvals (approval_id, action_id, queue, after_the_fact, body)"
            " VALUES (?, ?, ?, ?, ?)",
            (
                item.approval_id,
                item.action_id,
                item.requirement.queue,
                review,
                codec.dumps(item),
            ),
        )

    def approval(self, approval_id: str) -> tuple[ApprovalItem, tuple[Vote, ...], bool]:
        """An item, every vote cast on it, and whether it has been spent."""
        with self._reading() as db:
            item, spent = self._load_approval(db, approval_id)
            votes = self._votes(db, approval_id)
        return item, tuple(votes), spent

    def approval_snapshot(
        self, approval_id: str,
    ) -> tuple[tuple[ApprovalItem, tuple[Vote, ...], bool], ActionRecord]:
        """Read votes, consumption and the action under the same lock."""
        with self._reading() as db:
            item, spent = self._load_approval(db, approval_id)
            votes = tuple(self._votes(db, approval_id))
            return (item, votes, spent), self._load_action(db, item.action_id)

    def settle_action(
        self, record: ActionRecord, event: EventDraft, receipt: ExecutionReceipt, quorum: int
    ) -> None:
        """A first vote cannot release the key, even if another process is voting."""
        with self._lookup_write(record, True, event.actor) as (db, current, now, prior):
            updated, drafts = life.settle(current, current if prior else record, event,
                                         receipt, quorum, now)
            self._save_action(db, updated)
            for draft in prior + drafts:
                self._append(db, draft, with_change=True)

    def add_vote(
        self, vote: Vote, event: EventDraft, *, cast_before: int | None = None
    ) -> None:
        """Record one vote and its event. See ``Store.add_vote``."""
        with self._transaction() as db:
            item, spent = self._load_approval(db, vote.approval_id)
            questions.check_unspent(item, spent)
            action = self._load_action(db, item.action_id)
            self._check_open(item, action)
            if not questions.review(item):
                self._check_release(db, action.release)
            _check_vote(item, vote, event)
            if questions.late(item, questions.cast_at(vote)):
                event = replace(event, payload={**event.payload, "late": True})
            work = questions.check_vote_again(
                item, self._votes(db, vote.approval_id), vote, cast_before=cast_before
            )
            if work == "limit":
                (said,) = db.execute(
                    "SELECT count(*) FROM votes v WHERE person_key(approver_id) = ?"
                    f" AND {_DECIDED_AT} > ?"
                    " AND json_extract(body, '$.fields.outcome.$enum[1]') = ?"
                    " AND ? = (SELECT json_extract(p.body, '$.fields.tenant') FROM approvals p"
                    " WHERE p.approval_id = v.approval_id)",
                    (person_key(vote.approver_id),
                     to_rfc3339(questions.cast_at(vote) - timedelta(hours=1)),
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
            if work == "close":
                denied, drafts = life.close(action, replace(
                    event, domain=EventDomain.POLICY,
                    payload={"public_code": "denied", "retryable": False},
                    protected={"reason_code": "approval_denied"},
                ), self._clock(), "approval_denied")
                self._save_action(db, denied)
                self._append(db, drafts[0], with_change=True)

    def approvals(
        self, *, queue: str | None = None, include_answered: bool = False,
    ) -> tuple[ApprovalItem, ...]:
        """Items somebody can still decide, oldest first. See ``Store.approvals``."""
        where, values = _where(spent=0, queue=queue)
        with self._reading() as db:
            rows = db.execute(
                f"SELECT body FROM approvals{where} AND action_id NOT IN"
                f" (SELECT action_id FROM actions WHERE {_BLANK})"
                " AND action_id IN (SELECT action_id FROM actions WHERE CASE after_the_fact"
                f" WHEN 1 THEN {_RAN}"
                f" ELSE {_VOTING} END) ORDER BY n",
                values,
            ).fetchall()
            items = (codec.loads(row[0], ApprovalItem) for row in rows)
            return tuple(
                item for item in items if include_answered or not questions.review(item)
                or questions.pending(item, self._votes(db, item.approval_id),
                                     False, item.requested_at)
            )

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
            if self._check_start(db, event)[0] == "install":
                raise ContractViolation("release: missing schedule: use use_default_retention")
            account = billing.account_key(event)
            if account and db.execute("SELECT 1 FROM runs WHERE run_id = ?", (account,)).fetchone():
                raise ContractViolation("model: missing charge: submit the call through swap_run")
            policy = runs.append_policy(event.event_type)
            if policy != "free" and db.execute(
                "SELECT 1 FROM runs WHERE run_id = ?1"
                " UNION ALL SELECT 1 FROM run_owners WHERE run_id = ?1 AND ?2",
                (event.run_id, policy == "paired"),
            ).fetchone():
                raise ContractViolation(f"{event.event_type}: missing checkpoint: use swap_run")
            if (event.event_type.startswith("app.")
                    or event.event_type == names.DELEGATION_ATTENUATED
                    or (event.event_type == names.MEMORY_WRITTEN and event.protected
                        and "key" in event.protected)):
                self._check_run(db, event.run_id)
            return self._append(db, event)

    def _check_start(
        self, db: sqlite3.Connection, event: EventDraft, shares_with: frozenset[str] = frozenset()
    ) -> tuple[str, str]:
        plan = releases.activation(event)
        if plan[0] != "record":
            if "app" in event.payload and "environment" in event.payload:
                self._stamp(
                    db, event.payload["app"], event.payload["environment"], shares_with
                )
            _rules.check_start(event, _starts(db), lambda: _usage(db))
        return plan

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
        after, limit = _rules.check_page(after, limit)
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

    def snapshot(self, *, forensic: bool = False, records: bool = False) -> Snapshot:
        """Keep verification and the events it vouches for in one transaction.

        A changed action row must not hide what the events prove. An incident package
        names that change, so it asks about the working records too.
        """
        store = self
        with store._reading() as db:
            reader = _Reader(db)
            try:
                reader.verify(records=forensic or records)
                return Snapshot(reader.head(), reader.events())
            except EvidenceChainBroken as exc:
                if not forensic:
                    raise
                error = str(exc)
            readable, damaged = [], []
            fields = (_EVENT_COLUMNS + ", event_hash").split(", ")
            columns = ", ".join(f"CAST({c} AS BLOB)" for c in fields[1:])
            for row in db.execute(f"SELECT sequence, {columns} FROM events ORDER BY sequence"):
                try:
                    readable.append(_checked_event([row[0], *(
                        _text(v) if v is not None else None for v in row[1:]
                    )]))
                except EvidenceChainBroken:
                    run = row[fields.index("run_id")].decode(errors="replace")
                    damaged.append((row[0], run, ""))
            return Snapshot(self._head(db, forensic=True), tuple(readable), error, tuple(damaged))

    def verify(self, *, records: bool = True) -> None:
        self._verified(records)

    def _verified(self, records: bool = True) -> care.Ledger:
        """Recompute the chain, raising ``EvidenceChainBroken`` if it does not hold.

        Check the working records and disposal markers against the same snapshot,
        unless ``records`` is off and only the events matter.
        This cannot detect a coordinated rewrite of the ledger and the records.
        """
        with self._reading() as db:
            head = EMPTY
            expected: dict[str, tuple[int, str | None]] = {}
            actions: dict[str, dict[str, Any]] = {}
            approvals: list[EvidenceEvent] = []
            votes = []
            book = care.Ledger()
            stops: set[str] = set()
            endings: dict[str, str] = {}
            owners: set[tuple[str, str]] = set()
            for row in db.execute(
                f"SELECT {_EVENT_COLUMNS}, event_hash FROM events ORDER BY sequence"
            ):
                event = _event(row[:-1])
                head = check_link(head, event, row[-1])
                endings.update(event.run_rows)
                kind = event.event_type
                if records:
                    life.fold(actions, event, approvals, _INCOMPLETE)
                if kind == names.VOTE_CAST:
                    votes.append(event)
                elif kind in (names.HOLD_SET, names.HOLD_LIFTED):
                    target = _hold_key(event.payload["hold_id"], event.run_id, event.subject_ref)
                    book.change(target, kind == names.HOLD_SET, event.recorded_at)
                elif kind == names.SWITCH_CHANGED:
                    (stops.add if event.payload["off"] else stops.discard)(event.payload["scope"])
                elif kind == names.DELEGATION_MINTED and "delegation_id" in event.payload:
                    owners.add((event.run_id, event.tenant))
                if event.protected_ref is not None:
                    expected[event.protected_ref] = (event.sequence, event.protected_digest)
                if event.event_type == names.PROTECTED_DISPOSED:
                    for unit, field in (("detail", "refs"), ("action", "action_ids"),
                                        ("run", "run_ids")):
                        book.erase(unit, event.payload[field], event.recorded_at)
            for ref, salt, payload in db.execute("SELECT ref, salt, payload FROM protected"):
                sequence, wanted = expected.pop(ref, (0, None))
                if (("detail", ref) in book.removed
                        or protected_digest(_plain(payload), salt) != wanted):
                    raise EvidenceChainBroken(
                        f"protected detail of event {sequence} is not what was recorded"
                    )
            for ref, (sequence, _) in expected.items():
                if ("detail", ref) not in book.removed:
                    raise EvidenceChainBroken(
                        f"protected detail of event {sequence} was removed without a disposal"
                    )
            if not records:
                return book
            if not owners.issubset(db.execute("SELECT run_id, tenant FROM run_owners")):
                raise EvidenceChainBroken(_INCOMPLETE)
            with _working_records():
                self._check_records(db, actions, book, stops, endings, approvals, votes)
            return book

    def _check_records(
        self, db: sqlite3.Connection, actions: dict[str, dict[str, Any]], book: care.Ledger,
        stops: set[str], endings: dict[str, str],
        approvals: list[EvidenceEvent], votes: list[EvidenceEvent],
    ) -> None:
        _custody.check(db, _secret(db), endings.pop("custody", None), rebuild=True)
        if book.holds != {(k, t, h): datetime.fromisoformat(at)
                          for k, t, h, at in db.execute("SELECT * FROM holds")}:
            raise EvidenceChainBroken(_INCOMPLETE)
        if book.removed != {(k, ref): datetime.fromisoformat(at)
                            for k, ref, at in db.execute("SELECT kind, ref, at FROM disposals")}:
            raise EvidenceChainBroken(_INCOMPLETE)
        actual = {_rules.scope_in_the_open(s) for s, in db.execute("SELECT scope FROM switches")}
        if stops != actual or (_backup(db) and "all" not in stops):
            raise EvidenceChainBroken(_INCOMPLETE)
        if endings != _run_rows(db):
            raise EvidenceChainBroken(_INCOMPLETE)
        decisions: dict[str, ActionRecord] = {}
        questioned = {e.action_id for e in approvals}
        former: set[tuple[str, str, str]] = set()
        parties: set[tuple[str, str, str]] = set()
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise EvidenceChainBroken(_INCOMPLETE)
        rows = db.execute(
            f"SELECT a.*, nonce, {_PENDING} AS pending"
            " FROM actions a LEFT JOIN nonces USING (action_id)"
        )
        rows.row_factory = sqlite3.Row
        for row in rows:
            key, status, nonce = row["action_id"], row["status"], row["nonce"]
            run, tenant, redacted = row["run_id"], row["tenant"], row["redacted"]
            stored = actions.pop(key, None)
            if redacted and ("action", key) not in book.removed:
                raise EvidenceChainBroken(f"action {key} was blanked without a disposal")
            record = codec.loads(row["body"], ActionRecord)
            if not stored or not nonce or (stored["run"], stored["tenant"]) != (run, tenant):
                raise EvidenceChainBroken(_INCOMPLETE)
            if stored["digest"] != _row_digest(db, key):
                raise EvidenceChainBroken(_INCOMPLETE)
            if not life.matches(record, stored, status, redacted, row["pending"]):
                raise EvidenceChainBroken(_INCOMPLETE)
            if key in questioned or record.approval_id:
                decisions[key] = record
            former.update(_former_keys(record))
            parties.update(_party_keys(record))
            if ((record.intent.action_id, record.intent.run_id, record.intent.tenant,
                 record.start_sequence) != (key, run, tenant, stored["start"])
                    or (not redacted and record.delegation.body.nonce != nonce)):
                raise EvidenceChainBroken(_INCOMPLETE)
        if actions:
            raise EvidenceChainBroken(_INCOMPLETE)
        if former != set(db.execute("SELECT * FROM former_keys")):
            raise EvidenceChainBroken(_INCOMPLETE)
        if parties != set(db.execute(
            "SELECT action_id, tenant, party_key FROM action_parties WHERE party_key IS NOT NULL"
        )):
            raise EvidenceChainBroken(_INCOMPLETE)
        self._check_decisions(db, approvals, votes, decisions)

    @staticmethod
    def _check_decisions(
        db: sqlite3.Connection, approvals: list[EvidenceEvent], votes: list[EvidenceEvent],
        decisions: dict[str, ActionRecord],
    ) -> None:
        items = {}
        rows = db.execute(
            "SELECT approval_id, action_id, queue, after_the_fact, spent, body"
            " FROM approvals ORDER BY n"
        )
        for event, (aid, key, queue, review, spent, body) in zip(approvals, rows, strict=True):
            item = codec.loads(body, ApprovalItem)
            action = decisions[key]
            _check_item(action, item)
            if review:
                life.check_item_event(item, event, names.EMERGENCY_REVIEW_OPENED)
            else:
                life.check_item_event(item, event)
            requirement = item.requirement
            if ((item.approval_id, requirement.queue, questions.review(item))
                    != (aid, queue, review)
                    or item.requester_id != item.packet.requested_by
                    or event.payload.get("queue", queue) != queue
                    or event.payload.get("quorum", requirement.quorum) != requirement.quorum
                    or not isinstance(questions.deadline(item), datetime)
                    or not isinstance(item.requested_at, datetime)
                    or (not review and action.approval_id != aid)
                    or not questions.consistent(item, spent, action, SqlStore._votes(db, aid))
                    or (item != _redact.approval(item) if life.erased(action)
                        else item.packet_digest != item.packet.digest)):
                raise EvidenceChainBroken(_INCOMPLETE)
            items[aid] = item
        if any(a.approval_id and a.approval_id not in items for a in decisions.values()):
            raise EvidenceChainBroken(_INCOMPLETE)
        rows = db.execute("SELECT approval_id, approver_id, body FROM votes ORDER BY n")
        for event, (aid, actor, body) in zip(votes, rows, strict=True):
            vote = codec.loads(body, Vote)
            _check_vote(items[aid], vote, event)
            if ((vote.approval_id, vote.approver_id) != (aid, actor)
                    or not questions.valid(vote)):
                raise EvidenceChainBroken(_INCOMPLETE)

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
                f"SELECT {_EVENT_COLUMNS}, event_hash FROM events WHERE protected_ref = ?", (ref,)
            ).fetchone()
            if row is None:
                raise ContractViolation("there is no protected detail with that reference")
            source = _checked_event(row)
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
            _Reader(db).verify()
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

    @staticmethod
    def _check_custody(db: sqlite3.Connection) -> None:
        last = _custody.latest(db, f"{_EVENT_COLUMNS}, event_hash")
        expected = _checked_event(last).run_rows["custody"] if last else None
        _custody.check(db, _secret(db), expected, rebuild=False)

    def custody(
        self, *, reader: Principal, run_id: str | None = None,
        subject_ref: str | None = None, action_id: str | None = None,
    ) -> tuple[care.Answer, ...]:
        check_reader(reader)
        if (run_id, subject_ref, action_id).count(None) != 2:
            raise ContractViolation("custody: choose a scope: name one run, subject or action")
        if subject_ref is not None:
            names.check_subject_ref(subject_ref)
        with self._transaction() as db:
            self._check_custody(db)  # One indexed read for a question.
            role = self._setting(db, "custody_role")
            if role is None:
                role = "auditor"  # The standalone store contract.
            if action_id is not None:
                scope, target = "action", action_id
                selected = db.execute("SELECT run_id FROM actions WHERE action_id=?", (target,))
            elif subject_ref is not None:
                scope, target = "subject", subject_ref
                selected = db.execute("SELECT run_id FROM people WHERE form=?", (target,))
            else:
                scope, target = "run", str(run_id)
                selected = db.execute("SELECT ?", (target,))
            allowed = role in reader.roles
            now = utc(self._clock())
            answers = tuple(
                plan.answer
                for run, in selected
                for tenant, plan, _ in self._inventory(
                    db, run, now, action=action_id, subject=subject_ref
                )
                if tenant == reader.tenant
            ) if allowed else ()
            self._append(db, EventDraft(
                domain=EventDomain.HUMAN, event_type=names.CUSTODY_READ,
                run_id=names.PLATFORM, tenant=reader.tenant, actor=reader.id,
                payload={"scope": scope, "target": row_tag(_secret(db), target.encode()),
                         "returned": len(answers)},
            ), by_store=True)
        if not allowed:
            raise ContractViolation("custody: no authority: ask the named ledger reader")
        if not answers:
            raise ContractViolation("custody: no visible record: check the reference and tenant")
        return answers

    def _inventory(
        self, db: sqlite3.Connection, run: str, now: datetime,
        label: str | None = None, cutoff: datetime | None = None, *,
        action: str | None = None, subject: str | None = None,
    ) -> Iterator[tuple[str, care.Decision, list[str]]]:
        """Read only the chosen records, including actual surviving detail."""
        schedule = _plain(self._setting(db, _RETENTION_DAYS) or "{}")
        saved = db.execute("SELECT state, saved_at FROM runs WHERE run_id=?", (run,)).fetchone()
        opened = saved and runs.next_work(codec.loads(saved[0], dict)) != "closed"
        holds = [datetime.fromisoformat(at) for at, in db.execute(
            "SELECT since FROM holds WHERE (kind='run' AND target=?) OR"
            " (kind='subject' AND target IN (SELECT party FROM people WHERE run_id=?))",
            (run, run if run != names.PLATFORM else None))]
        selected = ("action_id=?", action) if action is not None else ("run_id=?", run)
        actions = dict(db.execute(
            f"SELECT action_id, retention_class FROM actions WHERE {selected[0]}", (selected[1],)
        ))
        pending: set[tuple[str, str]] = set()

        def disposal(kind: str, key: str) -> datetime | None:
            row = db.execute("SELECT at, pending FROM disposals WHERE kind=? AND ref=?",
                             (kind, key)).fetchone()
            if not row:
                return None
            if row[1]:
                pending.add((kind, key))
            return datetime.fromisoformat(row[0])

        erased = {key: disposal("action", key) for key in actions}
        erased_actions = {key for key, at in erased.items() if at}
        linked: dict[str, list[tuple[str, datetime, str | None]]] = {}
        remaining: dict[str, list[str]] = {}
        live: list[str] = []
        saw_pending: set[str] = set()

        def term(kind: str, key: str, at: datetime, rule: str | None
                 ) -> tuple[datetime, str | None, int | None]:
            minimum = self._setting(db, f"minimum:{kind}:{key}")
            return at, minimum, schedule.get(rule) if rule else None

        def decide(kind: str, key: str, at: datetime, rules: set[str | None],
                   disposed: datetime | None, work: str, refs: Sequence[str] = (),
                   person: str | None = None) -> care.Decision:
            piece = kind, key
            terms = [term(kind, key, at, rule) for rule in rules]
            terms.extend(term("detail", ref, when, rule)
                         for ref, when, rule in linked.get(key, ()))
            if kind == "run":
                terms.extend(term("action", owner, at, rule) for owner, rule in actions.items()
                             if rule)
            covering = holds
            if run == names.PLATFORM and person:
                covering = holds + [datetime.fromisoformat(t) for t, in db.execute(
                    "SELECT since FROM holds WHERE kind='subject' AND target=?",
                    (names.hold_target(person),))]
            return care.standing(
                kind, key, at, now, holds=covering, work=work, until=care.deadline(terms),
                disposed=disposed, cleaning=piece in pending or key in saw_pending,
                durable=self.durable, linked=refs, cutoff=cutoff, terms=terms,
                selected=label is None or label in rules,
            )

        for tenant, ref, stamp, key, rule, person, event, present in db.execute(
            "SELECT e.tenant, e.protected_ref, e.recorded_at, e.action_id, e.retention_class,"
            " e.subject_ref, e.event_type, p.ref FROM events e"
            " LEFT JOIN protected p ON p.ref=e.protected_ref"
            f" WHERE e.{selected[0]} AND e.protected_ref IS NOT NULL ORDER BY e.sequence",
            (selected[1],)
        ):
            if run == names.PLATFORM and subject and subject != person:
                continue
            gone = disposal("detail", ref)
            if bool(present) == bool(gone):
                raise EvidenceChainBroken(_INCOMPLETE)
            when = datetime.fromisoformat(stamp)
            if present:
                live.append(ref)
                remaining.setdefault(key, []).append(ref)
            if ("detail", ref) in pending:
                saw_pending.update((run, key))
            if key in actions and key not in erased_actions and event != names.PROTECTED_READ:
                linked.setdefault(key, []).append((ref, when, rule))
            elif action is None:
                yield tenant, decide("detail", ref, when, {rule}, gone,
                                     "The run is open." if opened else "", person=person), []

        work = "The run is open." if opened else ""
        for key, rule in actions.items():
            record = self._load_action(db, key)
            task = life.retention(record)
            reason = ""
            if task == "open":
                reason = "The action is open."
            elif task == "review" and self._under_review(db, record):
                reason = "Review is open."
            plan = decide("action", key, record.updated_at, {rule}, erased[key], reason,
                          remaining.get(key, ()))
            if plan.next == "leave" and task != "cleared":
                work = "An action is still kept."
            yield record.intent.tenant, plan, [ref for ref, _, _ in linked.get(key, ())]

        counters = ("/tools", "/day", "/models", "/subject-read")
        if saved and action is None and not run.endswith(counters):
            rules = {rule for rule in actions.values() if rule} or {self._default(db, run)}
            tenant = db.execute(
                "SELECT tenant FROM events WHERE run_id=? ORDER BY sequence LIMIT 1", (run,)
            ).fetchone()
            yield tenant[0] if tenant else names.PLATFORM, decide(
                "run", run, datetime.fromisoformat(saved[1]), rules, disposal("run", run),
                work, live
            ), []

    def dispose(self, *, before: datetime, retention_class: str, authority: str) -> int:
        """Remove what was kept under one class and settled before ``before``.

        Settlement protects the original packet. Later text has its own term.

        The longest limit window is the longest one any started action was checked
        against. Before introducing a longer limit, check what was already disposed.
        """
        if not authority.strip():
            raise ContractViolation("a disposal needs an authority")
        with self._transaction() as db:
            self._check_custody(db)
            now = utc(self._clock())
            window = self._window(db)
            days = self._setting(db, _RETENTION_DAYS)
            care.check_kept_long_enough(
                retention_class, _plain(days) if days is not None else {},
                before=before, now=now,
            )
            removed: dict[str, dict[str, list[str]]] = {}

            def note(tenant: str, kind: str, item: str) -> None:
                lists = removed.setdefault(tenant, {"refs": [], "action_ids": [], "run_ids": []})
                lists[kind].append(item)

            candidates = db.execute(
                "SELECT run_id FROM protected WHERE at < ?"
                f" UNION SELECT run_id FROM actions WHERE {_INTACT} AND settled_at < ?"
                " UNION SELECT run_id FROM runs WHERE saved_at < ? AND NOT EXISTS"
                " (SELECT 1 FROM disposals WHERE kind='run' AND ref=runs.run_id)",
                (to_rfc3339(before),) * 3,
            ).fetchall()
            for run, (tenant, plan, refs) in (
                (rid, item) for rid, in candidates
                for item in self._inventory(db, rid, now, retention_class, before)
            ):
                if plan.next != "erase":
                    continue
                key = plan.answer.reference
                if plan.answer.kind == "action":
                    self._blank_action(db, key, window, now)
                    note(tenant, "action_ids", key)
                elif plan.answer.kind == "run":
                    state = db.execute("SELECT state FROM runs WHERE run_id = ?", (run,)).fetchone()
                    if stub := runs.erase(codec.loads(state[0], dict)):
                        db.execute("UPDATE runs SET state = ? WHERE run_id = ?",
                                   (codec.dumps(stub), run))
                        self._dirty_runs.add(run)
                        note(tenant, "run_ids", run)
                else:
                    refs = [key]
                for ref in refs:
                    db.execute("DELETE FROM protected WHERE ref = ?", (ref,))
                    note(tenant, "refs", ref)
            if removed and self.durable:
                self._set(db, _NOT_CLEAN, new_id("dsp"))
            total = 0
            for tenant, lists in removed.items():
                longest = max(len(items) for items in lists.values())
                total += sum(len(items) for items in lists.values())
                for start in range(0, longest, DISPOSAL_BATCH):
                    batch = {k: v[start : start + DISPOSAL_BATCH] for k, v in lists.items()}
                    db.executemany(
                        "INSERT INTO disposals VALUES (?, ?, ?, ?)",
                        ((kind, ref, to_rfc3339(now), self.durable)
                         for kind, field in (("detail", "refs"), ("action", "action_ids"),
                                             ("run", "run_ids")) for ref in batch[field]),
                    )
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
                        by_store=True, recorded_at=now,
                    )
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

    def _blank_action(
        self, db: sqlite3.Connection, action_id: str, window: timedelta, now: datetime,
    ) -> None:
        record = self._load_action(db, action_id)
        action_digest, started, principal = db.execute(
            "SELECT action_digest, started_at, principal_tag FROM actions WHERE action_id = ?",
            (action_id,),
        ).fetchone()
        intent = record.intent
        counted = life.account(record) == "count"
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
            recent = missing_party and first > now - _ADDRESS_WINDOW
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
            f" {_ERASE} WHERE action_id = ?",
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

    def _under_review(self, db: sqlite3.Connection, record: ActionRecord) -> bool:
        """Whether an emergency still waits for its review, or for the rest of it. What the
        reviewers have to look at may not go before they are done."""
        reviews = db.execute(
            "SELECT approval_id, body FROM approvals WHERE action_id = ? AND after_the_fact = 1",
            (record.intent.action_id,),
        )
        check = self._reviews.get(record.delegation.body.audience)
        for approval_id, body in reviews:
            item = codec.loads(body, ApprovalItem)
            votes = tuple(self._votes(db, approval_id))
            if check is None or not check(item, votes):
                return True
        return False

    def other_builds(self, build: str) -> int:
        """Count waiting actions that belong to another build."""
        with self._reading() as db:
            return self._other_builds(db, build)

    @staticmethod
    def _other_builds(
        db: sqlite3.Connection, build: str, tenants: frozenset[str] | None = None,
    ) -> int:
        """Read only the build. Older files lack fields needed for a full action."""
        return int(db.execute(
            f"SELECT count(*) FROM actions WHERE {_WAITING}"
            " AND json_extract(body, '$.fields.intent.fields.build') IS NOT ?"
            " AND (? OR tenant IN (SELECT value FROM json_each(?)))",
            (build, tenants is None, json.dumps(sorted(tenants or ()))),
        ).fetchone()[0])

    def _index_change(self, db: sqlite3.Connection, record: ActionRecord) -> None:
        """Changing the key binding or adding a measure also changes the stored row."""
        i = record.intent
        self._append(db, EventDraft(EventDomain.TOOL, names.ACTION_OBSERVED, i.run_id,
                                    i.tenant, "store", action_id=i.action_id), with_change=True)

    def _require_unit(
        self, db: sqlite3.Connection, name: str, unit: str, since: datetime,
        tenants: frozenset[str] | None,
    ) -> None:
        """Keep only a newly declared measure, while the original is still on file."""
        rows = db.execute(
            f"SELECT action_id, body FROM actions WHERE capability = ? AND {_COUNTED}"
            " AND started_at > ? AND (? OR tenant IN (SELECT value FROM json_each(?)))",
            (name, to_rfc3339(since), tenants is None, json.dumps(sorted(tenants or ()))),
        )
        for key, body in rows:
            record = codec.loads(body, ActionRecord)
            if unit in record.quantities:
                continue
            updated = _measured(record, unit)
            db.execute("UPDATE actions SET body = ? WHERE action_id = ?",
                       (codec.dumps(updated), key))
            self._index_change(db, updated)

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
        reviewed: tuple[str, ReviewCheck] | None = None,
        custody_role: str | None = "auditor",
        quantities: Sequence[tuple[str, str, timedelta]] = (),
    ) -> None:
        """Set the class for events and actions that no rule gave one, and with ``days``
        the shortest time of every class. See ``Store.use_default_retention``.

        Kept in the database, so every process that opens the file agrees. It applies
        from now on: an event's class is part of its hash and cannot be changed.
        """
        names.check_identifier("retention class", class_id)
        if days is not None:
            days = dict(days)
            for name, count in days.items():
                names.check_identifier("retention class", name)
                strict.optional(strict.integer(1))(count, f"retention[{name}].days")
        with self._transaction() as db:
            owner = self._setting(db, "owner")
            app = ""
            if start is not None:
                now = self._clock().astimezone(UTC)
                if callable(start):
                    start = start(now)
                plan, rules = self._check_start(db, start, shares_with)
                if plan == "install":
                    app = start.payload["app"]
                    prior = self._current(db).get(app)
                    active = releases.apply(prior, start.payload)
                    if releases.work(active, rules) == "settle":
                        if tag is not None:
                            self._tag = tag
                        return
                for name, unit, window in quantities:
                    self._require_unit(db, name, unit, now - window, tenants)
                if plan != "record":
                    # Another worker can put an action on hold right up to this transaction.
                    count = self._other_builds(db, build, tenants) if build else None
                    payload = {**start.payload, "waiting_under_other_build": count}
                    start = replace(start, payload=payload)
            if owner and not app:
                raise ContractViolation("release: schedule belongs to the app: start a new release")
            if (not owner or json.loads(owner)[0] == app
                    or not self._setting(db, _DEFAULT_RETENTION)):
                self._set(db, _DEFAULT_RETENTION, class_id)
            if days is not None:
                known = _plain(self._setting(db, _RETENTION_DAYS) or "{}")
                if app:
                    # Each app owns only its own rules. Disposal covers a class across
                    # apps, so it observes the strongest applicable minimum.
                    plan = canonical_json({"default": class_id, "days": days})
                    self._set(db, "schedule:" + app, plan)
                    merged: dict[str, int | None] = {}
                    for value, in db.execute(
                        "SELECT value FROM settings WHERE name GLOB 'schedule:*'"
                    ):
                        for label, minimum in _plain(value)["days"].items():
                            other = merged.get(label, 0)
                            merged[label] = (None if minimum is None or other is None
                                             else max(minimum, other))
                    days = merged
                self._set(db, _RETENTION_DAYS, canonical_json({**known, **days}))
            if start is not None:
                self._set(db, "custody_role", custody_role or "")
                self._append(db, start, recorded_at=now)

        if tag is not None:
            self._tag = tag
        if reviewed is not None:
            audience, check = reviewed
            with self._lock:
                self._reviews[audience] = check

    def set_hold(
        self,
        *,
        hold_id: str,
        active: bool,
        authority: str,
        run_id: str | None = None,
        subject_ref: str | None = None,
    ) -> int:
        """Place or lift a legal hold on one run or one person. See ``Store.set_hold``.

        Holds add up, and all must be lifted. Lifting one that does not exist is an
        error: a silent typo would leave the real one in place.
        """
        strict.boolean(active, "hold.active")
        if (run_id is None) == (subject_ref is None):
            raise ContractViolation("a hold is on one run or on one person")
        if subject_ref is not None:
            names.check_subject_ref(subject_ref)
        key = _hold_key(hold_id, run_id, subject_ref)
        with self._transaction() as db:
            held = db.execute(
                "SELECT 1 FROM holds WHERE kind = ? AND target = ? AND hold_id = ?", key
            ).fetchone()
            now = utc(self._clock())
            op = care.hold(active, held is not None, hold_id)
            if op == "insert":
                db.execute("INSERT INTO holds VALUES (?, ?, ?, ?)", (*key, to_rfc3339(now)))
            elif op == "delete":
                db.execute("DELETE FROM holds WHERE kind = ? AND target = ? AND hold_id = ?", key)
            tenant = db.execute(
                "SELECT tenant FROM events WHERE run_id = ? ORDER BY sequence LIMIT 1", (run_id,)
            ).fetchone()
            if run_id is not None and tenant is None:
                raise ContractViolation("hold: unknown run: begin the run or hold the subject")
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
                by_store=True, recorded_at=now,
            )
            field = "party" if subject_ref else "run_id"
            return int(db.execute(
                f"SELECT count(DISTINCT form) FROM people WHERE {field}=?", (key[1],)
            ).fetchone()[0])

    @staticmethod
    def _person(db: sqlite3.Connection, run: str, form: str) -> None:
        db.execute("INSERT OR IGNORE INTO people VALUES (?, ?, ?)",
                   (run, form, names.hold_target(form)))

    @staticmethod
    def _head(db: sqlite3.Connection, *, forensic: bool = False) -> ChainHead:
        row = db.execute(
            "SELECT sequence, CAST(event_hash AS BLOB) FROM events ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
        if not row:
            return EMPTY
        try:
            return ChainHead(row[0], _text(row[1]))
        except EvidenceChainBroken:
            if not forensic:
                raise
            # Only an incident report and its audit can use an unknown predecessor.
            return ChainHead(row[0], None)

    def _append(
        self,
        db: sqlite3.Connection,
        draft: EventDraft,
        *,
        recorded_at: datetime | None = None,
        by_store: bool = False,
        with_change: bool = False,
    ) -> EvidenceEvent:
        """``with_change`` says that the change this event tells is in this transaction."""
        payload = names.check_draft(draft)
        if (draft.event_type in ONLY_WITH_ITS_CHANGE or "closed" in payload
                or "fact" in payload) and not (with_change or by_store):
            raise ContractViolation(f"{draft.event_type} is written with the change it tells")
        if draft.event_type in names.STORE_ONLY and not by_store:
            raise ContractViolation(f"only the store writes {draft.event_type}")
        audit = draft.event_type == names.EVIDENCE_EXPORTED or (
            draft.event_type == names.POLICY_DENIED
            and (draft.protected or {}).get("reason_code") == "reader_of_another_tenant"
        )
        head = self._head(db, forensic=audit)
        detail: tuple[str, str, str] | None = None
        ref = content_digest = None
        rule = draft.retention_class
        if draft.protected is not None:
            ref, salt = f"prt_{secrets.token_hex(16)}", secrets.token_hex(16)
            text = canonical_json(draft.protected)
            content_digest = protected_digest(_plain(text), salt)
            detail = (ref, salt, text)
            if draft.action_id and draft.event_type != names.PROTECTED_READ:
                owner = db.execute(
                    "SELECT retention_class FROM actions WHERE action_id=? AND NOT EXISTS"
                    " (SELECT 1 FROM disposals WHERE kind='action' AND ref=actions.action_id)",
                    (draft.action_id,)).fetchone()
                if owner and not rule:
                    rule = owner[0]
            self._minimum(db, "detail", ref, draft.run_id, rule)
        changed: Collection[str] = ()
        if draft.event_type == names.PROTECTED_DISPOSED:
            changed = payload["action_ids"]
        elif draft.action_id and with_change:
            changed = (draft.action_id,)
        moment = recorded_at if recorded_at is not None else utc(self._clock())
        if draft.subject_ref and draft.event_type not in (names.HOLD_SET, names.HOLD_LIFTED):
            self._person(db, draft.run_id, draft.subject_ref)
        if detail is not None:
            db.execute("INSERT INTO protected VALUES (?, ?, ?, ?, ?)",
                       (*detail, to_rfc3339(moment), draft.run_id))
        rows: dict[str, str] = {}
        deltas = [] if self._unsealed else _custody.changes(db)
        if self._dirty_runs or self._dirty_settings or deltas:
            secret = _secret(db)
            rows = _run_rows(db, self._dirty_runs, self._dirty_settings, secret)
            if deltas:
                rows.update(_custody.seal(db, secret, deltas))
        event = EvidenceEvent(
            run_rows=rows,
            action_rows={key: _row_digest(db, key) for key in changed},
            sequence=head.sequence + 1,
            prev_hash=head.event_hash,
            recorded_at=moment,
            domain=draft.domain,
            event_type=draft.event_type,
            run_id=draft.run_id,
            tenant=draft.tenant,
            actor=draft.actor,
            payload=payload,
            action_id=draft.action_id,
            subject_ref=draft.subject_ref,
            retention_class=rule or self._default(db, draft.run_id),
            protected_ref=ref,
            protected_digest=content_digest,
        )
        self._dirty_runs.clear()
        self._dirty_settings.clear()
        db.execute(
            f"INSERT INTO events ({_EVENT_COLUMNS}, event_hash)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                canonical_json(event.run_rows),
                canonical_json(event.action_rows),
                event.event_hash,
            ),
        )
        return event

    # -- runs and switches ----------------------------------------------------

    @staticmethod
    def _managed(state: Mapping[str, Any]) -> bool:
        return {"run_id", "owner", "revision", "status"} <= state.keys()

    def marks_since(
        self, tenant: str, principal_id: str, subject: str | None, since: datetime
    ) -> tuple[frozenset[str], DataClass]:
        """The labels and highest class read across matching runs since this time."""
        with self._reading() as db:
            return self._marks_since(db, tenant, principal_id, subject, since)

    @staticmethod
    def _marks_since(
        db: sqlite3.Connection, tenant: str, principal_id: str, subject: str | None,
        since: datetime,
    ) -> tuple[frozenset[str], DataClass]:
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

    @staticmethod
    def _check_pages(db: sqlite3.Connection, pages: Sequence[str], *, quote: bool = False) -> None:
        if not pages:
            return
        if db.execute(
            "SELECT 1 FROM events WHERE run_id = ? AND event_type = ?"
            " AND json_extract(payload, '$.page') IN (SELECT value FROM json_each(?))",
            (names.RETRIEVAL_WITHDRAWN, names.RETRIEVAL_WITHDRAWN, json.dumps(pages)),
        ).fetchone():
            raise PolicyDenied(
                "quotation: page withdrawn: cite a currently reviewed page" if quote else
                "read: page withdrawn: search again", reason_code="source_not_reviewed"
            )

    def commit_read(
        self, admission: Admission, event: EventDraft, *, labels: frozenset[str],
        level: DataClass, personal: bool, reader: str | None, expires_at: datetime | None = None,
        reader_day: date | None = None,
    ) -> None:
        run_id = event.run_id
        pages = event.payload.get("pages", ())
        documents = event.event_type == names.RETRIEVAL_PERFORMED
        if documents:
            if len(pages) != event.payload["returned"]:
                raise ContractViolation("read: wrong page count: supply the selected pages")
        elif event.event_type != names.MEMORY_READ or "returned_count" not in event.payload:
            raise ContractViolation("read: missing result: supply the recorded page or note")
        with self._transaction() as db:
            self._check_pages(db, pages)
            scopes = event.payload.get("switches")
            if documents and scopes and self._switched_off(db, scopes):
                raise PolicyDenied("read: source stopped: search again", reason_code="kill_switch")
            if documents:
                self._charge_work(db, run_id, "retrieved_chunks", len(pages))
            seen = to_rfc3339(self._clock())
            if personal:
                self._put_run(db, f"{run_id}/subject-read", codec.dumps({}))
            self._mark(db, run_id, labels, seen, level)
            if documents and len(pages) > names.MAX_OPEN_ITEMS:
                detail = event.protected or {}
                size = names.MAX_OPEN_ITEMS
                for offset in range(0, len(pages), size):
                    part = pages[offset:offset + size]
                    self._append(db, replace(
                        event, payload={**event.payload, "returned": len(part), "pages": part,
                                        "withheld": 0 if offset else event.payload["withheld"]},
                        protected={**detail, "citations": detail["citations"][offset:][:size]},
                    ))
            else:
                self._append(db, event)
            now = self._admit(db, run_id, event.tenant, admission, model=reader)
            if reader_day is not None and now.date() != reader_day:
                raise PolicyDenied("read: UTC day changed: search again", reason_code="expired")
            if expires_at is not None and now >= expires_at:
                raise PolicyDenied("memory: note expired: read again", reason_code="expired")

    def _charge_work(
        self, db: sqlite3.Connection, run_id: str, counter: str, amount: int,
    ) -> int:
        key = f"{run_id}/tools"
        row = db.execute("SELECT state FROM runs WHERE run_id = ?", (key,)).fetchone()
        if not row:
            raise ContractViolation("run: no budget: begin the run first")
        account = codec.loads(row[0], dict)
        used = account[counter] + amount
        limit = account["ceilings"][f"max_{counter}"]
        if used > limit:
            raise BudgetExhausted(f"run: went over its budget of {limit} {counter}: stop this run")
        account[counter] = used
        self._put_run(db, key, codec.dumps(account))
        return int(used)

    def _session(
        self, db: sqlite3.Connection, run_id: str, caller: SignedDelegation, now: datetime,
    ) -> str:
        account = codec.loads(self._run_going(db, f"{run_id}/tools") or "{}", dict)
        signed = caller.body.principal.authenticated_at
        answer, save = sessions.derive(account, signed, now)
        if save:
            self._expiry = run_id, signed, now
        return answer

    def _admit(
        self, db: sqlite3.Connection, run_id: str, tenant: str,
        admission: Admission | None, *, model: str | None = None,
    ) -> datetime:
        scopes = ["all", f"tenant:{tenant}"]
        if model is not None:
            scopes.append(f"model:{model}")
        if admission is None:
            raise ContractViolation("run: missing caller: pass its signed delegation")
        caller, release = admission
        self._check_run(db, run_id, self._switched_off(db, scopes))
        body = caller.body
        self._check_owner(db, run_id, caller)
        if body.tenant != tenant:
            raise ContractViolation("run: wrong tenant: use the run's own tenant")
        now = self._clock_for(body.audience)().astimezone(UTC)

        if self._session(db, run_id, caller, now) != "admit":
            raise PolicyDenied("session: no longer current: sign in again", reason_code="expired")
        self._check_release(db, release)
        if not body.is_live(now=now):
            raise PolicyDenied("run: authority expired: sign in again", reason_code="expired")
        return now

    @staticmethod
    def _check_finished(db: sqlite3.Connection, scope: str, *values: str) -> None:
        rows = db.execute(f"SELECT body FROM actions WHERE {_UNFINISHED}"
                          f" AND ({scope})", values)
        if any(not life.finished(codec.loads(row[0], ActionRecord)) for row in rows):
            refusal = PolicyDenied("run: work still open: settle it first", reason_code="work_open")
            refusal.disclosed = True
            raise refusal

    def _end_questions(self, db: sqlite3.Connection, run_id: str) -> None:
        """What waited for a person closes with the run. It never started."""
        for body, in db.execute(
            f"SELECT body FROM actions WHERE run_id = ? AND {_VOTING} ORDER BY n",
            (run_id,),
        ).fetchall():
            record = codec.loads(body, ActionRecord)
            intent = record.intent
            closed, drafts = life.close(record, EventDraft(
                EventDomain.TOOL, "", run_id, intent.tenant, intent.principal_id,
                {"public_code": "not_permitted", "retryable": False},
                protected={"reason_code": "run_ended"}, action_id=intent.action_id,
                subject_ref=record.subject_tag,
            ), self._clock(), "run_ended")
            self._save_action(db, closed)
            self._append(db, drafts[0], with_change=True)

    def _end_models(self, db: sqlite3.Connection, run_id: str) -> None:
        """Keep the full debit on its original day. A later answer only adds evidence."""
        key = f"{run_id}/models"
        raw = self._run_going(db, key)
        if not raw:
            return
        account = codec.loads(raw, dict)
        for call in billing.lost(account):
            row = db.execute(
                "SELECT actor, subject_ref, payload FROM events WHERE run_id = ?"
                " AND event_type = ? AND json_extract(payload, '$.call_id') = ?",
                (run_id, billing.CALLED, call),
            ).fetchone()
            if not row:
                raise ContractViolation("model: missing reservation: check the original call")
            event = billing.loss(run_id, account["tenant"], row[0], row[1], json.loads(row[2]))
            account = self._account_call(db, event, account, None, None, loss=True)

    def swap_run(
        self,
        run_id: str,
        state: Mapping[str, Any],
        *,
        was: Mapping[str, Any] | None,
        event: EventDraft | None = None,
        alive: str | None = None,
        step: Admission | None = None,
        model: ModelReservation | None = None,
        daily_tokens: int | None = None,
        opening: tuple[str, int] | None = None,
    ) -> bool:
        """Checkpoint a run unless somebody else did since. See ``Store.swap_run``."""
        expected = None if was is None else codec.dumps(dict(was))
        with self._transaction() as db:
            if alive is not None:
                self._check_run(db, alive)
            stored = self._run_going(db, run_id)
            if stored != expected:
                return False
            if event and event.protected and "signin" in event.protected:
                account = codec.loads(self._run_going(db, f"{run_id}/tools") or "{}", dict)
                proof = event.protected
                if sessions.close(account, proof["signin"], proof["automatic"]) == "ignore":
                    if event.domain is EventDomain.AGENT:
                        raise PolicyDenied("session: replaced: use the newest sign-in",
                                           reason_code="session_over")
                    return False
            previous = was or {}
            if (event and event.domain is not EventDomain.MODEL) or (
                self._managed(previous) or "workflow_id" in state or "status" in state
            ):
                state, event = runs.checkpoint(was, state, event)
            if self._managed(state) or self._managed(previous):
                if not self._managed(state):
                    raise ContractViolation("checkpoint: incomplete: keep the managed fields")
                if state.get("run_id") != run_id or (
                    "owner" in previous and state.get("owner") != previous["owner"]
                ):
                    raise ContractViolation("checkpoint: wrong owner: keep the original run")
                started = not previous and state.get("workflow_id")
                if started and event and state.get("case"):
                    if event.payload.get("case_ref") != state["case"]:
                        raise ContractViolation("case: missing reference: record the saved case")
                    from ..runtime.workflow import check_form

                    form = event.payload["case_form"]
                    known = db.execute(
                        "SELECT json_extract(payload, '$.case_form') FROM events WHERE "
                        "event_type = ? AND json_extract(payload, '$.case_kind') = ? LIMIT 1",
                        (runs.START, event.payload["case_kind"]),
                    ).fetchone()
                    if known:
                        check_form(form, known[0])
                    self._case_subject(db, state["case"], event.subject_ref)
            if model is not None and event is None:
                raise ContractViolation("model: missing start: record the reservation")
            if event and event.domain is EventDomain.MODEL:
                if (was is None or run_id != f"{event.run_id}/models" or state
                        or event.tenant != was.get("tenant")):
                    raise ContractViolation("checkpoint: wrong model event: use this run's account")
                self._account_call(db, event, was, model, daily_tokens)
                return True
            if run_id.endswith("/models"):
                billing.opening(was, state)
                if was is None:
                    if opening is None:
                        raise ContractViolation("model: missing day: open with the daily limit")
                    self._open_account(db, run_id.removesuffix("/models"), *opening)
            elif run_id.endswith("/tools"):
                sessions.validate(previous, state)
                _rules.check_no_refund(previous, state)
                if self.durable:
                    # A second handle may share this connection, even through a wrapper.
                    timers = set(state.get("clocks", ()))
                    peers = set(previous.get("clocks", ())) - self._timers.get(run_id, set())
                    self._timer_change = run_id, timers - peers
            elif run_id.endswith("/day"):
                old = was or {"tokens": 0, "runs": []}
                if (event is not None or state.get("tokens") != old["tokens"]
                        or state.get("runs", [])[:-1] != old["runs"]
                        or len(state.get("runs", [])) != len(old["runs"]) + 1):
                    raise ContractViolation("model: wrong daily change: add one run")
            elif event is not None:
                if event.run_id != run_id:
                    raise ContractViolation("checkpoint: wrong event: use the same run")
                if state.get("run_id", run_id) != run_id:
                    raise ContractViolation("checkpoint: wrong state: use the same run")
                owner = (was or state).get("owner")
                if owner and owner["tenant"] != event.tenant:
                    raise ContractViolation("checkpoint: wrong tenant: use the run owner")
            # An operator checked these actions. A start or a new approval
            # between that check and this write calls for a fresh decision.
            if event and event.domain is EventDomain.HUMAN:
                current = dict(db.execute(
                    "SELECT action_id, status FROM actions WHERE run_id = ?", (run_id,)
                ))
                if current != (event.protected or {}).get("actions"):
                    return False
            if step is not None:
                used = self._charge_work(db, run_id, "steps", 1)
                if used != state["budget"]["steps"]:
                    raise PolicyDenied("step: stale count: resume this run", reason_code="stale")
            self._put_run(db, run_id, codec.dumps(dict(state)))
            if event is not None:
                if "open_model_calls" in event.payload:
                    raw = self._run_going(db, f"{run_id}/models")
                    if raw:
                        use = billing.ModelUse(**codec.loads(raw, dict))
                        event = replace(event, payload={**event.payload, **billing.display(use)})
                self._append(db, event)
            if step is not None:
                self._admit(db, run_id, step[0].body.tenant, step)
        return True

    def _open_account(
        self, db: sqlite3.Connection, run_id: str, key: str, limit: int,
    ) -> None:
        row = self._run_going(db, key)
        day: dict[str, Any] = codec.loads(row, dict) if row else {"runs": [], "tokens": 0}
        if run_id in day["runs"]:
            return
        if len(day["runs"]) >= limit:
            raise LimitReached(
                "daily.runs: no runs left for this person: wait until the next UTC day",
                reason_code="daily_runs",
            )
        self._put_run(db, key, codec.dumps({**day, "runs": [*day["runs"], run_id]}))

    def _account_call(
        self, db: sqlite3.Connection, event: EventDraft, was: Mapping[str, Any],
        model: ModelReservation | None, ceiling: int | None, *, loss: bool = False,
    ) -> dict[str, Any]:
        last = db.execute(
            "SELECT payload FROM events WHERE run_id = ? AND domain = 'model'"
            " AND json_extract(payload, '$.call_id') = ? ORDER BY sequence DESC LIMIT 1",
            (event.run_id, event.payload.get("call_id")),
        ).fetchone()
        entry = billing.apply(was, event, json.loads(last[0]) if last else None, model, loss=loss)
        if model:
            if model.admission is None or ceiling is None:
                raise ContractViolation("model: missing grant or reused id: reserve a new call")
            self._model_marks(db, event, model, model.admission[0])
        if entry.account != was:
            self._put_run(db, f"{event.run_id}/models", codec.dumps(entry.account))
        if entry.day and entry.debit:
            self._debit(db, entry.day, entry.debit, ceiling if model else None)
        self._append(db, entry.event)
        if model:
            now = self._admit(db, event.run_id, event.tenant, model.admission,
                              model=event.payload["model_id"])
            if model.day != now.astimezone(UTC).date():
                raise PolicyDenied("model: UTC day changed: ask again", reason_code="expired")
        return entry.account

    def _debit(self, db: sqlite3.Connection, key: str, change: int, ceiling: int | None) -> None:
        row = self._run_going(db, key)
        day: dict[str, Any] = codec.loads(row, dict) if row else {"runs": [], "tokens": 0}
        day["tokens"] += change
        if ceiling is not None and day["tokens"] > ceiling:
            raise LimitReached(
                "daily.model_tokens: not enough tokens: wait until the next UTC day",
                reason_code="daily_tokens",
            )
        self._put_run(db, key, codec.dumps(day))

    def _model_marks(
        self, db: sqlite3.Connection, event: EventDraft, model: ModelReservation,
        caller: SignedDelegation,
    ) -> None:
        run_id = event.run_id
        now = self._clock_for(caller.body.audience)().astimezone(UTC)
        earlier, highest = self._marks_since(
            db, event.tenant, caller.body.principal.id, event.subject_ref, now - timedelta(hours=24)
        )
        seen = to_rfc3339(self._clock())
        if model.personal:
            self._put_run(db, f"{run_id}/subject-read", codec.dumps({}))
        self._mark(db, run_id, model.labels, seen)
        labels = frozenset(row[0] for row in db.execute(
            "SELECT label FROM run_labels WHERE run_id = ?", (run_id,)
        ))
        level = _highest(db.execute(
            "SELECT data_class FROM run_classes WHERE run_id = ?", (run_id,)
        ))
        level = max(level, highest, key=lambda item: item.rank)
        if not earlier <= model.cleared or not labels <= model.cleared or (
            level.rank > DataClass.INTERNAL.rank and level not in model.classes
        ):
            raise PolicyDenied(
                "model: new read: check clearance again", reason_code="model_refused"
            )

    @staticmethod
    def _check_run(
        db: sqlite3.Connection, run_id: str, switched_off: str | None = None,
    ) -> dict[str, Any]:
        """Charges and evidence can outlive a run. New work cannot."""
        row = db.execute("SELECT state FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        state = {} if row is None else codec.loads(row[0], dict)
        _rules.check_not_stopped(state=state, switched_off=switched_off)
        return state

    @staticmethod
    def _run_going(db: sqlite3.Connection, run_id: str) -> str | None:
        """The stored checkpoint, if any. Refuses for a run that has ended."""
        row = db.execute("SELECT state FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        if runs.next_work(codec.loads(row[0], dict)) == "closed":
            raise ContractViolation(f"run {run_id} has ended")
        return str(row[0])

    def _put_run(self, db: sqlite3.Connection, run_id: str, text: str) -> None:
        state = codec.loads(text, dict)
        plan = runs.write_plan(state)
        self._minimum(db, "run", run_id, run_id)
        if plan == "settle":
            self._check_finished(db, _CASE_WORK, run_id, run_id)
        if plan != "save":
            self._timer_change = f"{run_id}/tools", set()
            if db.execute(
                "UPDATE runs SET state = json_set(state, '$.clocks', json('{}'))"
                " WHERE run_id = ? AND json_type(state, '$.clocks') = 'object'",
                (f"{run_id}/tools",),
            ).rowcount:
                self._dirty_runs.add(f"{run_id}/tools")
            self._end_models(db, run_id)
            if state.get("run_id") == run_id:
                self._end_questions(db, run_id)
        self._dirty_runs.add(run_id)
        self._saved_at = self._clock().astimezone(UTC)
        db.execute(
            "INSERT OR REPLACE INTO runs VALUES (?, ?, ?)",
            (run_id, to_rfc3339(self._saved_at), text),
        )

    def load_run(self, run_id: str) -> Mapping[str, Any] | None:
        """Load the last checkpoint."""
        with self._reading() as db:
            row = db.execute("SELECT state FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            state = None if row is None else codec.loads(row[0], dict)
            if run_id in self._timers and not (state or {}).get("clocks"):
                self._timers.pop(run_id)  # another connection closed the run
            return state

    def _mark(
        self, db: sqlite3.Connection, run_id: str, labels: frozenset[str], seen: str,
        level: DataClass = DataClass.PUBLIC,
    ) -> None:
        if level is not DataClass.PUBLIC:
            self._dirty_runs.add(run_id)
            db.execute(
                "INSERT INTO run_classes VALUES (?, ?, ?)"
                " ON CONFLICT DO UPDATE SET seen = max(seen, excluded.seen)",
                (run_id, level.value, seen),
            )
        if not labels:
            return
        self._dirty_runs.add(run_id)
        db.executemany(
            "INSERT INTO run_labels VALUES (?, ?, ?)"
            " ON CONFLICT DO UPDATE SET seen = max(seen, excluded.seen)",
            [(run_id, label, seen) for label in sorted(labels)],
        )

    def add_run_labels(self, run_id: str, labels: frozenset[str]) -> frozenset[str]:
        """Add labels this run has seen in clear, and return all of them. Only grows."""
        with self._transaction() as db:
            if labels:
                self._mark(db, run_id, labels, to_rfc3339(self._clock()))
            rows = db.execute("SELECT label FROM run_labels WHERE run_id = ?", (run_id,)).fetchall()
        return frozenset(row[0] for row in rows)

    def raise_run_class(
        self, run_id: str, data_class: DataClass = DataClass.PUBLIC
    ) -> DataClass:
        """The highest class this run has read, once this class counts too."""
        asking = data_class is DataClass.PUBLIC
        with self._reading() if asking else self._transaction() as db:
            if not asking:
                self._mark(db, run_id, frozenset(), to_rfc3339(self._clock()), data_class)
            return _highest(db.execute(
                "SELECT data_class FROM run_classes WHERE run_id = ?", (run_id,)
            ))

    def set_switch(self, scope: str, *, off: bool, by: str, reason: str) -> None:
        """Turn ``scope`` off or on again. See ``Store.set_switch``."""
        strict.boolean(off, "switch.off")
        _rules.check_switch(scope)
        if not reason.strip():
            raise ContractViolation("changing a switch needs a reason")
        with self._transaction() as db:
            if off:
                db.execute("INSERT OR IGNORE INTO switches VALUES (?)", (scope,))
            else:
                if scope == "all" and _backup(db):
                    restore = _Reader(db)
                    restore.verify()
                    from .sqlite import _mark_backup

                    _mark_backup(db, False)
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
        if _backup(db):
            return "all"
        off = {row[0] for row in db.execute("SELECT scope FROM switches")}
        stopped = {_rules.scope_in_the_open(s.removeprefix("capability:"))
                   for s in off if s.startswith("capability:")}
        wanted = [s for s in scopes if s.startswith("capability:")]
        if stopped and wanted:
            linked = releases.families(_starts(db))
            for scope in wanted:
                name = _rules.scope_in_the_open(scope.removeprefix("capability:"))
                if stopped.intersection(linked.get(name, ())):
                    off.add(scope)
        return next((scope for scope in scopes if scope in off), None)


def _starts(db: sqlite3.Connection) -> list[dict[str, Any]]:
    return [codec.loads(row[0], dict) for row in db.execute(
        "SELECT payload FROM events WHERE run_id = ? AND event_type = ? ORDER BY sequence",
        (names.PLATFORM, names.PLATFORM_STARTED),
    )]


def _usage(db: sqlite3.Connection) -> dict[str, str]:
    """Compare in the public spelling. A long name's digest cannot be decoded."""
    rows = db.execute(
        "SELECT DISTINCT capability FROM actions UNION ALL "
        "SELECT substr(scope, 12) FROM switches WHERE scope GLOB 'capability:*'"
    )
    return {_rules.scope_in_the_open(name): name for name, in rows}


def _version_of_data(db: sqlite3.Connection) -> tuple[int, int]:
    """SQLite reports changes from other connections and this connection separately."""
    return db.execute("PRAGMA data_version").fetchone()[0], db.total_changes


def _backup(db: sqlite3.Connection) -> bool:
    return bool(db.execute("PRAGMA application_id").fetchone()[0] == BACKUP_ID)


_INCOMPLETE = "store: working records disagree with evidence: restore a complete backup"


@contextmanager
def _working_records() -> Iterator[None]:
    """A missing row, an unreadable body and a mismatched field all break the snapshot."""
    try:
        yield
    except (ContractViolation, DigestMismatch, ValueError, TypeError, AttributeError, LookupError):
        raise EvidenceChainBroken(_INCOMPLETE) from None


def _check_item(action: ActionRecord, item: ApprovalItem) -> None:
    intent = action.intent
    if (item.action_id, item.action_digest) != (intent.action_id, _action_digest(action)):
        raise DigestMismatch("the approval item describes a different action")
    if (item.run_id, item.tenant) != (intent.run_id, intent.tenant):
        raise ContractViolation("the approval item names another run or tenant")


def _check_vote(item: ApprovalItem, vote: Vote, event: EventDraft | EvidenceEvent) -> None:
    if (vote.action_digest, vote.packet_digest) != (item.action_digest, item.packet_digest):
        raise DigestMismatch("the vote is about something else")
    life.check_item_event(item, event, names.VOTE_CAST, outcome=questions.outcome(vote))
    if event.actor != vote.approver_id:
        raise ContractViolation("the event names somebody else as the voter")


def _request_keys(record: ActionRecord) -> dict[str, tuple[str | None, str]]:
    intent = record.intent
    return {**record.former_tags, intent.capability: (intent.idempotency_key, record.request_tag)}


def _decode_action(row: Sequence[Any]) -> ActionRecord:
    record = codec.loads(row[0], ActionRecord)
    if not life.same_projection(record, *row[1:]):
        raise ContractViolation("action: columns differ from facts: restore the original record")
    return record


def _run_setting(name: str) -> bool:
    return name in ("owner", "custody_role", _DEFAULT_RETENTION, _RETENTION_DAYS, _LONGEST_WINDOW,
                    _NOT_CLEAN) or name.startswith(
        ("schedule:", "plan:", "minimum:")
    )


def _secret(db: sqlite3.Connection) -> bytes:
    secret = SqlStore._setting(db, "action_row_key")
    if not secret:
        raise EvidenceChainBroken(_INCOMPLETE)
    return bytes.fromhex(secret)


def _run_rows(db: sqlite3.Connection, runs: set[str] | None = None,
              settings: set[str] | None = None, secret: bytes | None = None) -> dict[str, str]:
    key = secret if secret is not None else _secret(db)
    result = {}
    owners = json.dumps(sorted(runs)) if runs else None
    for table in ("runs", "run_owners", "run_labels", "run_classes", "settings"):
        keys = settings if table == "settings" else runs
        if keys is not None and not keys:
            continue
        sql = f"SELECT * FROM {table}"
        column = "name" if table == "settings" else "run_id"
        rows = db.execute(sql) if keys is None else db.execute(
            sql + f" WHERE {column} IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(keys)) if table == "settings" else owners,)
        )
        width = 2 if table in ("run_labels", "run_classes") else 1
        for row in rows:
            if table == "settings" and not _run_setting(row[0]):
                continue
            ref = row_tag(key, json.dumps((table, *row[:width])).encode())
            result[ref] = row_tag(key, json.dumps(row).encode())
    return result


def _row_digest(db: sqlite3.Connection, key: str) -> str:
    row = db.execute("SELECT * FROM actions WHERE action_id = ?", (key,)).fetchone()
    questions = db.execute(
        "SELECT p.*, v.* FROM approvals p LEFT JOIN votes v USING (approval_id)"
        " WHERE p.action_id = ? ORDER BY p.n, v.n", (key,),
    ).fetchall()
    return row_tag(_secret(db), json.dumps((row, questions)).encode())


def _action_digest(record: ActionRecord) -> str:
    return record.action_digest if life.erased(record) else record.intent.digest


def _hold_key(hold: str, run: str | None, subject: str | None) -> tuple[str, str, str]:
    if subject is not None:
        return "subject", names.hold_target(subject), hold
    if not run:
        raise ContractViolation("hold: missing run: give the run id")
    return "run", run, hold


def _party_keys(record: ActionRecord) -> Iterator[tuple[str, str, str]]:
    """Extra parties in a write. The subject and resource have their own indexes."""
    if not record.start_sequence or life.erased(record):
        return
    intent = record.intent
    if intent.party_arguments and (record.tier is None or record.tier.has_side_effect):
        extra = {resource_key(v) for v in named_ids(intent, change=True)}
        extra.discard(intent.party or "")
        if intent.resource:
            extra.discard(resource_key(intent.resource))
        for key in extra:
            yield intent.action_id, intent.tenant, key


def _former_keys(record: ActionRecord) -> Iterator[tuple[str, str, str]]:
    for name, (key, _) in record.former_tags.items():
        if key is not None:
            yield key, name, record.intent.action_id


def _index(record: ActionRecord) -> dict[str, Any]:
    """Lookup columns for a new proposal."""
    intent = record.intent
    fields: dict[str, Any] = dict(
        capability=intent.capability, principal_id=intent.principal_id,
        idempotency_key=intent.idempotency_key, subject_tag=record.subject_tag or "",
        resource_tag=record.resource_tag or None, subject_key=intent.party or "",
        action_digest=_action_digest(record),
        amount=str(intent.amount) if record.payment and intent.amount is not None else None,
    )
    if record.party_tag or (record.resource_tag and not intent.party):
        fields["review_scope"] = _rules.review_scope(record, None)
    fields.update(
        subject=intent.subject, currency=intent.currency,
        resource=resource_key(intent.resource) if intent.resource is not None else None,
        principal_key=limit_key(LimitScope.PRINCIPAL, intent.principal_id),
    )
    return fields


def _party_of(record: ActionRecord) -> str:
    """The value of ``_PARTY`` for this record."""
    return record.party_tag or record.subject_tag or ""


def _retries(db: sqlite3.Connection, source: ActionRecord) -> Iterator[ActionRecord]:
    """A retry can use a former name or a new key for the same request."""
    yield source
    intent = source.intent
    keys = [intent.idempotency_key, *(pair[0] for pair in source.former_tags.values())]
    family = [intent.capability, *source.former_tags]
    rows = db.execute(
        "SELECT body FROM actions WHERE n > (SELECT n FROM actions WHERE action_id = ?)"
        f" AND {_LIVE} AND n IN ("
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
    """Keep only families joined by a possible undo. An undo can have its own undo."""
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


def _measured(record: ActionRecord, unit: str) -> ActionRecord:
    value = record.intent.arguments.get(unit)
    if type(value) is not int or value < 0:
        raise ContractViolation(f"{unit}: missing history: wait until the limit window ends")
    return replace(record, quantities={**record.quantities, unit: value})


def _history(
    db: sqlite3.Connection, scope: tuple[str, str], related: set[str],
    check: LimitCheck | None = None, *, source: ActionRecord | None = None,
    since: datetime | None = None,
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
    if check and not check.limit.of:
        query += " AND amount IS NOT NULL AND currency = ?"
        values.append(check.currency)
    unit = check.limit.of if check else None
    for body, in db.execute(query, values):
        record = codec.loads(body, ActionRecord)
        if (unit and unit not in record.quantities and unit in record.intent.arguments
                and since and record.started_at and record.started_at > since):
            record = _measured(record, unit)
        yield record


def _highest(rows: sqlite3.Cursor) -> DataClass:
    return max((DataClass(row[0]) for row in rows), key=lambda c: c.rank, default=DataClass.PUBLIC)


def _where(**filters: Any) -> tuple[str, list[Any]]:
    """A WHERE clause from the filters that are set. Names come from this module only."""
    used = {name: value for name, value in filters.items() if value is not None}
    clause = " AND ".join(f"{name} = ?" for name in used)
    return (f" WHERE {clause}" if clause else ""), list(used.values())


_UNREADABLE: Final = object()


def _text(raw: bytes) -> str:
    try:
        return raw.decode()
    except UnicodeDecodeError:
        raise EvidenceChainBroken("a stored value is not UTF-8") from None


def _plain(text: str) -> dict[str, Any]:
    try:
        value = strict.parse_json(text, "stored payload", number=float)
    except (ConfigurationError, RecursionError):
        value = _UNREADABLE
    if value is _UNREADABLE:
        # Not chained: a JSON error carries the whole text it failed on.
        raise EvidenceChainBroken("a stored payload cannot be read")
    if not isinstance(value, dict):
        raise EvidenceChainBroken("a stored payload is not an object")
    return value


def _checked_event(row: Sequence[Any]) -> EvidenceEvent:
    event = _event(row[:-1])
    if event.event_hash != row[-1]:
        raise EvidenceChainBroken(f"event {event.sequence} was changed after it was written")
    return event


def _event(row: Sequence[Any]) -> EvidenceEvent:
    data = dict(zip(_EVENT_COLUMNS.split(", "), row, strict=True))
    data["payload"] = _plain(data["payload"])
    data["run_rows"] = _plain(data["run_rows"])
    data["action_rows"] = _plain(data["action_rows"])
    return event_from_json(data)


class _Reader(SqlStore):
    """Use the store's own checks without starting another transaction."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def _reading(self) -> nullcontext[sqlite3.Connection]:
        return nullcontext(self.connection)

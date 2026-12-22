"""A durable store in one SQLite file, safe for many threads and processes.

It suits one machine. Many machines sharing one ledger need a server database
behind the same ``Store`` protocol: SQLite's locks do not work over network
file systems.
"""

from __future__ import annotations

import os
import sqlite3
import stat
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from datetime import datetime
from pathlib import Path

from ..errors import ConfigurationError, StoreUnavailable
from ._sql import APPLICATION_ID, SCHEMA_VERSION, SqlStore, utc_now

LOCK_TIMEOUT_SECONDS = 30.0


class SqliteStore(SqlStore):
    """Durable state in the file at ``path``.

    The file is readable by its owner only, because it holds arguments and packets.
    It is not encrypted. Use an encrypted volume where that is required.
    """

    def __init__(self, path: str | Path, *, clock: Callable[[], datetime] = utc_now) -> None:
        if str(path) in ("", ":memory:"):
            raise ConfigurationError("SqliteStore needs a file; use MemoryStore for memory")
        self._path = Path(path).absolute()
        self._inherited: list[sqlite3.Connection] = []
        super().__init__(clock=clock)

    @property
    def durable(self) -> bool:
        """Always ``True``: a commit has reached the disk when a call returns."""
        return True

    @property
    def path(self) -> Path:
        """Where the state is."""
        return self._path

    def _open(self) -> sqlite3.Connection:
        try:
            self._make_private()
            db = sqlite3.connect(
                self._path,
                timeout=LOCK_TIMEOUT_SECONDS,
                isolation_level=None,
                check_same_thread=False,
            )
        except (OSError, sqlite3.Error) as exc:
            raise StoreUnavailable(f"cannot open the store at {self._path}") from exc
        try:
            self._prepare(db)
        except sqlite3.Error as exc:
            db.close()
            raise StoreUnavailable(f"{self._path} is not a usable store") from exc
        except BaseException:
            db.close()
            raise
        return db

    def _make_private(self) -> None:
        """Create the file as 0600, or tighten it. SQLite gives its WAL the same mode.

        An existing file is never opened here. Closing any handle on it would drop
        the locks another store in this process may be holding.
        """
        try:
            os.close(os.open(self._path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
        except FileExistsError:
            if stat.S_IMODE(self._path.stat().st_mode) & 0o077:
                self._path.chmod(0o600)

    def _prepare(self, db: sqlite3.Connection) -> None:
        db.execute("BEGIN IMMEDIATE")
        try:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            application = db.execute("PRAGMA application_id").fetchone()[0]
            tables = db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
            if (version, application, tables) == (0, 0, 0):
                self._create_schema(db)
            elif application != APPLICATION_ID:
                raise ConfigurationError(f"{self._path} belongs to another program")
            elif version != SCHEMA_VERSION:
                raise ConfigurationError(
                    f"{self._path} has schema version {version}; this code needs {SCHEMA_VERSION}"
                )
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        if self._journal(db) != "wal":
            raise StoreUnavailable("this file system does not support write-ahead logging")
        # FULL: a commit survives losing power, not only losing the process.
        db.execute("PRAGMA synchronous = FULL")
        db.execute("PRAGMA foreign_keys = ON")
        # Overwrite deleted rows, or disposal would leave the text in free pages.
        db.execute("PRAGMA secure_delete = ON")

    @staticmethod
    def _journal(db: sqlite3.Connection) -> str:
        """Switch to WAL. SQLite does not always wait for a lock here, so this does."""
        deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
        while True:
            try:
                return str(db.execute("PRAGMA journal_mode = WAL").fetchone()[0])
            except sqlite3.OperationalError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.01)

    def _after_fork(self) -> None:
        # SQLite forbids using, or closing, a connection carried over a fork. Keep it
        # referenced so it is never closed, and open a fresh one with a fresh lock.
        if self._db is not None:
            self._inherited.append(self._db)
            self._lock = threading.RLock()
            self._db = self._open()
        self._pid = os.getpid()

    def _erase_leftovers(self, db: sqlite3.Connection) -> None:
        # The log still holds the old pages until it is folded back and cut. A reader
        # can delay that; the next checkpoint then does it.
        with suppress(sqlite3.Error):
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

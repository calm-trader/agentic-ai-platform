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
import warnings
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, suppress
from datetime import datetime
from pathlib import Path

from ..contracts.store import ChainHead
from ..errors import ConfigurationError, EvidenceChainBroken, StoreUnavailable
from ..evidence.events import MAX_OPEN_STRING
from ._sql import (
    _NOT_CLEAN,
    APPLICATION_ID,
    BACKUP_ID,
    SCHEMA_VERSION,
    SqlStore,
    utc_now,
)

LOCK_TIMEOUT_SECONDS = 30.0


def _version(db: sqlite3.Connection) -> int:
    return int(db.execute("PRAGMA user_version").fetchone()[0])


def _check_form(path: Path, version: int) -> None:
    if version < SCHEMA_VERSION:
        raise ConfigurationError(
            f"{path}: store form {version} is older: with the Causeway that made it, "
            "settle what is open, export the evidence, keep the file and start on a new file"
        )
    if version > SCHEMA_VERSION:
        raise ConfigurationError(f"{path} has schema version {version}: use the matching Causeway")


def _side_file(path: Path, ends: tuple[str, ...]) -> Path | None:
    """A dangling link also occupies the name. Only a missing entry means it is free."""
    for end in ends:
        side = Path(f"{path}{end}")
        try:
            side.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise ConfigurationError(
                f"{side}: cannot check for a side file: check folder permissions"
            ) from exc
        return side
    return None


def _check_destination(destination: Path) -> None:
    if left := _side_file(destination, ("-wal", "-shm", "-journal")):
        raise ConfigurationError(
            f"backup: {left} is left from another store: move it or give a new file name"
        )


def check_log(path: Path, *, for_work: bool = False) -> bool:
    """Refuse a backup that lies beside the log of the store it replaces. Says whether the
    store at ``path`` is a backup that still waits for a person.

    A waiting copy never uses WAL or shared memory. It can have its own rollback
    journal after a crash. Only at restore do we know that a journal is foreign.
    """
    log = _side_file(path, ("-wal", "-shm"))
    in_use = log is not None  # whoever makes a log has taken the mark off before
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)) as db:
            application = int(db.execute("PRAGMA application_id").fetchone()[0])
            waits = application == BACKUP_ID
            version = _version(db)
    except sqlite3.Error:
        return False  # no store, which opening it will say
    # Even closing the last writable handle can fold a log into the file.
    if for_work and application in (APPLICATION_ID, BACKUP_ID):
        if in_use and not waits and version != SCHEMA_VERSION:
            # The last commit by an older writer can be in the log.
            with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as live:
                version = _version(live)
        _check_form(path, version)
    if waits and in_use:
        raise ConfigurationError(
            f"{path}: {log} belongs to the store that was here before: "
            "move the old -wal and -shm files away and keep them"
        )
    return waits


@contextmanager
def open_to_read(path: Path, *, wait: float) -> Iterator[sqlite3.Connection]:
    """The store at ``path``, for everybody who only reads it, under SQLite's own locks. No
    file is left beside it.

    An account without the right to write cannot take a lock when nobody else has the store
    open. It reads without one. If the file changed meanwhile, what was read is worth
    nothing, and this raises ``StoreUnavailable`` whatever the reader made of it.
    """
    path = path.resolve()  # SQLite looks beside the real file and not beside a link to it
    log = Path(f"{path}-wal")
    locked = True
    if check_log(path) or log.exists():
        how = "mode=ro"
    elif os.access(path, os.W_OK) and os.access(path.parent, os.W_OK):
        how = "mode=rw"  # so that the last one out takes the log away again
    else:
        how, locked = "mode=ro&immutable=1", False
    before = path.stat()
    db = sqlite3.connect(
        f"{path.as_uri()}?{how}", uri=True, timeout=wait, isolation_level=None,
        check_same_thread=False,
    )
    try:
        with closing(db):
            db.execute("PRAGMA query_only = ON")
            yield db
    finally:
        after = path.stat()
        if not locked and (log.exists() or (before.st_mtime_ns, before.st_size, before.st_ino) != (
            after.st_mtime_ns, after.st_size, after.st_ino
        )):
            raise StoreUnavailable(
                f"{path} was written while it was read: try again, or use an account that may "
                "write in its folder"
            )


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

    @classmethod
    def back_up(cls, source: str | Path, out: str | Path, *, by: str) -> ChainHead:
        """Copy the store at ``source`` to the new file ``out`` while workers go on. Returns
        where the chain of the original ended.

        Everything is switched off in the copy. Whoever puts it back has lost what happened
        since: the limits would start lower and a repeated payment would look new. So nothing
        acts on it until a person has settled that and turns it on.

        The copy gets its name when it is switched off and checked. A job that was stopped
        leaves ``out.part``, which is no backup. A damaged chain raises
        ``EvidenceChainBroken`` and the copy stays, because it is evidence too.
        """
        path, target = Path(source).resolve(), Path(out).absolute()
        part = target.with_name(target.name + ".part")
        if not path.is_file():
            raise ConfigurationError(f"backup: there is no store at {path}")
        if not 0 < len(by.strip()) <= MAX_OPEN_STRING:
            raise ConfigurationError(
                f"backup: say who makes it, in 1 to {MAX_OPEN_STRING} characters: by='night job'")
        if target.exists():
            raise ConfigurationError(f"backup: {target} exists: give a new file name")
        # Both names must be new. Even the temporary database would use old side files.
        _check_destination(target)
        try:
            os.close(os.open(part, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
        except FileExistsError:
            raise ConfigurationError(
                f"backup: {part} is left from a job that was stopped, or one is running: "
                "delete it if none is"
            ) from None
        except OSError as exc:
            raise ConfigurationError(
                f"backup: {part} cannot be created ({type(exc).__name__})"
            ) from None
        broken: EvidenceChainBroken | None = None
        try:
            # Only after claiming the name do we know the journal is not a running job's.
            _check_destination(part)
            cls._copy(path, part)
            with closing(cls(part)) as store:
                head = store.head()
                store.set_switch("all", off=True, by=by, reason="A backup does not act")
                try:
                    store.verify()
                except EvidenceChainBroken as exc:
                    broken = exc
            with closing(sqlite3.connect(part)) as db:
                db.execute("PRAGMA journal_mode = DELETE")
                db.execute(f"PRAGMA application_id = {BACKUP_ID}")
            _check_destination(target)
            try:
                os.link(part, target)  # unlike a rename, it never replaces a file
            except FileExistsError:
                raise ConfigurationError(f"backup: {target} exists: give a new file name") from None
            except OSError:  # this file system has no links
                part.rename(target)
        finally:
            part.unlink(missing_ok=True)
        if broken is not None:
            raise EvidenceChainBroken(f"copied, and the chain is NOT intact: {broken}")
        return head

    @staticmethod
    def _copy(path: Path, part: Path) -> None:
        """Read the live file without writing to it."""
        try:
            with (
                open_to_read(path, wait=LOCK_TIMEOUT_SECONDS) as live,
                closing(sqlite3.connect(part)) as copy,
            ):
                known = APPLICATION_ID, BACKUP_ID
                if live.execute("PRAGMA application_id").fetchone()[0] not in known:
                    raise ConfigurationError(f"backup: {path} is not a Causeway store")
                _check_form(path, _version(live))
                live.backup(copy)
        except sqlite3.Error as exc:
            raise StoreUnavailable(
                f"backup failed ({type(exc).__name__}): try again. If the store was stopped while "
                "it wrote, start it once first"
            ) from None

    @property
    def durable(self) -> bool:
        """Always ``True``: a commit has reached the disk when a call returns."""
        return True

    @property
    def path(self) -> Path:
        """Where the state is."""
        return self._path

    def alone(self) -> bool:
        """Whether no other connection to the file exists, in any process.

        SQLite leaves the write-ahead log only when nobody else has the file open, idle or
        not, and the operating system lets go for a process that died. So the attempt is the
        question. The log is back before this returns. A reader that is there for a moment
        counts too, and then the answer is ``False``.
        """
        if os.getpid() != self._pid:
            self._after_fork()
        with self._lock:
            db = self._db
            if db is None:
                raise StoreUnavailable("the store is closed")
            if db.execute("PRAGMA application_id").fetchone()[0] == BACKUP_ID:
                return False  # without a log there is no way to ask. Turn "all" on first
            db.execute("PRAGMA busy_timeout = 0")
            try:
                return bool(db.execute("PRAGMA journal_mode = DELETE").fetchone()[0] == "delete")
            except sqlite3.Error:
                return False
            finally:
                db.execute(f"PRAGMA busy_timeout = {int(LOCK_TIMEOUT_SECONDS * 1000)}")
                try:
                    journal = self._journal(db)
                except sqlite3.Error as exc:
                    raise StoreUnavailable(f"the store failed: {type(exc).__name__}") from exc
                if journal != "wal":
                    raise StoreUnavailable("the store could not go back to write-ahead logging")

    def _open(self) -> sqlite3.Connection:
        try:
            check_log(self._path.resolve(), for_work=True)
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
            # A copy that was put back may bring its log along, and SQLite goes on using it.
            for end in ("", "-wal", "-shm", "-journal"):
                part = Path(f"{self._path}{end}")
                with suppress(FileNotFoundError):  # another process may just have closed it
                    if stat.S_IMODE(part.stat().st_mode) & 0o077:
                        part.chmod(0o600)

    def _prepare(self, db: sqlite3.Connection) -> None:
        db.execute("BEGIN IMMEDIATE")
        try:
            version = _version(db)
            application = db.execute("PRAGMA application_id").fetchone()[0]
            tables = db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
            if (version, application, tables) == (0, 0, 0):
                self._create_schema(db)
            elif application not in (APPLICATION_ID, BACKUP_ID):
                raise ConfigurationError(f"{self._path} belongs to another program")
            else:
                _check_form(self._path, version)
            waits = application == BACKUP_ID and not self._released(db)
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        # A log of its own would make somebody else's beside a backup look like one.
        if not waits and self._journal(db) != "wal":
            raise StoreUnavailable("this file system does not support write-ahead logging")
        # FULL: a commit survives losing power, not only losing the process.
        db.execute("PRAGMA synchronous = FULL")
        db.execute("PRAGMA foreign_keys = ON")
        # Overwrite deleted rows, or disposal would leave the text in free pages.
        db.execute("PRAGMA secure_delete = ON")

    @staticmethod
    def _released(db: sqlite3.Connection) -> bool:
        """Take the mark of a backup off if somebody has turned ``all`` on. This is written
        into the file itself, because a store with the mark has no log."""
        if db.execute("SELECT 1 FROM switches WHERE scope = 'all'").fetchone():
            return False
        db.execute(f"PRAGMA application_id = {APPLICATION_ID}")
        return True

    def set_switch(self, scope: str, *, off: bool, by: str, reason: str) -> None:
        """Turn ``scope`` off or on again. A backup in which ``all`` goes on is a store like
        any other from then on."""
        super().set_switch(scope, off=off, by=by, reason=reason)
        with self._transaction() as db:
            if db.execute("PRAGMA application_id").fetchone()[0] != BACKUP_ID:
                return
            released = self._released(db)
        if released:
            with self._lock:
                self._journal(db)

    @staticmethod
    def _journal(db: sqlite3.Connection) -> str:
        """Switch to WAL. SQLite does not always wait for a lock here, so this does."""
        deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
        while True:
            try:
                mode = str(db.execute("PRAGMA journal_mode = WAL").fetchone()[0])
                # A connection joins the log with its first read, and only then can ``alone``
                # of another process see it. An idle server must be seen too.
                db.execute("SELECT count(*) FROM sqlite_master").fetchone()
                return mode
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
            self._db = self._connect()
        self._pid = os.getpid()

    def _erase_leftovers(self, db: sqlite3.Connection) -> None:
        # The main file still holds the old pages until the log is folded back. This waits
        # for readers. If one takes longer, each later write of any process tries again.
        mark = self._setting(db, _NOT_CLEAN)
        if mark is not None and not self._clean(db, mark):
            warnings.warn(
                "disposed, and the old text is still in the file, because something is reading "
                "it; it goes with the first write after that, by any process",
                RuntimeWarning,
                stacklevel=3,
            )

    @staticmethod
    def _fold_log(db: sqlite3.Connection) -> bool:
        """Move the log into the main file and cut it. Says whether that worked."""
        try:
            return bool(db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0)
        except sqlite3.Error:
            return False

    def _clean(self, db: sqlite3.Connection, mark: str) -> bool:
        """Fold the log, and take away the mark that asked for it. Says whether that worked."""
        if not self._fold_log(db):
            return False
        # Another process may be writing. Its own write then does this again.
        with suppress(StoreUnavailable), super()._transaction():
            db.execute("DELETE FROM settings WHERE name = ? AND value = ?", (_NOT_CLEAN, mark))
        return True

    @contextmanager
    def _transaction(self, mode: str = "IMMEDIATE") -> Iterator[sqlite3.Connection]:
        with super()._transaction(mode) as db:
            yield db
            mark = self._setting(db, _NOT_CLEAN) if mode == "IMMEDIATE" else None
        if mark is not None:
            with self._lock:
                if self._db is not None and not self._db.in_transaction:
                    self._db.execute("PRAGMA busy_timeout = 0")
                    try:
                        self._clean(self._db, mark)
                    finally:
                        wait = int(LOCK_TIMEOUT_SECONDS * 1000)
                        self._db.execute(f"PRAGMA busy_timeout = {wait}")

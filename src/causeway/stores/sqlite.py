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
import weakref
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, closing, contextmanager, suppress
from datetime import datetime
from pathlib import Path

from ..contracts.store import ChainHead
from ..errors import ConfigurationError, EvidenceChainBroken, StoreUnavailable
from ..evidence.events import MAX_OPEN_STRING
from ..publish import publish
from ._sql import (
    _KNOWN,
    _NOT_CLEAN,
    APPLICATION_ID,
    BACKUP_ID,
    SCHEMA_VERSION,
    SqlStore,
    _backup,
    store_failure,
    utc_now,
)

LOCK_TIMEOUT_SECONDS = 30.0


def _mark_backup(db: sqlite3.Connection, stopped: bool) -> None:
    db.execute(f"PRAGMA application_id = {BACKUP_ID if stopped else APPLICATION_ID}")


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


def _check_claim(path: Path) -> None:
    if claim := _side_file(path, (".part",)):
        raise ConfigurationError(
            f"{path}: unfinished backup: check {claim} and its private copy before use"
        )


def _starting(path: Path) -> bool:
    """Only a private file that started empty can need its first schema."""
    info = path.stat()
    if info.st_mode & 0o077:
        return False
    try:
        with Path(f"{path}-journal").open("rb") as journal:
            header = journal.read(28)
    except FileNotFoundError:
        header = b""
    if not header:
        # A peer may just have rolled the file back to zero.
        return not info.st_size or not path.stat().st_size
    # SQLite rollback journal header: original page count, sector and page sizes.
    # The magic is zero until sync. A cleared PERSIST header has no sizes either.
    return (header[:8] in (bytes(8), bytes.fromhex("d9d505f920a163d7"))
            and header[16:20] == bytes(4) and any(header[20:28]))


class _Header:
    def __init__(self, path: Path) -> None:
        self.file = path.open("rb", buffering=0)
        weakref.finalize(self, self.file.close)

    def application(self) -> int:
        # SQLite file header, application_id: four big-endian bytes at offset 68.
        with _header_lock:
            self.file.seek(68)
            return int.from_bytes(self.file.read(4), "big")


_header_lock = threading.Lock()
_headers: weakref.WeakValueDictionary[tuple[int, int], _Header] = weakref.WeakValueDictionary()


def _header(path: Path) -> _Header:
    # On POSIX, closing *any* descriptor drops this process's SQLite locks on the
    # inode. Share the descriptor, never the bytes, until the last connection closes.
    info = path.stat()
    key = info.st_dev, info.st_ino
    with _header_lock:
        shared = _headers.get(key)
        if shared is None:
            shared = _headers[key] = _Header(path)
        return shared


def has_store_mark(path: Path) -> bool:
    """Recognise a store supplied instead of an export without opening another descriptor."""
    return _header(path).application() in (APPLICATION_ID, BACKUP_ID)


def check_log(path: Path, header: _Header | None = None, *, for_work: bool = False) -> bool | None:
    """Refuse a backup that lies beside the log of the store it replaces. Says whether the
    store is a waiting backup. None means creation may still be in progress.

    A waiting copy never uses WAL or shared memory. It can have its own rollback
    journal after a crash. Only at restore do we know that a journal is foreign.
    """
    _check_claim(path)
    log = _side_file(path, ("-wal", "-shm"))
    in_use = log is not None  # whoever makes a log has taken the mark off before
    # During creation even a nonempty file can contain uncommitted pages.
    # Let SQLite wait for the writer or roll back its journal before reading.
    if not in_use and _starting(path):
        return None
    if not path.stat().st_size:
        _check_destination(path)
        raise ConfigurationError(f"{path}: empty file: choose an existing Causeway store")
    # Only the mark must be read before SQLite can see a possibly foreign log.
    application = (header or _header(path)).application()
    if application not in (APPLICATION_ID, BACKUP_ID):
        raise ConfigurationError(f"{path} belongs to another program: choose a Causeway store")
    waits = application == BACKUP_ID
    if waits and in_use:
        raise ConfigurationError(
            f"{path}: {log} belongs to the store that was here before: "
            "move the old -wal and -shm files away and keep them"
        )
    # Closing the last writable handle can fold an older store's log into its file.
    # Without a log, _prepare checks the form under lock after journal recovery.
    if for_work and in_use:
        with closing(sqlite3.connect(
            f"{path.as_uri()}?mode=ro", uri=True, timeout=LOCK_TIMEOUT_SECONDS,
        )) as reader:
            _check_form(path, _version(reader))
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
    header = _header(path)
    if check_log(path, header) is not False or log.exists():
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


# Waiting backup handles have not joined the WAL yet. Include them in the
# local connection count even before their first read after activation.
_waiting: weakref.WeakSet[SqliteStore] = weakref.WeakSet()
_waiting_lock = threading.Lock()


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
        self._header: _Header | None = None
        super().__init__(clock=clock)

    @staticmethod
    def open_existing(path: str | Path, *, writable: bool = False) -> SqlStore:
        """Check the file actually opened. Never create a missing store."""
        return _Existing(Path(path)) if writable else _StoreToCheck(Path(path))

    @classmethod
    def back_up(cls, source: str | Path, out: str | Path, *, by: str) -> ChainHead:
        """Copy the store at ``source`` to the new file ``out`` while workers go on. Returns
        where the chain of the original ended.

        Everything is switched off in the copy. Whoever puts it back has lost what happened
        since: the limits would start lower and a repeated payment would look new. So nothing
        acts on it until a person has settled that and turns it on.

        A stopped job leaves ``out.part`` naming the private copy. Without hard links,
        ``out`` can also be incomplete. A damaged chain raises
        ``EvidenceChainBroken`` and the copy stays, because it is evidence too.
        """
        path, target = Path(source).absolute(), Path(out).absolute()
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
            fd = os.open(part, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            claim = os.fdopen(fd, "wb")
            owned = os.fstat(claim.fileno())
        except FileExistsError:
            raise ConfigurationError(
                f"backup: {part} is left from a job that was stopped, or one is running: "
                "when stopped, check the private path in the claim and set both copies aside"
            ) from None
        except OSError as exc:
            raise ConfigurationError(
                f"backup: {part} cannot be created ({type(exc).__name__})"
            ) from None
        broken: EvidenceChainBroken | None = None
        head: ChainHead

        def build(private: Path) -> None:
            nonlocal broken, head
            if not os.path.samestat(owned, part.lstat()):
                raise ConfigurationError(f"{part}: claim changed: retry with a new name")
            claim.write(bytes(private))
            claim.flush()
            os.fsync(claim.fileno())
            Path(f"{private}.part").touch(mode=0o600)
            private.touch(mode=0o600, exist_ok=False)
            cls._copy(path, private)
            with closing(_Building(private)) as store:
                head = store.head()
                store.set_switch("all", off=True, by=by, reason="A backup does not act")
                try:
                    store.verify()
                except EvidenceChainBroken as exc:
                    broken = exc
            with closing(sqlite3.connect(private)) as db:
                db.execute("PRAGMA journal_mode = DELETE")
                _mark_backup(db, True)
            _check_destination(target)

        try:
            # The .part claim also excludes a job running an earlier release.
            _check_destination(part)
            publish(target, build, kind="file")
        except FileExistsError:
            raise ConfigurationError(f"backup: {target} exists: give a new file name") from None
        except OSError as exc:
            raise ConfigurationError(
                f"backup: cannot publish {target}: check the destination and exclusive links"
            ) from exc
        finally:
            claim.close()
            with suppress(FileNotFoundError):
                if os.path.samestat(owned, part.lstat()):
                    part.unlink()
        if broken is not None:
            raise EvidenceChainBroken(f"copied, and the chain is NOT intact: {broken}")
        return head

    @staticmethod
    def _copy(path: Path, part: Path) -> None:
        """Read the live file without writing to it."""
        try:
            _identity(path)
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
        """Check for peers on the log and idle backup handles in this process.

        After activating a backup, a waiting handle in another process is invisible
        until it joins the log. Close all such handles before relying on this check.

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
            if _backup(db):
                return False  # without a log there is no way to ask. Turn "all" on first
            with _waiting_lock:
                if any(other is not self and other._db is not None
                       and other.path.resolve() == self.path.resolve() for other in _waiting):
                    return False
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
                    raise store_failure(exc) from exc
                if journal != "wal":
                    raise StoreUnavailable("the store could not go back to write-ahead logging")

    _create = True

    def close(self) -> None:
        super().close()
        self._header = None

    def _open(self) -> sqlite3.Connection:
        try:
            fresh = None
            if self._create and not os.path.lexists(self._path):
                _check_claim(self._path)
                try:
                    _check_destination(self._path)
                except ConfigurationError:
                    # A peer may have created both the store and its log.
                    if not os.path.lexists(self._path):
                        raise
                else:
                    with suppress(FileExistsError):
                        fd = os.open(self._path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
                        try:
                            fresh = os.fstat(fd)
                        finally:
                            os.close(fd)
            if self._path.is_symlink():
                check_log(self._path.resolve(), for_work=True)
            before = _identity(self._path)
            self._header = _header(self._path)
            self._starting = check_log(self._path, self._header, for_work=True) is None
            db = sqlite3.connect(
                f"{self._path.as_uri()}?mode=rw", uri=True, timeout=LOCK_TIMEOUT_SECONDS,
                isolation_level=None, check_same_thread=False,
            )
        except (OSError, sqlite3.Error) as exc:
            raise store_failure(exc, str(self._path)) from exc
        try:
            self._before = fresh or before
            self._prepare(db)
            return db
        except sqlite3.Error as exc:
            db.close()
            raise store_failure(exc, str(self._path)) from exc
        except BaseException:
            db.close()
            raise

    def _prepare(self, db: sqlite3.Connection) -> None:
        before = self._before
        db.execute("BEGIN EXCLUSIVE" if self._starting else "BEGIN IMMEDIATE")
        try:
            current = _identity(self._path)
            if not os.path.samestat(before, current):
                raise ConfigurationError(f"{self._path}: store changed: check the path again")
            if self._create and self._starting and not current.st_size:
                _check_claim(self._path)
                self._create_schema(db)
            _validate(db, self._path)
            waits = _backup(db)
            if waits and not db.execute("SELECT 1 FROM switches WHERE scope = 'all'").fetchone():
                raise ConfigurationError(f"{self._path}: backup missing stop: restore another copy")
            if self._create:
                for end in ("", "-wal", "-shm", "-journal"):
                    part = Path(f"{self._path}{end}")
                    with suppress(FileNotFoundError):
                        if stat.S_IMODE(part.lstat().st_mode) & 0o077:
                            part.chmod(0o600, follow_symlinks=False)
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        # A log of its own would make somebody else's beside a backup look like one.
        if waits:
            with _waiting_lock:
                _waiting.add(self)
        elif self._journal(db) != "wal":
            raise StoreUnavailable("this file system does not support write-ahead logging")
        # FULL: a commit survives losing power, not only losing the process.
        db.execute("PRAGMA synchronous = FULL")
        db.execute("PRAGMA foreign_keys = ON")
        # Overwrite deleted rows, or disposal would leave the text in free pages.
        db.execute("PRAGMA secure_delete = ON")

    def set_switch(self, scope: str, *, off: bool, by: str, reason: str) -> None:
        super().set_switch(scope, off=off, by=by, reason=reason)
        if scope == "all" and not off and self in _waiting:
            with self._lock:
                if self._db is not None:
                    self._journal(self._db)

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
        if mark and not self._clean(db, mark):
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
            if self._setting(db, _NOT_CLEAN) == mark:
                db.execute("UPDATE disposals SET pending=0 WHERE pending=1")
                self._set(db, _NOT_CLEAN, "")
        return True

    @contextmanager
    def _transaction(self, mode: str = "IMMEDIATE") -> Iterator[sqlite3.Connection]:
        with super()._transaction(mode) as db:
            yield db
            mark = self._setting(db, _NOT_CLEAN) if mode == "IMMEDIATE" else None
        if mark:
            with self._lock:
                if self._db is not None and not self._db.in_transaction:
                    self._db.execute("PRAGMA busy_timeout = 0")
                    try:
                        self._clean(self._db, mark)
                    finally:
                        wait = int(LOCK_TIMEOUT_SECONDS * 1000)
                        self._db.execute(f"PRAGMA busy_timeout = {wait}")


def _identity(path: Path) -> os.stat_result:
    """SQLite also opens its journals. None may point to another file."""
    try:
        original = path.lstat()
    except FileNotFoundError as exc:
        _check_claim(path)
        raise ConfigurationError(f"there is no store at {path}") from exc
    for end in ("", "-wal", "-shm", "-journal"):
        part = Path(f"{path}{end}")
        try:
            entry = part.lstat() if end else original
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
            raise ConfigurationError(f"{part}: linked or not a file: name the original store")
    return original


def _validate(db: sqlite3.Connection, path: Path) -> None:
    if db.execute("PRAGMA application_id").fetchone()[0] not in (APPLICATION_ID, BACKUP_ID):
        raise ConfigurationError(f"{path} is not a store of this version of Causeway, or is empty")
    _check_form(path, _version(db))
    definition = db.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'actions'"
    ).fetchone()
    if (not definition or _KNOWN not in definition[0] or "binding" not in definition[0]
            or not db.execute("SELECT 1 FROM pragma_table_info('events') "
                              "WHERE name = 'run_rows'").fetchone()):
        raise ConfigurationError(
            f"{path}: action table differs: export with the original build and start a new file"
        )


class _StoreToCheck(SqlStore):
    """An existing store, opened for reading only. Anything else is refused."""

    def __init__(self, path: Path) -> None:
        self._path = path.absolute()
        self._identity = _identity(self._path)
        super().__init__()

    @property
    def durable(self) -> bool:
        """Always ``True``: it is a file."""
        return True

    def _open(self) -> sqlite3.Connection:
        reading = open_to_read(self._path, wait=LOCK_TIMEOUT_SECONDS)
        try:
            db = reading.__enter__()
            self._unchanged()
            _validate(db, self._path)
        except sqlite3.Error as exc:
            reading.__exit__(None, None, None)
            hint = ": it was stopped while it wrote. Start it once first" if (
                self._path.with_name(self._path.name + "-journal").exists()) else ""
            raise ConfigurationError(
                f"{self._path} cannot be read as a store: {exc}{hint}"
            ) from exc
        except BaseException:
            reading.__exit__(None, None, None)
            raise
        self._opened: AbstractContextManager[sqlite3.Connection] | None = reading
        return db

    def _unchanged(self) -> None:
        if not os.path.samestat(self._identity, _identity(self._path)):
            raise ConfigurationError(f"{self._path}: store changed: check the path and try again")

    def close(self) -> None:
        """Raises if the file changed while it was read without a lock. That comes after
        whatever the reader concluded, and replaces it."""
        super().close()
        reading, self._opened = self._opened, None
        if reading is not None:
            reading.__exit__(None, None, None)
            self._unchanged()

    def _after_fork(self) -> None:
        raise ConfigurationError("a store that is being checked is not shared between processes")


class _Existing(SqliteStore):
    """Open and check the writable handle itself. Never create or chmod a file."""

    _create = False


class _Building(SqliteStore):
    """Only the backup writer can open the private file before the stop is in place."""

    def _open(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path, isolation_level=None)

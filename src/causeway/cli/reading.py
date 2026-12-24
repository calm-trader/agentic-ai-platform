"""Opening a store to look at it, and changing nothing.

``SqliteStore`` makes what is missing: the file, its tables, its mode. That is right for
a service and wrong for evidence. An empty file would become a sound, empty chain.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ..stores import SqliteStore
from ..stores._sql import APPLICATION_ID, SCHEMA_VERSION, SqlStore
from .loading import CannotRun

_WAIT_SECONDS = 30.0


class StoreToCheck(SqlStore):
    """An existing store, opened for reading only. Anything else is refused."""

    def __init__(self, path: Path) -> None:
        if not path.is_file():
            raise CannotRun(f"there is no store at {path}")
        # The log lies beside the file itself, and not beside a link to it.
        self._path = path.resolve()
        super().__init__()

    @property
    def durable(self) -> bool:
        """Always ``True``: it is a file."""
        return True

    def _open(self) -> sqlite3.Connection:
        # Whoever has the store open keeps a log beside it. With no log nobody writes, and
        # "immutable" then leaves no files of its own and works on a read-only disk.
        in_use = self._path.with_name(self._path.name + "-wal").exists()
        address = f"{self._path.as_uri()}?mode=ro" + ("" if in_use else "&immutable=1")
        try:
            db = sqlite3.connect(
                address,
                uri=True,
                timeout=_WAIT_SECONDS,
                isolation_level=None,
                check_same_thread=False,
            )
        except sqlite3.Error as exc:
            raise CannotRun(f"{self._path} cannot be opened for reading: {exc}") from exc
        try:
            found = [
                db.execute(f"PRAGMA {name}").fetchone()[0]
                for name in ("application_id", "user_version")
            ]
        except sqlite3.Error as exc:
            db.close()
            raise CannotRun(f"{self._path} cannot be read as a store: {exc}") from exc
        if found != [APPLICATION_ID, SCHEMA_VERSION]:
            db.close()
            raise CannotRun(f"{self._path} is not a store of this version of Causeway, or is empty")
        return db

    def _after_fork(self) -> None:
        raise CannotRun("a store that is being checked is not shared between processes")


def existing_store(path: Path) -> SqliteStore:
    """A store to write to that is there already. A wrong path must not become a new one."""
    StoreToCheck(path).close()
    return SqliteStore(path)

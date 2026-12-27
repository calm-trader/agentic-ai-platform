"""Opening a store to look at it, and changing nothing.

``SqliteStore`` makes what is missing: the file, its tables, its mode. That is right for
a service and wrong for evidence. An empty file would become a sound, empty chain.
"""

from __future__ import annotations

import sqlite3
from contextlib import AbstractContextManager
from pathlib import Path

from ..stores import SqliteStore
from ..stores._sql import APPLICATION_ID, BACKUP_ID, SqlStore
from ..stores.sqlite import _check_form, open_to_read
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

    def other_builds(self, build: str) -> int:
        with self._reading() as db:
            return self._other_builds(db, build)

    def _open(self) -> sqlite3.Connection:
        reading = open_to_read(self._path, wait=_WAIT_SECONDS)
        try:
            db = reading.__enter__()
            found = [
                db.execute(f"PRAGMA {name}").fetchone()[0]
                for name in ("application_id", "user_version")
            ]
        except sqlite3.Error as exc:
            reading.__exit__(None, None, None)
            hint = ": it was stopped while it wrote. Start it once first" if (
                self._path.with_name(self._path.name + "-journal").exists()) else ""
            raise CannotRun(f"{self._path} cannot be read as a store: {exc}{hint}") from exc
        try:
            if found[0] not in (APPLICATION_ID, BACKUP_ID):
                raise CannotRun(f"{self._path} is not a store of this version of Causeway, "
                                "or is empty")
            if found[1] not in (7, 8, 9):
                _check_form(self._path, found[1])
        except BaseException:
            reading.__exit__(None, None, None)
            raise
        self._opened: AbstractContextManager[sqlite3.Connection] | None = reading
        return db

    def close(self) -> None:
        """Raises if the file changed while it was read without a lock. That comes after
        whatever the reader concluded, and replaces it."""
        super().close()
        reading, self._opened = self._opened, None
        if reading is not None:
            reading.__exit__(None, None, None)

    def _after_fork(self) -> None:
        raise CannotRun("a store that is being checked is not shared between processes")


def existing_store(path: Path) -> SqliteStore:
    """A store to write to that is there already. A wrong path must not become a new one."""
    StoreToCheck(path).close()
    return SqliteStore(path)

"""A store that lives and dies with the process. For tests and the local sandbox."""

from __future__ import annotations

import sqlite3

from ..errors import StoreUnavailable
from ._sql import SqlStore


class MemoryStore(SqlStore):
    """The same store as ``SqliteStore``, in a private in-memory database.

    A production profile refuses it: ``durable`` is ``False``.
    """

    @property
    def durable(self) -> bool:
        """Always ``False``: a restart forgets everything, including spent nonces."""
        return False

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
        db.execute("PRAGMA foreign_keys = ON")
        self._create_schema(db)
        return db

    def _after_fork(self) -> None:
        # The child has its own copy, so parent and child could each spend the same
        # approval. Refusing is the only honest answer.
        raise StoreUnavailable("a memory store cannot be used after a fork; use SqliteStore")

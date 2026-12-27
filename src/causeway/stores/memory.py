"""A store that lives and dies with the process. For tests and the local sandbox."""

from __future__ import annotations

import sqlite3
import weakref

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

    def alone(self) -> bool:
        """Always ``True``: nobody else can open it. Other users of this object share it."""
        return True

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
        db.execute("PRAGMA foreign_keys = ON")
        self._create_schema(db)
        # Nobody closes a store that a sandbox made by default. It holds no file, so it can
        # go with the object. A SqliteStore cannot: whoever opens one closes it.
        weakref.finalize(self, db.close)
        return db

    def _after_fork(self) -> None:
        # The child has its own copy, so parent and child could each spend the same
        # approval. Refusing is the only honest answer.
        raise StoreUnavailable("a memory store cannot be used after a fork; use SqliteStore")

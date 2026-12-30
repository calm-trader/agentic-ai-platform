"""Open only an existing store. The store checks the actual handle and form."""

from pathlib import Path

from ..stores import SqliteStore
from ..stores._sql import SqlStore


def StoreToCheck(path: Path) -> SqlStore:
    """Open for inspection without changing the file."""
    return SqliteStore.open_existing(path)


def existing_store(path: Path) -> SqlStore:
    """Open for a recorded read or settlement."""
    return SqliteStore.open_existing(path, writable=True)

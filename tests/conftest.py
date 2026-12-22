"""Shared fixtures.

Every test builds a real platform. What a test makes fail is a system around the guard,
never the guard, the policy engine or the evidence chain. Nothing here runs unless a test
asks for it by name.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from guard_kit import Desk, WatchedMemory, WatchedSqlite


@pytest.fixture(params=["memory", "sqlite"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Any]:
    """Each kind of store in turn. A test that uses this runs over both."""
    made = WatchedMemory() if request.param == "memory" else WatchedSqlite(tmp_path / "s.db")
    with made:
        yield made


@pytest.fixture
def desk(store: Any) -> Desk:
    """The tool library of ``guard_kit``, over each store."""
    return Desk(store)

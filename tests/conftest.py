"""Shared fixtures.

Every test builds a real platform. What a test makes fail is a system around the guard,
never the guard, the policy engine or the evidence chain. Nothing here runs unless a test
asks for it by name.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from causeway.lint import declarations
from guard_kit import Desk, WatchedMemory, WatchedSqlite


@pytest.fixture(autouse=True)
def _before_the_apps_are_due(monkeypatch: pytest.MonkeyPatch) -> None:
    """The sample apps carry a review date. The linter reports it when it passes, which is
    right for an app and wrong for a test suite, so the linter's day is held still."""
    monkeypatch.setattr(declarations, "current_day", lambda: date(2026, 6, 1))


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

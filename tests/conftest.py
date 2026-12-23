"""Shared fixtures.

Every test builds a real platform. What a test makes fail is a system around the guard,
never the guard, the policy engine or the evidence chain. Nothing here runs unless a test
asks for it by name.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from causeway.contracts.identity import Principal
from causeway.lint import declarations
from causeway.stores import SqliteStore
from guard_kit import Desk, WatchedMemory, WatchedSqlite


@pytest.fixture(autouse=True)
def _before_the_apps_are_due(monkeypatch: pytest.MonkeyPatch) -> None:
    """The sample apps carry a review date. The linter reports it when it passes, which is
    right for an app and wrong for a test suite, so the linter's day is held still."""
    monkeypatch.setattr(declarations, "current_day", lambda: date(2026, 6, 1))


@pytest.fixture(autouse=True)
def _the_staff_signed_in_just_now() -> None:
    """The sample apps' people sign in when the module is imported. A sign-in counts for five
    minutes, and on a slow machine the suite takes longer."""
    for name, module in list(sys.modules.items()):
        if name.startswith("apps.") and name.endswith(".app"):
            for value in vars(module).values():
                if isinstance(value, Principal) and value.authenticated_at is not None:
                    object.__setattr__(value, "authenticated_at", datetime.now(UTC))


@pytest.fixture(params=["memory", "sqlite"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Any]:
    """Each kind of store in turn. A test that uses this runs over both."""
    made = WatchedMemory() if request.param == "memory" else WatchedSqlite(tmp_path / "s.db")
    with made:
        yield made


@pytest.fixture
def open_store() -> Iterator[Callable[[Path], SqliteStore]]:
    """Opens store files, as a new process would, and closes them all when the test ends."""
    with ExitStack() as stack:
        yield lambda path: stack.enter_context(SqliteStore(path))


@pytest.fixture
def desk(store: Any) -> Desk:
    """The tool library of ``guard_kit``, over each store."""
    return Desk(store)

"""Pytest writes complete node ids and the outcome of each phase to a private report."""

import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest

_fixture_errors: list[BaseException] = []
_reports: list[tuple[str, str, str, str]] = []


def pytest_addoption(parser: Any) -> None:
    parser.addoption("--proof-report")


def pytest_deselected(items: list[Any]) -> None:
    for item in items:
        _reports.append((item.nodeid, "collection", "deselected", ""))


@pytest.hookimpl(wrapper=True)
def pytest_fixture_setup() -> Generator[Any, Any, Any]:
    # A test can request a fixture during its call. Remember the actual exception
    # so a test that catches it can still make an assertion of its own.
    try:
        return (yield)
    except BaseException as error:
        _fixture_errors.append(error)
        raise


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(call: Any) -> Generator[Any, Any, Any]:
    report: Any = yield
    outcome = "skipped" if hasattr(report, "wasxfail") else report.outcome
    reason = str(report.longrepr) if outcome == "skipped" else ""
    if outcome == "failed" and report.when == "call":
        error = call.excinfo.value if call.excinfo else None
        # Removing a guard can make Causeway refuse valid work.
        refusal = getattr(sys.modules.get("causeway.errors"), "CausewayError", ())
        if any(error is fault for fault in _fixture_errors):
            outcome = "fixture failed during call"
        elif not isinstance(error, (AssertionError, pytest.fail.Exception, refusal)):
            outcome = f"unexpected {type(error).__name__}: repair the test or replacement"
    _reports.append((report.nodeid, report.when, outcome, reason))
    return report


_inventory: list[str] = []


def pytest_itemcollected(item: Any) -> None:
    # Record before even a tryfirst collection wrapper can remove a test.
    _inventory.append(item.nodeid)


def _collected(session: Any) -> list[str]:
    return _inventory


def pytest_sessionfinish(session: Any) -> None:
    path = Path(session.config.getoption("--proof-report"))
    collected = _collected(session) if session.config.option.collectonly else [
        item.nodeid for item in session.items
    ]
    path.write_text(json.dumps([collected, _reports]), encoding="utf-8")

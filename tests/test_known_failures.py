"""The list of reported failures says only what it can show."""

from __future__ import annotations

import re
import tomllib
from datetime import date
from importlib.resources import files
from typing import Any

import pytest

CASES: list[dict[str, Any]] = tomllib.loads(
    files("causeway.failures").joinpath("cases.toml").read_text(encoding="utf-8")
)["case"]
KEYS = {
    "id", "title", "party", "date", "source", "source_status", "kind", "what", "invariant",
    "checks", "after", "class",
}
KINDS = {
    "court or tribunal", "regulator", "parliamentary committee", "company's own report",
    "security research", "news", "user report",
}


def test_every_failure_has_its_own_number_and_none_is_left_out() -> None:
    assert [case["id"] for case in CASES] == [f"KF-{n:02}" for n in range(1, len(CASES) + 1)]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_an_entry_is_whole(case: dict[str, Any]) -> None:
    assert set(case) == KEYS and case["kind"] in KINDS
    assert case["source"].startswith("https://")
    assert case["source_status"] in {"opened", "second source opened", "not opened"}
    assert re.fullmatch(r"\d{4}-\d\d(-\d\d)?", case["date"])
    date.fromisoformat((case["date"] + "-01")[:10])
    assert case["class"] in {"stopped", "in part", "not reached"}
    assert len(case["what"].split()) <= 40 and case["what"].endswith(".")
    assert all(re.fullmatch(r"KC-(0[1-9]|1\d|20)", name) for name in case["checks"])
    assert all(re.fullmatch(r"V([1-9]|10)", name) for name in case["invariant"])


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_the_title_names_nobody(case: dict[str, Any]) -> None:
    """A title is about what happened. Who it happened to is in the source."""
    names = [word for word in re.findall(r"[A-Z][\w-]+", case["party"]) if len(word) > 3]
    ordinary = {"City", "Police", "Lawyers", "High", "Court", "Agent", "Chat", "Code", "Group"}
    assert not [name for name in names if name not in ordinary and name in case["title"]]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_a_case_that_is_stopped_names_the_rule_and_the_check(case: dict[str, Any]) -> None:
    if case["class"] != "not reached":
        assert case["invariant"] and case["checks"]
        assert re.search(r"S[123]|KF-\d\d", case["after"])

"""Each script finds the fault planted for it, and stays quiet on the clean twin."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest

from skills_support import (
    HAS_CONFORMANCE,
    KEY,
    ROOT,
    Answer,
    build,
    capability,
    falsify,
    gate,
    intake,
    policy,
    replay,
)

NEEDS_SUITE = ("causeway-falsify", "causeway-release-gate")
"""Skills that can only pass when the conformance suite ran."""


def _incident(folder: Path) -> Answer:
    action = re.search(r"act_\w+", (folder / "TASK.md").read_text())
    assert action is not None
    return replay(folder, "--store", "evidence.db", "--action", action[0])


RUN: dict[str, Callable[[Path], Answer]] = {
    "causeway-design-intake": lambda f: intake(f, "--app", "claims_desk.app:build"),
    "causeway-capability-review": lambda f: capability(f, "claim.pay", "--probe"),
    "causeway-policy-review": lambda f: policy(f, "--old", "policy.previous.json"),
    "causeway-falsify": falsify,
    "causeway-release-gate": lambda f: gate(
        f,
        "--results",
        "release/results",
        "--signoffs",
        "release/signoffs.json",
        "--production",
        "claims_desk.production:desk",
        "--framework-tests",
        str(ROOT),
    ),
    "causeway-incident-replay": _incident,
}
CASES = [(skill, case) for skill, cases in KEY.items() for case in cases]
CAUGHT = [(s, c) for s, c in CASES if KEY[s][c].get("caught_by")]
QUIET = [(s, c) for s, c in CASES if not KEY[s][c].get("caught_by")]


@pytest.fixture(autouse=True)
def _same_pytest_options(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The checks start pytest themselves. It has to run the way this run does."""
    if request.config.getoption("noconftest"):
        monkeypatch.setenv("PYTEST_ADDOPTS", "--noconftest")


@pytest.mark.parametrize(("skill", "case"), CAUGHT)
def test_the_script_catches_the_planted_fault(skill: str, case: str, tmp_path: Path) -> None:
    answer = RUN[skill](build(skill, case, tmp_path))
    assert answer.code == 1, answer.err
    assert KEY[skill][case]["caught_by"] in answer.blocking
    if HAS_CONFORMANCE or skill not in NEEDS_SUITE:
        # One fault, one kind of finding. The probe confirms what the reading found.
        assert answer.blocking <= {KEY[skill][case]["caught_by"], "CONFIRMS-NOTHING"}


@pytest.mark.parametrize(("skill", "case"), QUIET)
def test_the_script_is_quiet_when_it_sees_nothing(skill: str, case: str, tmp_path: Path) -> None:
    """The clean twins, and the faults that only a reader can find."""
    answer = RUN[skill](build(skill, case, tmp_path))
    if skill in NEEDS_SUITE and not HAS_CONFORMANCE:
        assert answer.code == 1
        assert answer.blocking <= {"NOT-RUN", "CONFORMANCE", "STAGE"}
        return
    assert answer.code == 0, answer.out + answer.err
    assert answer.result["findings"] == []

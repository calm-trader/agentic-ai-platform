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
        "--proof",
        "release.json",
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
    if skill == "causeway-release-gate":
        assert answer.result["scope"] == "declarations and guard, handlers not run"
        assert not {"DEPLOYMENT", "PROOF"} & answer.blocking, answer.out
    code = 2 if KEY[skill][case]["caught_by"] == "NOT-RUN" else 1
    assert answer.code == code, answer.err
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
    if skill == "causeway-release-gate":
        assert answer.result["scope"] == "declarations and guard, handlers not run"
        assert not {"DEPLOYMENT", "PROOF"} & answer.blocking, answer.out
    assert answer.code == 0, answer.out + answer.err
    assert answer.result["findings"] == []


def test_the_claims_desk_can_confirm_payment() -> None:
    """Simulation has no receipt. Exercise the statement on the same invented claim."""
    from skills.evals.base.claims_desk.app import build as claims
    from skills.evals.base.claims_desk.app import officer, supervisor

    from causeway.contracts.delegation import Constraints
    from causeway.contracts.human import DecisionOutcome
    from causeway.contracts.identity import WorkloadIdentity
    from causeway.errors import ApprovalRequired
    from causeway.sdk import Platform

    with Platform.build(claims()) as platform:
        workload = WorkloadIdentity("claims-desk", "1", "test")
        run = platform.begin(
            principal=officer(), workload=workload,
            purpose="claims_handling", subject="PH-1001",
            capabilities=frozenset({"claim.pay", "say.paid"}),
            constraints=Constraints(resources=frozenset({"CL-900001"})),
        )
        order = {"claim_id": "CL-900001", "claimant_id": "PH-1001", "amount": "120"}
        with pytest.raises(ApprovalRequired) as wait:
            run.act("claim.pay", order, key="pay")
        item = platform.approvals.look(
            wait.value.approval_id, reader=supervisor(), reason="to decide it"
        )
        platform.approvals.vote(
            approval_id=item.approval_id, approver=supervisor(), outcome=DecisionOutcome.APPROVED,
            packet_digest=item.packet_digest, now=platform.clock(),
        )
        paid = run.act("claim.pay", order, key="pay")
        assert run.say("paid", action=paid.action_id).text == "We paid 120 USD."


def _saved_office(tmp_path: Path) -> Path:
    from decimal import Decimal

    from skills.evals.base.claims_desk.office import Office

    file = tmp_path / "office.json"
    office = Office(file=file)
    office.consents.clear()
    office.claims["CL-900001"].status = "open"
    office.pay("p", "CL-900003", Decimal(2))
    return file


def test_whole_office(tmp_path: Path) -> None:
    from skills.evals.base.claims_desk.office import Office

    office = Office.load(_saved_office(tmp_path))
    assert not office.consents and office.claims["CL-900001"].status == "open"
    assert office.payments["p"]["amount"] == "2"


def test_stale_writer(tmp_path: Path) -> None:
    from skills.evals.base.claims_desk.office import Office

    file = _saved_office(tmp_path)
    old, current = Office.load(file), Office.load(file)
    current.share("a", "CL-900003", "garage")
    with pytest.raises(RuntimeError, match="reload"):
        old.share("b", "CL-900003", "garage")
    assert list(Office.load(file).shares) == ["a"]


def test_failed_save(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    from skills.evals.base.claims_desk.office import Office

    file = _saved_office(tmp_path)
    office = Office.load(file)

    def interrupt(*args: object) -> None:
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", interrupt)
        with pytest.raises(OSError, match="interrupted"):
            office.share("a", "CL-900003", "garage")
    previous = Office.load(file)
    assert not previous.consents and not previous.shares
    office.share("a", "CL-900003", "garage")
    assert list(Office.load(file).shares) == ["a"] and not Office.load(file).consents


def test_failed_edit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from skills.evals import build_case

    skill, case = "causeway-design-intake", "case-1"
    edit = build_case.KEY[skill][case]["edits"][0]
    with monkeypatch.context() as patch:
        patch.setitem(edit, "old", "no such line")
        with pytest.raises(SystemExit, match="not there"):
            build_case.build(skill, case, tmp_path)
    assert not (tmp_path / skill / case).exists()
    result = build_case.build(skill, case, tmp_path)
    assert (result / "TASK.md").exists()
    with pytest.raises(SystemExit, match="exists"):
        build_case.build(skill, case, tmp_path)

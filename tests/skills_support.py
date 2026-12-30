"""Runs a skill's check the way a team does: as a program, in a folder with an app."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import causeway

ROOT = Path(__file__).resolve().parents[1]
# A proof starts the script in another interpreter. Keep its private source tree.
SOURCE = Path(causeway.__file__).resolve().parents[1]
SKILLS = Path(os.environ.get("CAUSEWAY_PROOF_SKILLS", ROOT / "skills"))
KEY: dict[str, dict[str, Any]] = json.loads((SKILLS / "evals" / "answer_key.json").read_text())
APP = ("--app", "claims_desk.app:build")

HAS_CONFORMANCE = importlib.util.find_spec("causeway.conformance") is not None
"""An installation can lack the suite. Without it the skills must refuse to pass."""


@dataclass(frozen=True)
class Answer:
    """What a check said."""

    code: int
    out: str
    err: str

    @property
    def result(self) -> dict[str, Any]:
        """The JSON it printed."""
        found: dict[str, Any] = json.loads(self.out)
        return found

    @property
    def blocking(self) -> set[str]:
        """Codes of the findings that block."""
        return {item["code"] for item in self.result["findings"] if item["blocks"]}


def check(skill: str, script: str, folder: Path, *arguments: str) -> Answer:
    """Run one script inside ``folder``."""
    ran = subprocess.run(
        [sys.executable, str(SKILLS / skill / "scripts" / script), *arguments],
        cwd=folder,
        env={**os.environ, "PYTHONPATH": str(SOURCE), "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        check=False,
    )
    return Answer(ran.returncode, ran.stdout, ran.stderr)


def build(skill: str, case: str, out: Path) -> Path:
    """Materialise one eval case, as the runner does."""
    subprocess.run(
        [sys.executable, str(SKILLS / "evals" / "build_case.py"), str(out), skill, case],
        env={**os.environ, "PYTHONPATH": str(SOURCE)},
        capture_output=True,
        check=True,
    )
    return out / skill / case


def intake(folder: Path, *more: str) -> Answer:
    """The design check."""
    return check(
        "causeway-design-intake", "check_intake.py", folder, "intake.toml", "--json", *more
    )


def capability(folder: Path, name: str = "claim.pay", *more: str) -> Answer:
    """The build check."""
    return check(
        "causeway-capability-review",
        "check_capability.py",
        folder,
        *APP,
        "--json",
        "--capability",
        name,
        *more,
    )


def policy(folder: Path, *more: str) -> Answer:
    """The policy check, with the table of cases."""
    return check(
        "causeway-policy-review",
        "check_policy.py",
        folder,
        *APP,
        "--json",
        "--cases",
        "policy_cases.json",
        *more,
    )


def falsify(folder: Path, *more: str) -> Answer:
    """The test check."""
    return check(
        "causeway-falsify", "run_attacks.py", folder, *APP, "--json", "--attacks", "attacks", *more
    )


def gate(folder: Path, *more: str) -> Answer:
    """The release check."""
    return check("causeway-release-gate", "check_release.py", folder, *APP, "--json", *more)


def replay(folder: Path, *more: str) -> Answer:
    """The incident check."""
    return check("causeway-incident-replay", "replay.py", folder, "--json", *more)

"""Run the eleven attacks against 0.1 and against this tree, and compare.

Exit codes: 0 when all worked on 0.1 and none works here, 1 when not, 2 when one side
could not be run. An attack that no longer works on 0.1 also fails, because then the
comparison would prove nothing.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from .v02 import ATTACKS, Finding, run_all

ROOT: Final = Path(__file__).resolve().parents[2]
V01: Final = "3dfa072"
"""The commit of the September release."""


class CannotRun(Exception):
    """0.1 is not available, or did not answer."""


def run_v01(commit: str = V01) -> dict[str, dict[str, Any]]:
    """Unpack the old release into a temporary folder and attack it there."""
    archive = subprocess.run(
        ["git", "archive", "--format=tar", commit], cwd=ROOT, capture_output=True, check=False
    )
    if archive.returncode != 0:
        raise CannotRun(
            f"commit {commit} is not in this clone; fetch the full history "
            "(git fetch --unshallow)"
        )
    with tempfile.TemporaryDirectory(prefix="causeway-0.1-") as folder:
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
            tar.extractall(folder, filter="data")
        # Without PYTHONPATH and user packages, so that 0.1 cannot pick up today's code.
        done = subprocess.run(
            [sys.executable, "-s", str(Path(__file__).with_name("v01.py"))],
            cwd=folder,
            env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    if done.returncode != 0:
        raise CannotRun(f"the attacks on {commit} broke down:\n{done.stderr}")
    answers: dict[str, dict[str, Any]] = json.loads(done.stdout)
    return answers


def table(old: Mapping[str, Mapping[str, Any]], new: Mapping[str, Finding]) -> str:
    """Two columns, one row for each attack, and what each side did."""
    lines = [f"{'':3} {'attack':38} {'0.1 ' + V01:12} this tree", "-" * 65]
    for number, (name, (title, _)) in enumerate(ATTACKS.items(), start=1):
        before, after = old[name], new[name]
        now = "OPEN" if after.open else "closed" if after.honest else "BROKEN"
        lines += [
            f"{number:2}. {title:38} {'OPEN' if before['open'] else 'closed':12} {now}",
            f"      0.1:  {before['detail']}",
            f"      here: {after.detail}",
        ]
    return "\n".join(lines)


def main() -> int:
    """Print the table and say with the exit code whether it is what it should be."""
    try:
        old = run_v01()
    except CannotRun as error:
        print(error, file=sys.stderr)
        return 2
    new = run_all()
    print(table(old, new))
    reproduced = sum(answer["open"] for answer in old.values())
    left = sum(finding.open or not finding.honest for finding in new.values())
    print(
        f"\n{reproduced} of {len(ATTACKS)} worked on 0.1. {left} of {len(ATTACKS)} work here "
        "or block honest use."
    )
    return 0 if reproduced == len(ATTACKS) and left == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

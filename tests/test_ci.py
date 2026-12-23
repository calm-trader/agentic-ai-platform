"""The pipeline runs on every push, can change nothing, and installs only what was reviewed."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).parents[1]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
PINS = ROOT / ".github" / "requirements-dev.txt"


def test_every_action_is_pinned_to_a_full_commit() -> None:
    used = [
        line for file in WORKFLOWS for line in file.read_text().splitlines() if "uses:" in line
    ]
    assert used
    for line in used:
        assert re.search(r"uses: [\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+$", line), line


def test_the_workflow_runs_on_every_branch_and_may_only_read() -> None:
    for file in WORKFLOWS:
        text = file.read_text()
        assert re.search(r'^  push:\n    branches: \["\*\*"\]$', text, re.M), file
        assert re.search(r"^permissions:\n  contents: read\n\n", text, re.M), file
        assert len(re.findall(r"permissions:", text)) == 1, "a job may not ask for more"
        assert "pull_request_target" not in text
        assert "persist-credentials: false" in text


def test_every_tool_is_installed_from_an_exact_version_with_a_hash() -> None:
    installs = [
        line.strip().removeprefix("- run: ")
        for file in WORKFLOWS
        for line in file.read_text().splitlines()
        if "pip install" in line
    ]
    assert installs == [
        "python -m pip install --require-hashes -r .github/requirements-dev.txt",
        "python -m pip install --no-deps --no-build-isolation -e .",
    ]
    entries = re.split(r"\n(?=\S)", PINS.read_text())
    pinned = {e.split("==")[0] for e in entries if not e.startswith("#")}
    assert all("==" in e and "--hash=sha256:" in e for e in entries if not e.startswith("#"))
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    wanted = project["build-system"]["requires"]
    wanted += project["project"]["optional-dependencies"]["dev"]
    assert {re.split(r"[<>=!~]", item)[0] for item in wanted} <= pinned

"""Run the examples with the real handlers and the reader's Python prompt."""

import importlib
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from tools.change import problems, read

from causeway.conformance.adapters import check_adapters
from causeway.sdk import Platform

ROOT = Path(__file__).resolve().parents[1]
APPS = sorted((ROOT / "apps").glob("*/README.md"))


@pytest.mark.parametrize("page", APPS, ids=lambda p: p.parent.name)
def test_app_page(page: Path) -> None:
    text = page.read_text()
    app = page.parent.name
    with Platform.build(importlib.import_module(f"apps.{app}.app").build()) as platform:
        listed = dict(re.findall(r"^\| `([\w.]+)` \| R(\d) \|", text, re.M))
        assert listed
        for name, tier in listed.items():
            assert int(platform.registry.get(name).risk_tier) == int(tier), name
    command, tests = re.findall(r"^PYTHONPATH=src (.+)", text, re.M)
    assert tests == f"python -m pytest tests/test_app_{app}.py"
    assert command == f"python -m apps.{app}.scenarios"
    subprocess.run([sys.executable, *command.split()[1:]], cwd=ROOT, check=True,
                   env={**os.environ, "PYTHONPATH": "src"})


@pytest.mark.parametrize("page", APPS, ids=lambda p: p.parent.name)
def test_sample_adapters(page: Path) -> None:
    spec = importlib.import_module(f"apps.{page.parent.name}.app").build()
    results = check_adapters(spec)
    assert results and not [r for r in results if r.status == "fail"], [
        (r.capability, r.detail) for r in results if r.status == "fail"
    ]


def test_quickstart_prompt(tmp_path: Path) -> None:
    from docs.tools import facts

    guide = (ROOT / "docs/guides/quickstart.md").read_text()
    command = re.search(r"^\$ (causeway init .+)", guide, re.M)
    assert command
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    subprocess.run(command[1].split(), cwd=tmp_path, env=env, check=True)
    blocks = re.findall(r"^```python run\n(.*?)^```", guide, re.M | re.S)
    shown = re.findall(r"^```text output\n(.*?)^```", guide, re.M | re.S)
    prompt = subprocess.run(
        [sys.executable, "-i"], input="\n".join(blocks), env=env, cwd=tmp_path,
        text=True, capture_output=True, check=True,
    )
    assert "Traceback" not in prompt.stderr and "Error:" not in prompt.stderr, prompt.stderr
    assert shown and facts.same("".join(shown), prompt.stdout), prompt.stderr


def test_store_example(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    text = (ROOT / "docs/guides/connect-your-systems.md").read_text()
    store = text.split("## The store")[1].split("Give the gate")[0]
    block, = re.findall(r"^```python.*?\n(.*?)^```", store, re.M | re.S)
    monkeypatch.chdir(tmp_path)
    exec(block, {})
    assert (tmp_path / "drill.db").is_file()


def test_sample_card() -> None:
    assert not problems(read(ROOT / "changes/sample-apps.toml"))


def test_connection_prompt() -> None:
    """A blank line at the prompt ends a class or loop."""
    from codeop import compile_command

    text = (ROOT / "docs/guides/connect-your-systems.md").read_text()
    blocks = re.findall(r"^```python run\n(.*?)^```", text, re.M | re.S)
    assert blocks
    for block in blocks:
        lines: list[str] = []
        for line in block.split("\n"):
            lines.append(line)
            if compile_command("\n".join(lines)) is not None:
                lines.clear()
        assert not lines


def test_readme_failures_command() -> None:
    text = (ROOT / "README.md").read_text()
    command, = re.findall(r"`(causeway failures[^`\n]*)`", text)
    report = subprocess.run(
        command.split(), cwd=ROOT, env={**os.environ, "PYTHONPATH": "src"},
        text=True, capture_output=True, check=True,
    )
    assert "KF-25" in report.stdout

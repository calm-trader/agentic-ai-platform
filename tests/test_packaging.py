"""The name on the public package index belongs to somebody else's project."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
KINDS = {".py", ".md", ".toml", ".yml", ".txt", ".in", ".json"}
FILES = [
    path
    for folder in ("src", "docs", "apps", "skills", "tools", ".github")
    for path in (ROOT / folder).rglob("*")
    if path.suffix in KINDS
] + [ROOT / "README.md", ROOT / "Makefile", ROOT / "pyproject.toml"]
BY_NAME = re.compile(
    r"(?:pip|uv|pipx|poetry)\s+(?:install|add)\s+(?:-\S+\s+)*[\"']?causeway\b(?!/)"
)


def test_nothing_tells_anyone_to_install_by_the_bare_name() -> None:
    found = [str(path) for path in FILES if BY_NAME.search(path.read_text(encoding="utf-8"))]
    assert not found


@pytest.mark.parametrize(
    "text",
    ["pip install causeway", "pip install 'causeway[crypto]'", 'pip install\n"causeway[crypto]"'],
)
def test_the_search_finds_such_a_line(text: str) -> None:
    assert BY_NAME.search(text)


def test_it_cannot_be_uploaded_by_accident_and_the_reader_is_warned() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert "Private :: Do Not Upload" in project["classifiers"]
    for page in ("README.md", "docs/guides/quickstart.md", "docs/guides/connect-your-systems.md"):
        text = " ".join((ROOT / page).read_text(encoding="utf-8").split())
        assert "PyPI is another project" in text, page

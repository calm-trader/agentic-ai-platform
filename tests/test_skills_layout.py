"""Each skill folder is complete, works alone, and keeps the eval key to itself."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from skills_support import KEY, SKILLS, build

NAMES = sorted(folder.name for folder in SKILLS.glob("causeway-*"))
SECTIONS = ("## What blocks", "## Only a person can decide", "## Report")


def test_there_is_one_skill_per_stage() -> None:
    assert len(NAMES) == 6
    assert sorted(KEY) == NAMES
    table = (SKILLS / "README.md").read_text()
    assert all(f"({name}/SKILL.md)" in table for name in NAMES)


@pytest.mark.parametrize("name", NAMES)
def test_the_skill_text(name: str) -> None:
    text = (SKILLS / name / "SKILL.md").read_text()
    head = re.match(r"---\nname: (.+)\ndescription: (.+)\n---\n", text)
    assert head is not None
    assert head[1] == name
    # A plain YAML scalar: a colon with a space, or a leading quote, would change its meaning.
    assert len(head[2]) <= 1024 and ": " not in head[2] and head[2][0].isalpha()
    assert "Use this" in head[2] and "Do not use it" in text
    assert len(text.splitlines()) <= 100
    assert all(section in text for section in SECTIONS)


@pytest.mark.parametrize("name", NAMES)
def test_every_file_the_text_names_is_there(name: str) -> None:
    folder = SKILLS / name
    text = (folder / "SKILL.md").read_text()
    named = set(re.findall(r"<this skill>/([\w/.-]+)|`(references/[\w/.-]+)`", text))
    files = {first or second for first, second in named}
    assert any(file.startswith("scripts/") for file in files)
    for file in files:
        assert (folder / file).is_file(), file


def test_the_shared_file_is_the_same_everywhere() -> None:
    copies = {(SKILLS / name / "scripts" / "_support.py").read_bytes() for name in NAMES}
    assert len(copies) == 1


@pytest.mark.parametrize("skill", NAMES)
def test_the_agent_never_sees_the_key(skill: str, tmp_path: Path) -> None:
    """The case folder holds no word of the answer that the app itself does not hold."""
    case = next(name for name, spec in KEY[skill].items() if not spec.get("clean"))
    folder = build(skill, case, tmp_path)
    text = "\n".join(
        file.read_text(errors="replace")
        for file in folder.rglob("*")
        if file.suffix != ".db" and file.is_file()
    )
    spec = KEY[skill][case]
    assert spec["fault"] not in text
    assert not any(point in text for point in spec["must_name"])
    assert "planted" not in text and "answer_key" not in text
    assert not list(folder.rglob("__pycache__"))


def test_the_clean_case_has_no_fixed_number() -> None:
    clean = [name for cases in KEY.values() for name, spec in cases.items() if spec.get("clean")]
    assert len(clean) == 6 and len(set(clean)) >= 3
    for skill, cases in KEY.items():
        blind = [s for s in cases.values() if not s.get("clean") and s["caught_by"] is None]
        assert len(cases) == 4 and len(blind) == (0 if skill == "causeway-falsify" else 1)
    assert KEY["causeway-falsify"]["case-3"]["caught_by"] == "REFUTED"

def test_pytest_reports_follow_change_proof() -> None:
    for skill in ("causeway-release-gate", "causeway-falsify"):
        scripts = SKILLS / skill / "scripts"
        assert "from causeway.conformance._results import checked" in (
            scripts / "_support.py"
        ).read_text()
        for name in ("_results.py", "_pytest_proof.py", "_checks.py"):
            assert not (scripts / name).exists()

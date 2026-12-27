"""The source linter against real files: planted faults, clean twins, evasions.

Every line that must be reported carries ``# expect: CWL101``. The test compares the
full set, so a missed fault and a false alarm both fail.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from causeway.lint.catalogue import RULES
from causeway.lint.source import lint_paths

CASES = Path(__file__).parent / "lint_cases"
SOURCE_RULES = sorted(r for r in RULES if r.startswith("CWL1"))
MARK = re.compile(r"# expect: (.+)$")


def expected(root: Path) -> set[tuple[str, int, str]]:
    found = set()
    for file in [root] if root.is_file() else sorted(root.rglob("*.py")):
        for number, line in enumerate(file.read_text().splitlines(), start=1):
            for rule in (MARK.search(line) or [None, ""])[1].split(","):
                if rule.strip():
                    name, _, shift = rule.strip().partition("@")
                    found.add((file.as_posix(), number + int(shift or 0), name))
    return found


def reported(root: Path) -> set[tuple[str, int, str]]:
    return {(f.path, f.line, f.rule) for f in lint_paths([root]).findings}


@pytest.mark.parametrize("rule", SOURCE_RULES)
def test_each_rule_catches_the_planted_fault_on_its_line(rule: str) -> None:
    bad = CASES / f"{rule.lower()}_bad.py"
    assert rule in {name for _, _, name in expected(bad)}
    assert reported(bad) == expected(bad)
    assert not lint_paths([bad]).ok


@pytest.mark.parametrize("rule", SOURCE_RULES)
def test_each_clean_twin_is_silent(rule: str) -> None:
    clean = CASES / f"{rule.lower()}_clean.py"
    report = lint_paths([clean])
    assert report.findings == ()
    assert report.files_read == (clean.as_posix(),)


def test_sound_code_around_a_run_is_not_reported() -> None:
    report = lint_paths([CASES / "acting_clean.py"])
    assert report.findings == () and report.waivers == ()


@pytest.mark.parametrize("root", ["apps", "src/causeway/templates", "docs", "README.md"])
def test_what_we_show_people_swallows_nothing(root: str, tmp_path: Path) -> None:
    """The applications, the starters and every Python block in the pages, with no waiver."""
    where = Path(__file__).parents[1] / root
    pages = [where] if where.is_file() else sorted(where.rglob("*.md"))
    if root in ("docs", "README.md"):
        for page in pages:
            blocks = re.findall(r"```python[^\n]*\n(.*?)```", page.read_text(), re.S)
            for number, block in enumerate(blocks):
                (tmp_path / f"{page.stem}_{number}.py").write_text(block)
        where = tmp_path
    report = lint_paths([where])
    about = {"CWL116", "CWL117", "CWL121"}
    assert len(report.files_read) > (0 if root == "README.md" else 15)
    assert [f for f in report.findings if f.rule in about] == []
    assert [w for w in report.waivers if w.rule in about] == []


@pytest.mark.parametrize("case", sorted(p.name for p in (CASES / "evasions").iterdir()))
def test_evasions_are_caught(case: str) -> None:
    assert reported(CASES / "evasions" / case) == expected(CASES / "evasions" / case)


@pytest.mark.parametrize("case", sorted(p.name for p in (CASES / "limits").iterdir()))
def test_documented_limits_are_really_limits(case: str) -> None:
    """If one of these starts to be caught, take it off the list in the docstring."""
    assert lint_paths([CASES / "limits" / case]).findings == ()


def test_an_in_house_client_can_be_listed() -> None:
    case = CASES / "limits" / "unlisted_library.py"
    report = lint_paths([case], extra_outbound={"acme_core_client": "CWL101"})
    assert [(f.rule, f.line) for f in report.findings] == [("CWL101", 8)]


def test_the_code_is_never_run(tmp_path: Path) -> None:
    proof = tmp_path / "ran"
    target = tmp_path / "side_effect.py"
    target.write_text(f"open({str(proof)!r}, 'w').close()\nraise SystemExit(3)\n")
    assert lint_paths([target]).ok
    assert not proof.exists()


def test_unread_code_is_never_reported_as_clean(tmp_path: Path) -> None:
    broken = tmp_path / "broken.py"
    broken.write_text("def f(:\n")
    (tmp_path / "null.py").write_bytes(b"x = 1\x00\n")
    (tmp_path / "latin.py").write_bytes(b"x = '\xff'\n")
    (tmp_path / "book.ipynb").write_text("{}")
    report = lint_paths([tmp_path])
    assert not report.ok
    assert report.files_read == ()
    names = {(Path(f.path).name, f.rule) for f in report.findings}
    assert names == {
        ("broken.py", "CWL001"),
        ("null.py", "CWL001"),
        ("latin.py", "CWL001"),
        ("book.ipynb", "CWL004"),
    }


def test_a_path_with_no_python_fails(tmp_path: Path) -> None:
    assert not lint_paths([tmp_path / "typo"]).ok
    assert not lint_paths([tmp_path]).ok


def test_a_file_given_twice_is_read_once() -> None:
    bad = CASES / "cwl101_bad.py"
    assert lint_paths([bad, bad]).findings == lint_paths([bad]).findings


def test_a_local_file_cannot_hide_a_listed_library(tmp_path: Path) -> None:
    (tmp_path / "requests.py").write_text("def post(url): ...\n")
    (tmp_path / "flow.py").write_text("import requests\n\nrequests.post('x')\n")
    assert [f.rule for f in lint_paths([tmp_path]).findings] == ["CWL101"]


def test_names_that_refer_to_themselves_do_not_hang() -> None:
    """Resolving these one recursive path at a time took exponential time."""
    lines = [f"    x = (x.a, y.b, x or y)[{n}].strip().split(y)" for n in range(60)]
    lines += [f"    y = (y.a, x.b, y or x)[{n}].strip().split(x)" for n in range(60)]
    source = "def f(x, y):\n" + "\n".join(lines) + "\n    return f(x, y)\n"
    import tempfile
    import time

    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "loop.py"
        file.write_text(source)
        started = time.perf_counter()
        assert lint_paths([file]).ok
        assert time.perf_counter() - started < 10


def test_text_follows_its_handler(tmp_path: Path) -> None:
    file = tmp_path / "queries.py"
    file.write_text("""
from causeway.contracts.risk import Touches
from causeway.registry import ArgumentSpec, ArgumentType, Capability, Text

def lookup(intent, grant):
    cursor.execute(intent.arguments["query"])
    lookup_query(intent)
    shared(intent)

def lookup_query(intent):
    cursor.execute(intent.arguments["query"])

def search(intent, grant):
    cursor.execute(intent.arguments["query"])  # expect: CWL123
    search_query(intent)
    shared(intent)

def search_query(intent):
    cursor.execute(intent.arguments.get("query"))  # expect: CWL123

def shared(intent):
    cursor.execute(intent.arguments["query"])  # expect: CWL123

def file_note(intent, grant):
    cursor.execute(intent.arguments["note"])  # expect: CWL123

def unknown(intent):
    cursor.execute(intent.arguments["query"])  # expect: CWL123

KIND = ArgumentSpec("query", ArgumentType.ENUM, "Query", choices=("list", "count"))
WORDS = ArgumentSpec("query", ArgumentType.STRING, "Words", text=Text.SEARCH_WORDS, max_length=9)
NOTE = ArgumentSpec("note", ArgumentType.STRING, "Note", text=Text.FOR_A_PERSON, max_length=90)
Capability(id="file_note", handler=file_note, arguments=(NOTE,), touches=Touches.RECORD)
Capability(id="lookup", handler=lookup, arguments=(KIND,), touches=Touches.NOTHING)
Capability(id="search", handler=search, arguments=(WORDS,), touches=Touches.NOTHING)
""")
    assert reported(file) == expected(file)


@pytest.mark.parametrize("expr", [
    'reply.text == ""', "len(reply.text)", "bool(reply.text)", "not reply.text",
    "isinstance(reply.text, str)", "hash(reply.text)",
    "hashlib.sha256(reply.text.encode()).hexdigest()",
])
def test_only_a_measurement_leaves(tmp_path: Path, expr: str) -> None:
    file = tmp_path / "show.py"
    file.write_text(f"import hashlib\nreply = run.complete()\nprint({expr})\n")
    assert reported(file) == set()


@pytest.mark.parametrize("expr", [
    'f"{reply.text}"', '"a" + reply.text', '"%s" % reply.text', '"{}".format(reply.text)',
    "str(reply.text)", "reply.text.strip()", "json.dumps(reply.text)", "reply.text[:3]",
    "[reply.text]", '{"words": reply.text}',
])
def test_text_still_leaves(tmp_path: Path, expr: str) -> None:
    file = tmp_path / "show.py"
    file.write_text(f"import json\nreply = run.complete()\nprint({expr})  # expect: CWL122\n")
    assert reported(file) == expected(file)


def test_dynamic_import_names_code_roots() -> None:
    findings = lint_paths([CASES / "cwl109_bad.py"]).findings
    assert any(f.rule == "CWL109" and "code_roots" in f.message + f.fix for f in findings)

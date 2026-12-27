"""The cards in ``changes/``: is every question answered, and does each test see its guard go?"""

from __future__ import annotations

import ast
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import Any

from ._results import PROBLEM, check_report, matches

ROOT = Path(__file__).resolve().parents[2]
SELF = {"tools/change/__init__.py", "tools/change/_results.py", "tools/change/_pytest_proof.py"}
CARDS = ROOT / "changes"
TEMPLATE = CARDS / "TEMPLATE.toml"
NOT_HERE = "does not apply: "
FIXED = ("ways_in", "later", "silence", "settings", "outside")
"""The tables whose questions are the same for every change."""
GUARD = ("file", "line", "without", "red", "green")


def is_card(name: str) -> bool:
    path = Path(name)
    return path.parent == Path("changes") and path.suffix == ".toml" and path.name != TEMPLATE.name


def cards() -> list[Path]:
    return sorted(p for p in CARDS.glob("*.toml") if is_card(str(p.relative_to(CARDS.parent))))


def changed_card(files: dict[str, str]) -> bool:
    """A deletion cannot supply the card for a source change."""
    return any(status in ("A", "M") and is_card(name) for name, status in files.items())


def read(path: Path) -> dict[str, Any]:
    if not _inside(path.absolute(), ROOT):
        raise ValueError(f"{path}: outside the repository: name a local card")
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _inside(path: Path, root: Path) -> bool:
    return (path.is_relative_to(root) and ".." not in path.parts
            and path.resolve().is_relative_to(root))


@lru_cache(maxsize=128)
def _tests_in(file: Path, modified: int) -> set[str]:

    def named(body: list[ast.stmt], before: str = "") -> Iterator[str]:
        for node in body:
            if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
                yield before + node.name
            elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                yield from named(node.body, f"{before}{node.name}::")

    return set(named(ast.parse(file.read_text(encoding="utf-8")).body))


def _test_problem(name: Any, *, case: bool = False) -> str | None:
    if not isinstance(name, str) or "::" not in name:
        return f'{name!r} is no answer: name a test, or write "{NOT_HERE}" and the reason'
    file, _, test = name.partition("::")
    if "[" in test and not case:
        return f"name the whole test and not one case: {name}"
    path = ROOT / file
    if not _inside(path, ROOT / "tests"):
        return f"{file}: outside tests/: name a test in tests/"
    try:
        if path.is_file() and test.partition("[")[0] in _tests_in(path, path.stat().st_mtime_ns):
            return None
    except (SyntaxError, UnicodeError) as exc:
        return f"{file}: cannot read test: fix {exc}"
    return f"there is no test {name}"


def _answer_problems(answer: Any) -> Iterator[str]:
    if isinstance(answer, str) and answer.startswith(NOT_HERE.strip()):
        if len(answer.removeprefix(NOT_HERE.strip()).split()) < 4:
            yield f"{answer!r} gives no reason"
        return
    for name in answer if isinstance(answer, list) and answer else [answer]:
        if problem := _test_problem(name):
            yield problem


def _same_problem(answer: Any) -> str | None:
    module, _, name = str(answer).partition(":")
    if not all(part.isidentifier() for part in module.split(".")):
        return f'{answer!r} is no function: write "causeway.module:function"'
    root = ROOT if module == "tools.change" or module.startswith("apps.") else ROOT / "src"
    file = root / Path(*module.split("."))
    source = next((p for p in (file.with_suffix(".py"), file / "__init__.py") if p.is_file()), None)
    if source is None or not name or not _inside(source, root):
        return f'{answer!r} is no function: write "causeway.module:function"'
    if not re.search(rf"^\s*(async )?(def|class) {re.escape(name.split('.')[-1])}\b",
                     source.read_text(encoding="utf-8"), re.MULTILINE):
        return f"there is no {name} in {module}"
    return None


def _omitted(table: str, answer: Any) -> list[str]:
    if isinstance(answer, str) and answer.startswith(NOT_HERE.strip()):
        return [f"{table}: {p}" for p in _answer_problems(answer)]
    return [f'{table}: expected a table: answer each question or write "{NOT_HERE}" and why']


def problems(card: dict[str, Any]) -> list[str]:
    """What is still open on a card. Empty when every question has an answer."""
    found: list[str] = []
    template = read(TEMPLATE)
    for key in ("never", "harm", "why_not_stronger", "attacked"):
        text = card.get(key)
        if not isinstance(text, str) or not text.strip() or (
            key != "attacked" and text == template[key]
        ):
            found.append(f"{key}: write one sentence")
    if type(card.get("strength")) is not int or card["strength"] not in (1, 2, 3, 4):
        found.append("strength: write 1, 2, 3 or 4")
    found += [f"{key}: there is no such question" for key in card if key not in template]
    for table in FIXED:
        given = card.get(table, {})
        if not isinstance(given, dict):
            found += _omitted(table, given)
            continue
        for question in template[table]:
            if question not in given:
                found.append(f"{table}.{question}: no answer")
                continue
            found += [f"{table}.{question}: {p}" for p in _answer_problems(given[question])]
        extra = set(given) - set(template[table])
        found += [f"{table}.{question}: there is no such question" for question in sorted(extra)]
    honest = card.get("honest", {})
    if not isinstance(honest, dict) or not honest:
        honest = {}
        found.append("honest: name normal work that must still go through, and its test")
    for work, answer in honest.items():
        names = answer if isinstance(answer, list) else [answer]
        if not names:
            found.append(f"honest.{work}: empty list: name a test")
        found += [f"honest.{work}: {p}" for name in names if (p := _test_problem(name))]
    same = card.get("same", {})
    if not isinstance(same, dict):
        found += _omitted("same", same)
    else:
        if not same:
            found.append("same: name what is compared, and the one function that does it")
        found += [f"same.{q}: {p}" for q, answer in same.items() if (p := _same_problem(answer))]
    guards = card.get("guard")
    if not isinstance(guards, list) or not guards or not all(isinstance(g, dict) for g in guards):
        guards = []
        found.append("guard: name the line that does the work, and the tests that fail without it")
    for guard in guards:
        found += [f"guard {guard.get('line', '?')!r}: {p}" for p in _guard_problems(guard)]
    return found


def _occurrences(text: str, line: str) -> int:
    """Two quotes may overlap. Start the next search one character later."""
    count = start = 0
    while (index := text.find(line, start)) != -1:
        count += 1
        start = index + 1
    return count


def _guard_problems(guard: dict[str, Any]) -> Iterator[str]:
    if missing := [key for key in GUARD if not guard.get(key)]:
        yield f"{', '.join(missing)} missing"
        return
    for key in guard.keys() - set(GUARD):
        yield f"{key}: unknown field: use {', '.join(GUARD)}"
    for key in ("file", "line", "without"):
        if not isinstance(guard[key], str):
            yield f"{key}: expected text: quote the value"
            return
    for key in ("red", "green"):
        if not isinstance(guard[key], list) or not all(isinstance(t, str) for t in guard[key]):
            yield f"{key}: expected test names: write a list of tests"
            return
    if guard["line"] == guard["without"]:
        yield "without: unchanged: change the quoted text"
    file = ROOT / guard["file"]
    apps = guard["file"].startswith("apps/")
    root = ROOT / ("tools/change" if guard["file"] in SELF else "apps" if apps else "src")
    if Path(guard["file"]).is_absolute() or not _inside(file, root):
        yield f"{guard['file']}: outside the allowed files: use a relative path under src/ or apps/"
        return
    text = file.read_text(encoding="utf-8") if file.is_file() else ""
    count = _occurrences(text, guard["line"])
    if count != 1:
        yield f"found {count} times in {guard['file']}. It has to be there once"
    for name in [*guard["red"], *guard["green"]]:
        if problem := _test_problem(name, case=True):
            yield problem
    if set(guard["red"]) & set(guard["green"]):
        yield "a test is red or green and not both"


def _run(src: Path, tests: list[str]) -> tuple[dict[str, bool], str]:
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder, "results.json")
        paths = os.pathsep.join(map(str, (src, ROOT / "tests", ROOT, Path(__file__).parent)))
        done = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-rfE", "--tb=line", "-p", "no:cacheprovider",
             f"--rootdir={ROOT}", "-p", "_pytest_proof", f"--proof-report={report}",
             # Runs that share a folder clear each other's leftovers, and one of them fails.
             f"--basetemp={Path(folder, 'tmp')}",
             # Closing what a failed test left open must not break the next test.
             "-W", "ignore::pytest.PytestUnraisableExceptionWarning",
             "-W", "ignore::ResourceWarning",
             "-o", "pythonpath=" + shlex.join([str(src), str(ROOT / "tests"), str(ROOT)]), *tests],
            cwd=ROOT, env={**os.environ, "PYTHONPATH": paths, "PYTHONDONTWRITEBYTECODE": "1"},
            capture_output=True, text=True, timeout=600, check=False,
        )
        if done.returncode not in (0, 1):
            raise RuntimeError(f"{PROBLEM}: pytest stopped: {(done.stdout + done.stderr)[-1500:]}")
        cases = check_report(report, tests)
        if bool(done.returncode) != any(cases.values()):
            raise RuntimeError(f"{PROBLEM}: pytest exit and case outcomes disagree")
        return cases, done.stdout


def prove(guard: dict[str, Any]) -> str | None:
    """Take the guard out of a copy of the source. None if ``red`` then fails and ``green``,
    which uses the same code for something else, does not. Without a green test, code that is
    simply broken would look like a guard that is missed."""
    if problem := next(_guard_problems(guard), None):
        return problem
    red, green = guard["red"], guard["green"]
    tests = [*red, *green]
    with tempfile.TemporaryDirectory() as folder:
        src = Path(folder, "src")
        ignore = shutil.ignore_patterns("__pycache__")
        shutil.copytree(ROOT / "src", src, ignore=ignore)
        if guard["file"] in SELF:
            shutil.copytree(ROOT / "tools/change", src / "tools/change", ignore=ignore)
            shutil.copy(ROOT / "tools/__init__.py", src / "tools")
            shutil.copytree(CARDS, src / "changes", symlinks=True)
            file = src / guard["file"]
        elif guard["file"].startswith("apps/"):
            shutil.copytree(ROOT / "apps", src / "apps", ignore=ignore)
            file = src / guard["file"]
        else:
            file = src / Path(guard["file"]).relative_to("src")
        text = file.read_text(encoding="utf-8")
        line = guard["line"]
        if _occurrences(text, line) != 1:
            return "guard: source changed: check the quoted text again"
        text = text.replace(line, guard["without"])
        try:
            compile(text, guard["file"], "exec")
        except SyntaxError as exc:
            return f"without: that is no Python: {exc}"
        try:
            baseline, out = _run(src, tests)
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            return str(exc)
        if any(baseline.values()):
            return f"the tests do not pass with the guard in place:\n{out[-1500:]}"
        file.write_text(text, encoding="utf-8")
        # A green test may never reach the line. A name that nobody wrote is found without it.
        names = subprocess.run(
            [sys.executable, "-m", "ruff", "check", "-q", "--isolated", "--select", "F821", file],
            capture_output=True, text=True, check=False,
        )
        if names.returncode:
            return f"without: {(names.stdout + names.stderr).strip()[:300]}"
        try:
            cases, _ = _run(src, tests)
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            return str(exc)
    if cases.keys() != baseline.keys():
        return f"{PROBLEM}: the selected cases changed"
    failed = {test for test in red + green
              if any(bad and matches(test, node) for node, bad in cases.items())}
    if asleep := [test for test in red if test not in failed]:
        return f"still pass without the guard: {', '.join(asleep)}"
    if broken := [test for test in green if test in failed]:
        return f"without: it breaks more than the guard. These fail too: {', '.join(broken)}"
    return None

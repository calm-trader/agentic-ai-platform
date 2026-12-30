"""The standing rules in ``AGENTS.md``, as far as a program can hold them."""

from __future__ import annotations

import csv
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from tools import change
from tools.change import CARDS, ROOT, TEMPLATE, cards, problems, prove, read

RULES_START = "213c888bb41a94d9ba822ebf1823c4d3ba1d8d0c"
"""The last commit before the rules. Each later one that changes the source changes a card."""


@pytest.mark.parametrize("path", cards(), ids=lambda path: path.stem)
def test_every_question_of_a_card_has_an_answer(path: Path) -> None:
    assert problems(read(path)) == []


def _git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True)


def bare_commits(since: str) -> list[str]:
    """A later commit may supply a card if it names the earlier commit."""
    bare = []
    covered: dict[str, str] = {}
    for commit in _git("rev-list", "--topo-order", f"{since}..HEAD").split():
        # Include deletions and both ends of renames. Git joins clean merges on its own.
        fields = _git("show", "--remerge-diff", "--no-renames", "--name-status", "-z",
                      "--format=", commit).split("\0")[:-1]
        files = dict(zip(fields[1::2], fields[::2], strict=True))
        if change.changed_card(files):
            message = _git("show", "-s", "--format=%B", commit)
            for short in re.findall(r"^The card for ([0-9a-f]{7})$", message, re.MULTILINE):
                covered[short] = commit
        elif any(name.startswith("src/causeway/") for name in files):
            if not _git("log", "-1", "--format=%H", commit, "--", "AGENTS.md"):
                continue  # a branch made before the rules
            later = covered.get(commit[:7])
            if not later or _git("rev-list", "-1", commit, "--not", later):
                bare.append(_git("show", "-s", "--format=%h %s", commit).strip())
    return bare


def test_a_change_to_the_source_comes_with_a_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    try:
        _git("cat-file", "-e", RULES_START)
    except FileNotFoundError:
        pytest.skip("Git is unavailable for the source history check")
    except subprocess.CalledProcessError:
        pytest.skip("Git history does not include RULES_START")
    # Git writes temporary merge objects even when reading a read-only checkout.
    objects = _git("rev-parse", "--path-format=absolute", "--git-path", "objects").strip()
    monkeypatch.setenv("GIT_ALTERNATE_OBJECT_DIRECTORIES", objects)
    monkeypatch.setenv("GIT_OBJECT_DIRECTORY", str(tmp_path))
    assert not bare_commits(RULES_START), "write the card first (AGENTS.md, rule 1)"


@pytest.fixture
def commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)

    def commit(message: str, *names: str) -> str:
        for name in names:
            (file := tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            file.write_text(message)
        _git("add", "-A")
        _git("-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-qm", message)
        return _git("rev-parse", "HEAD").strip()

    try:
        _git("init", "-q", "-b", "main")
    except FileNotFoundError:
        pytest.skip("Git is unavailable for a history made by the test")
    return commit


def test_late_card(commit: Any) -> None:
    start = commit("rules", "AGENTS.md")
    bare = commit("source", "src/causeway/é.py")
    commit(f"The card for {bare[:7]}", "docs/note.md")
    assert len(bare_commits(start)) == 1
    commit(f"The card for {bare[:7]}", "changes/repair.toml")
    assert not bare_commits(start)


def test_a_commit_without_a_card_is_found(tmp_path: Path, commit: Any) -> None:
    start = commit("start", "src/causeway/a.py")
    commit("before the rules", "src/causeway/a.py")
    commit("rules", "AGENTS.md")
    commit("with a card", "src/causeway/a.py", "changes/a.toml")
    commit("docs", "docs/a.md")
    assert bare_commits(start) == []
    late = commit("only the template", "src/causeway/a.py", "changes/TEMPLATE.toml")
    [found] = bare_commits(start)
    assert "only the template" in found
    commit(f"The card for {late[:7]} comes later", "docs/b.md")
    assert bare_commits(start) == [found]
    commit(f"The card for {late[:7]}", "changes/b.toml")
    assert bare_commits(start) == []

    # Two branches change other lines of one file, each with its card. Git joins them.
    text = [f"line {number}\n" for number in range(20)]
    (file := tmp_path / "src/causeway/long.py").write_text("".join(text))
    commit("long", "changes/c.toml")
    for branch, line in ("left", 1), ("right", 18):
        _git("checkout", "-qb", branch, "main")
        file.write_text("".join([*text[:line], branch, *text[line:]]))
        commit(branch, f"changes/{branch}.toml")
    _git("-c", "user.name=t", "-c", "user.email=t@example.org", "merge", "-q", "left")
    assert bare_commits(start) == []


def test_an_empty_card_is_open_at_every_question() -> None:
    found = "\n".join(problems(read(TEMPLATE)))
    for name in "never", "harm", "why_not_stronger", "ways_in.undo", "later.stopped_half_way", (
        "silence.unknown"), "same.", "settings.left_out", "outside.real_form", "honest.", "guard ":
        assert name in found


@pytest.fixture
def card() -> dict[str, Any]:
    return read(CARDS / "backup.toml")


@pytest.mark.parametrize("answer, problem", [
    ("yes", "is no answer"),
    ("", "is no answer"),
    ([], "is no answer"),
    ("tests/test_backup.py::test_that_nobody_wrote", "there is no test"),
    ("does not apply: no", "gives no reason"),
    ("does not apply:", "gives no reason"),
])
def test_an_excuse_is_no_answer(card: dict[str, Any], answer: Any, problem: str) -> None:
    card["later"]["restarted"] = answer
    [found] = problems(card)
    assert found.startswith("later.restarted: ") and problem in found


def test_a_question_cannot_be_left_out_or_invented() -> None:
    card = read(CARDS / "webhook.toml")
    del card["ways_in"]["undo"]
    card["silence"]["other"] = "does not apply: this is a question of mine"
    assert problems(card) == ["ways_in.undo: no answer", "silence.other: there is no such question"]


def test_a_guard_has_to_be_in_the_source(card: dict[str, Any]) -> None:
    card["guard"][0]["line"] = "if nobody_wrote_this:"
    assert "found 0 times" in problems(card)[0]


OTHER = "tests/test_backup.py::test_the_command_says_what_to_do"


@pytest.fixture
def small_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr(change, "ROOT", tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src/check.py").write_text("active = True\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_case.py").write_text("""
import pytest
from check import active

@pytest.mark.parametrize("case", ["red", "green"])
def test_guard(case):
    if False:
        pytest.skip("needs a second account (indisponível)")
    assert active or case == "green"
""")
    return {
        "file": "src/check.py", "line": "active = True", "without": "active = False",
        "red": ["tests/test_case.py::test_guard[red]"],
        "green": ["tests/test_case.py::test_guard[green]"],
    }


def test_small_proof(small_guard: dict[str, Any]) -> None:
    assert prove(small_guard) is None


def test_subtest_advice(small_guard: dict[str, Any], tmp_path: Path) -> None:
    file = tmp_path / "tests/test_case.py"
    file.write_text(file.read_text() + """
import unittest

class TestCases(unittest.TestCase):
    def test_active(self):
        for case in ("red", "green"):
            with self.subTest(case=case):
                self.assertTrue(active or case == "green")
""")
    small_guard["red"] = ["tests/test_case.py::TestCases::test_active"]
    result = prove(small_guard)
    assert result and "subTest: several results for one test: use pytest.mark.parametrize" in result


@pytest.mark.parametrize("colour", ["red", "green"])
@pytest.mark.parametrize("when", ["active", "not active"])
def test_skips_do_not_prove_a_guard(
    small_guard: dict[str, Any], tmp_path: Path, colour: str, when: str,
) -> None:
    file = tmp_path / "tests/test_case.py"
    file.write_text(file.read_text().replace("if False:", f"if case == {colour!r} and {when}:"))
    result = prove(small_guard)
    assert result and "guard could not be proven on this machine" in result
    assert f"test_guard[{colour}]" in result and "needs a second account (indisponível)" in result


def test_a_proof_has_its_own_temporary_folder(small_guard: dict[str, Any], tmp_path: Path) -> None:
    """In the shared folder pytest clears what another run left, and fails if both do it at once."""
    file = tmp_path / "tests/test_case.py"
    file.write_text(file.read_text().replace("(case):", "(case, tmp_path):").replace(
        "    if False:", "    assert 'pytest-of-' not in str(tmp_path)\n    if False:"))
    assert prove(small_guard) is None


def test_a_test_that_sleeps_is_found(card: dict[str, Any]) -> None:
    """Both tests pass. Only one of them looks at the line that is taken out."""
    guard = card["guard"][0]
    assert prove(guard) is None
    asleep = prove({**guard, "red": [*guard["red"], OTHER], "green": [
        "tests/test_backup.py::test_a_backup_never_writes_over_a_file"]})
    assert asleep == f"still pass without the guard: {OTHER}"


def test_code_that_is_only_broken_proves_nothing(card: dict[str, Any]) -> None:
    guard = card["guard"][0]
    wrong = {
        "    if (": "without: that is no Python",
        "    if nobody_wrote_this:": "without: F821 Undefined name `nobody_wrote_this`",
        "    if 1 / 0:": "guard could not be proven on this machine",
    }
    for without, problem in wrong.items():
        found = prove({**guard, "without": without})
        assert found is not None and found.startswith(problem)


@pytest.mark.parametrize("change, problem", [
    ({"file": "tools/holes/__init__.py"}, "outside the allowed files"),
    ({"green": []}, "green missing"),
    ({"green": ["tests/test_backup.py::test_that_nobody_wrote"]}, "there is no test"),
])
def test_a_guard_says_what_stays_green(
    card: dict[str, Any], change: dict[str, Any], problem: str
) -> None:
    card["guard"][0].update(change)
    assert problem in problems(card)[0]


def test_the_page_counts_what_the_list_holds() -> None:
    with (CARDS / "history.tsv").open(encoding="utf-8") as file:
        rows = list(csv.DictReader(file, delimiter="\t"))
    page = (ROOT / "docs/why-the-mistakes-happened.md").read_text(encoding="utf-8")
    table = {cause: int(number) for number, cause in
             re.findall(r"^\| (\d+) \| .* \| (\w+) \|$", page, re.MULTILINE)}
    assert table == Counter(row["cause"] for row in rows)
    fresh = sum("repairs" in row["found in"] or row["found in"].endswith(("check", "backup"))
                for row in rows)
    for text in (ROOT / "AGENTS.md").read_text(encoding="utf-8"), page:
        assert f"{len(rows)} mistakes" in text and f"{fresh} of the {len(rows)}" in text


@pytest.mark.parametrize("whole", [True, False])
def test_failed_green(small_guard: dict[str, Any], tmp_path: Path, whole: bool) -> None:
    file = tmp_path / "tests/test_case.py"
    file.write_text(file.read_text().replace('"green"', '"green - local"', 1))
    name = "tests/test_case.py::test_guard"
    if whole:
        file.write_text(file.read_text().replace('["red", ', '[')
                        + "\ndef test_red():\n    assert active\n")
        small_guard["red"] = ["tests/test_case.py::test_red"]
    small_guard["green"] = [name if whole else name + "[green - local]"]
    result = prove(small_guard)
    assert result and "breaks more than the guard" in result


@pytest.mark.parametrize("mode", ["xfail", "fixture", "absent", "xpass"])
def test_incomplete_proof(small_guard: dict[str, Any], tmp_path: Path, mode: str) -> None:
    file = tmp_path / "tests/test_case.py"
    code = file.read_text()
    if mode == "fixture":
        code = code.replace("def test_guard(case):", "def test_guard(case, setup):") + """
@pytest.fixture
def setup():
    if not active:
        raise ValueError("setup failed")
"""
    elif mode == "absent":
        small_guard["green"] = ["tests/test_case.py::test_guard[absent]"]
    elif mode == "xpass":
        code = code.replace('"green"]', 'pytest.param("green", marks=pytest.mark.xfail)]')
    else:
        code = code.replace("if False:", 'if case == "green": pytest.xfail("waiting")\n'
                            "    if False:")
    file.write_text(code)
    assert prove(small_guard) is not None


def test_unknown_outcome(tmp_path: Path) -> None:
    from causeway.conformance._results import check_report

    node = "tests/test_case.py::test_guard[green - local]"
    path = tmp_path / "proof.json"
    path.write_text(json.dumps([[node], [[node, phase, outcome, ""] for phase, outcome in (
        ("setup", "passed"), ("call", "unknown"), ("teardown", "passed"))]]))
    with pytest.raises(RuntimeError, match="unknown outcome"):
        check_report(path, [node])


def test_whole_test_and_named_neighbour(small_guard: dict[str, Any], tmp_path: Path) -> None:
    file = tmp_path / "tests/test_case.py"
    file.write_text(file.read_text().replace('"green"', '"green - local"')
                    + "\ndef test_neighbour():\n    assert isinstance(active, bool)\n")
    small_guard["red"] = ["tests/test_case.py::test_guard"]
    small_guard["green"] = ["tests/test_case.py::test_neighbour"]
    assert prove(small_guard) is None


@pytest.mark.parametrize("mode", ["honest", "strength", "later", "same", "guard"])
def test_bad_card(card: dict[str, Any], mode: str) -> None:
    card[mode] = {
        "honest": {"normal": []}, "strength": True, "later": OTHER, "same": OTHER,
        "guard": [False],
    }[mode]
    assert any(message.startswith(mode) for message in problems(card))


@pytest.mark.parametrize(("edit", "reason"), [
    pytest.param({"without": "active = True"}, "change the quoted text", id="unchanged"),
    ({"line": "e"}, "found 2 times"),
    ({"green": []}, "green missing"),
    ({"red": []}, "red missing"),
    ({"extra": []}, "extra"),
    ({"line": 1}, "line"),
    ({"red": ["tests/test_case.py::test_old_name"]}, "there is no test"),
])
def test_bad_guard(small_guard: dict[str, Any], edit: dict[str, Any], reason: str) -> None:
    issue = prove({**small_guard, **edit})
    assert issue and reason in issue


@pytest.mark.parametrize("mode", ["guard", "test", "link", "absolute"])
def test_paths(small_guard: dict[str, Any], tmp_path: Path, mode: str) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    for name in ("src", "tests"):
        (tmp_path / name).rename(root / name)
    outside = tmp_path / "outside.py"
    outside.write_text("active = True\ndef test_outside(): pass\n")
    (root / "src/link.py").symlink_to(outside)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(change, "ROOT", root)
        if mode == "test":
            small_guard["red"] = ["tests/../../outside.py::test_outside"]
        else:
            small_guard["file"] = {"guard": "src/../../outside.py", "link": "src/link.py",
                                   "absolute": str(outside)}[mode]
        issue = next(change._guard_problems(small_guard), None)
        assert issue and "outside" in issue
    assert outside.read_text().startswith("active = True")


@pytest.mark.parametrize("fault", [
    "import missing_proof_module", "raise SyntaxError()", "raise ValueError()", "1 / 0",
])
def test_broken_call(small_guard: dict[str, Any], tmp_path: Path, fault: str) -> None:
    file = tmp_path / "tests/test_case.py"
    file.write_text(file.read_text().replace(
        "if False:", f"if case == 'red' and not active: {fault}\n    if False:"))
    result = prove(small_guard)
    assert result and "test_guard[red]" in result and "unexpected" in result


@pytest.mark.parametrize(("body", "problem"), [
    ("assert False", "do not pass with the guard"),
    ("assert True", "still pass"),
    ("pytest.exit('stop')", "pytest stopped"),
])
def test_no_evidence(
    small_guard: dict[str, Any], tmp_path: Path, body: str, problem: str,
) -> None:
    file = tmp_path / "tests/test_case.py"
    file.write_text(file.read_text().replace('assert active or case == "green"', body))
    result = prove(small_guard)
    assert result and problem in result


def test_same_import_path(small_guard: dict[str, Any], tmp_path: Path) -> None:
    (tmp_path / "src/check.py").write_text("def unused(): active = True\n")
    (tmp_path / "tests/test_case.py").write_text("""
import check, pytest
from pathlib import Path

@pytest.mark.parametrize("case", ["red", "green"])
def test_guard(case):
    if case == "red":
        path = Path("first")
        if not path.exists():
            path.write_text(check.__file__)
        assert path.read_text() == check.__file__
""")
    result = prove(small_guard)
    assert result and "still pass" in result


def test_private_copy(
    small_guard: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    source = tmp_path / small_guard["file"]
    original = source.read_bytes()
    run = change._run
    barrier = Barrier(2, timeout=30)
    copies = set()

    def interrupt(src: Path, tests: list[str]) -> tuple[dict[str, bool], str]:
        if (src / "check.py").read_bytes() == original:
            return dict.fromkeys(tests, False), ""
        copies.add(src)
        barrier.wait()
        assert source.read_bytes() == original
        raise KeyboardInterrupt

    monkeypatch.setattr(change, "_run", interrupt)
    with ThreadPoolExecutor(2) as pool:
        runs = [pool.submit(prove, small_guard) for _ in range(2)]
        for future in runs:
            with pytest.raises(KeyboardInterrupt):
                future.result()
    assert len(copies) == 2 and not any(path.exists() for path in copies)
    assert source.read_bytes() == original
    monkeypatch.setattr(change, "_run", run)
    assert prove(small_guard) is None


def test_missing_selection(small_guard, monkeypatch, capsys):
    from tools.change import __main__ as cli

    # The function exists but pytest cannot find this combination of parameters.
    small_guard["red"] = ["tests/test_case.py::test_guard[absent]"]
    monkeypatch.setattr(cli, "read", lambda path: {"guard": [small_guard]})
    monkeypatch.setattr(cli, "problems", lambda card: [])
    assert cli.main(["prove", "example.toml"]) == 1
    assert "pytest stopped" in capsys.readouterr().out


def test_filtered_cases(small_guard: dict[str, Any], tmp_path: Path,
                        monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "tests/test_case.py"
    file.write_text(file.read_text().replace('"green"', '"hidden"')
                    + "\ndef test_neighbour(): pass\n")
    small_guard["red"] = ["tests/test_case.py::test_guard"]
    small_guard["green"] = ["tests/test_case.py::test_neighbour"]
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k 'not hidden'")
    result = prove(small_guard)
    assert result and "hidden" in result and "deselected" in result


def test_card_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                   capsys: pytest.CaptureFixture[str]) -> None:
    from tools.change import __main__ as cli

    monkeypatch.setattr(change, "ROOT", tmp_path)
    assert cli.main(["check", str(TEMPLATE)]) == 1
    assert "outside the repository" in capsys.readouterr().out
    monkeypatch.setattr(cli, "cards", lambda: [])
    assert cli.main(["check"]) == 1
    assert "no cards" in capsys.readouterr().out


def test_deleted_card(commit: Any, tmp_path: Path) -> None:
    start = commit("rules", "AGENTS.md", "changes/past.toml")
    (tmp_path / "changes/past.toml").unlink()
    commit("removed", "src/causeway/one.py")
    assert len(bare_commits(start)) == 1


def test_relative_guard(small_guard: dict[str, Any], tmp_path: Path) -> None:
    small_guard["file"] = str(tmp_path / "src/check.py")
    issue = prove(small_guard)
    assert issue and "relative" in issue


def test_overlapping_quote(small_guard: dict[str, Any], tmp_path: Path) -> None:
    (tmp_path / "src/check.py").write_text("active = 'aaa'\n")
    guard = {**small_guard, "line": "aa", "without": "b"}
    issue = next(change._guard_problems(guard), None)
    assert issue and "found 2 times" in issue


@pytest.mark.parametrize("broken", [True, False])
def test_lazy_fixture(small_guard: dict[str, Any], tmp_path: Path, broken: bool) -> None:
    file = tmp_path / "tests/test_case.py"
    file.write_text(file.read_text().replace("(case):", "(case, request):").replace(
        'assert active or case == "green"',
        'if case == "red": assert request.getfixturevalue("lazy")') + f"""
@pytest.fixture
def lazy():
    if {broken}:
        assert active
    return active
""")
    result = prove(small_guard)
    if broken:
        assert result and "fixture" in result
    else:
        assert result is None


def test_external_card(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.setattr(change, "ROOT", root)
    outside = tmp_path / "outside.toml"
    outside.write_text("name = 'outside'")
    link = root / "link.toml"
    link.symlink_to(outside)
    with pytest.raises(ValueError, match="outside the repository"):
        read(link)


def test_wrong_owner() -> None:
    assert change._same_problem("tools.change:NoSuchOwner._inside")


def test_right_owner() -> None:
    assert change._same_problem("tools.change:_inside") is None
    assert change._same_problem("tools.change:Missing") is not None


def test_nested_owner() -> None:
    assert change._same_problem("causeway.stores._sql:SqlStore.add_vote") is None
    assert change._same_problem("causeway.stores._sql:add_vote") is None
    assert change._same_problem("causeway.stores._sql:Other.SqlStore.add_vote")


def test_proof_workers(monkeypatch: pytest.MonkeyPatch) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from tools.change import __main__ as command

    def pool(workers: int) -> ThreadPoolExecutor:
        assert 1 <= workers <= 3
        return ThreadPoolExecutor(workers)

    monkeypatch.setattr(command, "ThreadPoolExecutor", pool)
    monkeypatch.setattr(command, "prove", lambda guard: None)
    assert command.main(["prove", "changes/change-proof.toml"]) == 0


def _assertions(root: Path) -> None:
    from causeway.conformance._results import run_tests

    (root / "test_cost.py").write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('amount', [3, 4])\n"
        "def test_cost(amount):\n    assert amount == 4\n"
    )
    node = "test_cost.py::test_cost"
    answers, _ = run_tests(root, [node])
    assert answers == {node + "[3]": True, node + "[4]": False}


def test_plain_assertions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "pytest.ini").write_text("[pytest]\naddopts=--assert=plain\n")
    monkeypatch.setenv("PYTHONOPTIMIZE", "1")
    _assertions(tmp_path)


def test_rewritten_assertions(tmp_path: Path) -> None:
    _assertions(tmp_path)


@pytest.mark.parametrize("point", ["collection_finish", "runtest_teardown", "sessionfinish"])
def test_interrupted_report(tmp_path: Path, point: str) -> None:
    from causeway.conformance._results import run_tests

    (tmp_path / "test_cost.py").write_text("def test_cost(): assert 4 == 4\n")
    hook = f"def pytest_{point}(): os._exit(9)"
    if point == "sessionfinish":
        hook = (
            "def pytest_sessionfinish(session):\n"
            "    if session.config.option.collectonly: return\n"
            "    path = session.config.getoption('--proof-report')\n"
            "    with open(path, 'w') as report: report.write('[[')"
        )
    (tmp_path / "conftest.py").write_text(
        f"import os, pytest\n@pytest.hookimpl(trylast=True)\n{hook}\n"
    )
    with pytest.raises(RuntimeError, match=r"pytest stopped|cannot read"):
        run_tests(tmp_path, ["test_cost.py::test_cost"])

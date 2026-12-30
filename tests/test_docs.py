"""The documentation is tested like code, because the old one was wrong in small ways.

Counts are current, examples run and print what the page shows, links go somewhere, and
every class, command and check that a page names exists.
"""

from __future__ import annotations

import argparse
import ast
import builtins
import importlib.util
import json
import re
import shlex
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"


def _load(name: str) -> ModuleType:
    """A script from ``docs/tools``, which is not a package."""
    if str(DOCS / "tools") not in sys.path:
        sys.path.append(str(DOCS / "tools"))
    spec = importlib.util.spec_from_file_location(name, DOCS / "tools" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


facts = _load("facts")
PAGES: list[Path] = list(facts.pages())
FENCE = re.compile(r"^```(\w*)([^\n]*)\n(.*?)^```$", re.M | re.S)
LINK = re.compile(r"(!?)\[((?:[^\[\]]|\[[^\]]*\])*)\]\(([^)\s]+)\)")


def name_of(page: Path) -> str:
    return str(page.relative_to(ROOT))


def prose(page: Path) -> str:
    """The page without its code blocks and hidden markers."""
    text = FENCE.sub("", page.read_text(encoding="utf-8"))
    return re.sub(r"<!--.*?-->", "", text, flags=re.S)


# -- true today -----------------------------------------------------------------


@pytest.mark.filterwarnings("default::ResourceWarning")
@pytest.mark.parametrize("page", PAGES, ids=name_of)
def test_counts_and_examples_are_current(page: Path) -> None:
    """Runs every example on the page. To repair: ``python docs/tools/facts.py``."""
    assert facts.refresh(page) == page.read_text(encoding="utf-8")


def test_the_check_notices_a_wrong_number_and_a_wrong_output(tmp_path: Path) -> None:
    page = tmp_path / "page.md"
    page.write_text(
        "<!-- fact:charts.count -->999<!-- /fact -->\n"
        "```python run\nprint(6 * 7)\n```\n\n```text output\n41\n```\n"
    )
    new = facts.refresh(page)
    assert "999" not in new and "\n42\n" in new


def test_an_id_may_differ_and_a_word_may_not() -> None:
    assert facts.same("done act_01ABCDEFG [PHI:abcdefghij]", "done act_01HIJKLMN [PHI:kjihgfedcb]")
    assert not facts.same("done act_01ABCDEFG", "refused act_01ABCDEFG")


def test_a_field_without_words_or_without_code_is_noticed(monkeypatch: pytest.MonkeyPatch) -> None:
    words = dict(facts._FIELDS["label"])
    monkeypatch.setitem(facts._FIELDS, "label", {**words, "colour": "Not read by anything"})
    with pytest.raises(RuntimeError, match="colour"):
        facts._field_table("label")
    del words["fallback"]
    monkeypatch.setitem(facts._FIELDS, "label", words)
    with pytest.raises(KeyError, match="fallback"):
        facts._field_table("label")


def test_charts_are_the_ones_the_script_draws() -> None:
    assert _load("charts").main(["--check"]) == 0


def test_the_states_chart_fails_when_a_move_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """It once read the moves after "started" from the table it was compared with."""
    charts = _load("charts")
    for before, after in {(a, row.target) for row in charts.TABLE for a in row.sources.split()
                          if a != "empty" and row.target != "=" and row.event != "conflict"}:
        fewer = tuple(row for row in charts.TABLE
                      if before not in row.sources.split() or after != row.target)
        with monkeypatch.context() as patch:
            patch.setattr(charts.action, "TABLE", fewer)
            with pytest.raises(ValueError, match="differ"):
                charts.states()


# -- links and pictures ---------------------------------------------------------


def _anchors(page: Path) -> set[str]:
    """The heading anchors GitHub makes."""
    found = set()
    for line in FENCE.sub("", page.read_text(encoding="utf-8")).splitlines():
        if match := re.match(r"#+ (.+)", line):
            text = re.sub(r"[^\w\- ]", "", match[1].lower())
            found.add(text.strip().replace(" ", "-"))
    return found


def _links(page: Path) -> Iterator[tuple[bool, str, str]]:
    for picture, text, target in LINK.findall(prose(page)):
        yield bool(picture), text, target
        if not picture and "](" in text:  # a picture inside a link
            yield from ((True, t, u) for _, t, u in LINK.findall(text))


@pytest.mark.parametrize("page", PAGES, ids=name_of)
def test_links_go_somewhere(page: Path) -> None:
    dead = []
    for _, _, target in _links(page):
        if target.startswith(("https://", "http://")):
            continue
        path, _, anchor = target.partition("#")
        file = (page.parent / path).resolve() if path else page
        if not _exists(file) or (anchor and anchor not in _anchors(file)):
            dead.append(target)
    assert dead == []


def _exists(file: Path) -> bool:
    return file.exists()


@pytest.mark.parametrize("page", PAGES, ids=name_of)
def test_pictures_can_be_read_without_seeing_them(page: Path) -> None:
    assert [target for picture, text, target in _links(page) if picture and len(text) < 60] == []


def test_every_chart_is_used_and_every_page_can_be_reached() -> None:
    targets = {
        (page.parent / target.partition("#")[0]).resolve()
        for page in PAGES
        for _, _, target in _links(page)
        if not target.startswith("http")
    }
    unseen = {*DOCS.rglob("*.svg"), *DOCS.rglob("*.md")} - targets
    assert sorted(map(name_of, unseen)) == []


# -- names ----------------------------------------------------------------------


@pytest.mark.parametrize("page", PAGES, ids=name_of)
def test_named_checks_and_rules_exist(page: Path) -> None:
    from causeway.conformance import STORE_CHECKS
    from causeway.conformance.catalogue import CHECKS
    from causeway.lint.catalogue import RULES

    known = {check.id for check in (CHECKS.values() if isinstance(CHECKS, dict) else CHECKS)}
    text = page.read_text(encoding="utf-8")
    named = set(re.findall(r"\bCW-[A-Z]+-\d+\b", text)) | set(re.findall(r"\bCWL\d{3}\b", text))
    assert named - known - set(STORE_CHECKS) - set(RULES) == set()


def _commands(page: Path) -> Iterator[str]:
    text = page.read_text(encoding="utf-8")
    for language, _, body in FENCE.findall(text):
        for line in re.sub(r"\\\n\s*", "", body).splitlines():  # a \ goes on with the line
            line = line.removeprefix("$ ").removeprefix("- run: ")
            if language in ("console", "yaml") and line.startswith("causeway "):
                yield line
    yield from (code for code in re.findall(r"`([^`]+)`", prose(page)) if code.startswith("cause"))


def _parsers(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return dict(action.choices)
    return {}


@pytest.mark.parametrize("page", PAGES, ids=name_of)
def test_named_commands_exist(page: Path) -> None:
    from causeway.cli import build_parser

    wrong = []
    for line in _commands(page):
        if not re.match(r"causeway [a-z]", line):
            continue
        parser, words = build_parser(), shlex.split(line.split(" | ")[0])[1:]
        if words[0] in ("evidence", "policy") and len(words) == 1:
            continue
        while words and (below := _parsers(parser)):
            if words[0] not in below:
                break
            parser, words = below[words[0]], words[1:]
        flags = {flag for action in parser._actions for flag in action.option_strings}
        if _parsers(parser) or {w for w in words if w.startswith("--")} - flags:
            wrong.append(line)
    assert wrong == []


def _identifiers() -> set[str]:
    """Every name the code defines, including tables created by the store."""
    from causeway.stores import MemoryStore

    names = set(dir(builtins)) | {"self", "json", "None", "True", "False"}
    with MemoryStore() as store, store._reading() as db:
        tables = db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        names.update(name for name, in tables)
    for folder in ("src", "apps", "skills", "docs/tools"):
        for path in (ROOT / folder).rglob("*.py"):
            names.add(path.stem)
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                match node:
                    case ast.FunctionDef() | ast.ClassDef() | ast.AsyncFunctionDef():
                        names.add(node.name)
                    case ast.arg() | ast.keyword():
                        names.add(str(node.arg))
                    case ast.Name():
                        names.add(node.id)
                    case ast.Attribute():
                        names.add(node.attr)
                    case ast.Constant() if isinstance(node.value, str) and " " not in node.value:
                        names.update(re.findall(r"\w+", node.value))
        for path in (ROOT / folder).rglob("*.json"):
            for word in re.findall(r'"([\w.]+)"', path.read_text(encoding="utf-8")):
                names.update(word.split("."))
    return names | {name.lower() for name in names if name.isupper()}  # enum members in JSON


NAMES = _identifiers()
OUTSIDE = {"crypto", "dev", "hipaa", "if", "null", "permit_clark", "usd", "Usd"}
"""Words in code marks that are not ours: examples of what someone else might write."""


@pytest.mark.parametrize("page", PAGES, ids=name_of)
def test_named_classes_and_functions_exist(page: Path) -> None:
    unknown = set()
    # Code that a page writes and runs proves its own names.
    ran = r"^```(?:python|json) (?:run|file|add).*?\n(.*?)^```"
    text = page.read_text(encoding="utf-8")
    own = set(re.findall(r"\w+", " ".join(re.findall(ran, text, re.M | re.S))))
    for code in re.findall(r"`([^`\n]+)`", prose(page)):
        if not re.fullmatch(r"[A-Za-z_][\w.]*(\(.*\))?", code) or code.startswith("your_app"):
            continue
        parts = re.findall(r"[A-Za-z_]\w*", code.split("(")[0])
        if re.search(r"\.(py|md|json|cjs|toml|pem|db|jsonl)$", code):
            continue
        unknown |= {part for part in parts if part not in NAMES | OUTSIDE | own}
    assert unknown == set()


def test_the_name_check_can_fail() -> None:
    assert "TransactionGuard" in NAMES
    assert not {"JsonlEvidenceLedger", "NoSuchThing"} & NAMES


# -- words ----------------------------------------------------------------------

@pytest.mark.parametrize(("page", "words"), [
    ("guides/say-something-to-a-customer.md", ("LimitScope.RESOURCE", "order", "refund")),
    ("guides/build-a-capability.md", ("RECORD", "require_human_approval")),
    ("how-it-works/decision.md", ("RECORD", "require_human_approval")),
    ("guides/build-a-capability.md", ("price", "discount", "rate", "minimum")),
    ("how-it-works/data.md", ("card", "redact_protected_fields", "token")),
])
def test_the_guide_explains_the_bound(page: str, words: tuple[str, ...]) -> None:
    paragraphs = prose(DOCS / page).split("\n\n")
    assert any(all(word in paragraph for word in words) for paragraph in paragraphs)


def test_the_quickstart_explains_keys_before_the_first_write() -> None:
    before, _, _ = (DOCS / "guides/quickstart.md").read_text().partition('key="request-1"')
    assert "across runs" in before and "requester" in before


NOT_HERE = {
    "\N{EM DASH}": "use a full stop",
    "robust": "say what it survives",
    "seamless": "say what the reader does",
    "leverage": "use",
    "compliant": "say which control supports what",
    "tamper-proof": "tamper-evident",
    "de-identified": "tokens are not de-identification",
}
ALLOWED = {
    "docs/guides/map-to-your-regulator.md": "**Is the audit log tamper-proof?** No.",
}
"""One sentence that has to name the word in order to deny it."""


@pytest.mark.parametrize("page", PAGES, ids=name_of)
def test_words_that_promise_too_much_are_absent(page: Path) -> None:
    text = page.read_text(encoding="utf-8").replace(ALLOWED.get(name_of(page), "\0"), "").lower()
    assert [f"{word}: {use}" for word, use in NOT_HERE.items() if word in text] == []


def test_the_exceptions_are_still_needed() -> None:
    for page, sentence in ALLOWED.items():
        assert sentence in (ROOT / page).read_text(encoding="utf-8")


def test_the_old_version_is_not_described_as_the_present_one() -> None:
    """0.1 names may appear only where the page is about 0.1."""
    old = re.compile(r"Platform\.local|invoke_tool|policy-simulate|verify-evidence|JsonlEvidence")
    about_the_past = {"CHANGELOG.md"}
    pages = [p for p in PAGES if name_of(p) not in about_the_past]
    assert [name_of(p) for p in pages if old.search(p.read_text(encoding="utf-8"))] == []


def test_profiles_and_pages_agree_on_the_words_for_coverage() -> None:
    used = {
        item["coverage"]
        for path in (ROOT / "src/causeway/profiles").glob("*/controls.json")
        for item in json.loads(path.read_text(encoding="utf-8"))["controls"]
    }
    page = (DOCS / "guides/map-to-your-regulator.md").read_text(encoding="utf-8").lower()
    assert all(f"**{word}**" in page for word in used)

"""Fill in every number, table and program output the documentation quotes.

    python docs/tools/facts.py            write them
    python docs/tools/facts.py --check    say what is out of date, change nothing

Three things in a page belong to this script:

* a value between ``<!-- fact:NAME -->`` and ``<!-- /fact -->``;
* the ``text output`` block after a ``python run`` block, which is what that code printed.
  The blocks of one page run in order and share their names, as a reader would run them;
* the lines under each ``$ command`` in a ``console run`` block.

A ``python file NAME`` block is written to that file, and ``python add NAME`` goes on with
it, for the blocks after it to use. ``json`` works too. A page with ``<!-- after: PAGE -->``
starts with the files of that page.

Nobody types a count by hand, so nobody can forget to change one.
"""

from __future__ import annotations

import contextlib
import importlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import types
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Sequence
from functools import partial
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"

FACT = re.compile(r"(<!-- fact:([\w.-]+) -->)(.*?)(<!-- /fact -->)", re.S)
BLOCKS = re.compile(
    r"(```python run\n(.*?)```\n)(?:(\s*```text output\n)(.*?)(```))?"
    r"|(```console run\n)(.*?)(```)"
    r"|```(?:python|json) (file|add) ([\w./]+)\n(.*?)```",
    re.S,
)
AFTER = re.compile(r"<!-- after: ([\w./-]+) -->")
"""A page that goes on from another one: it starts with the files that page made."""

VARIES = (
    (re.compile(r"\[([A-Z][A-Z_.]*):[a-z]{10}\]"), r"[\1:]"),
    (re.compile(r"\b(act|run|apr|dec|dlg|evt)[-_][0-9A-Za-z]{6,}\b"), r"\1"),
    (re.compile(r"\b20\d\d-\d\d-\d\d(T[\d:.+Z-]+)?"), "date"),
    (re.compile(r"\bin \d+(\.\d+)? ?(ms|s)\b"), "time"),
    (re.compile(r"\b[0-9a-f]{12,64}\b"), "digest"),
)
"""What differs between two honest runs. It is left as it was if nothing else changed."""

_FACTS: dict[str, Callable[[], str]] = {}


def fact(name: str) -> Callable[[Callable[[], str]], Callable[[], str]]:
    """Register the source of one value."""

    def keep(source: Callable[[], str]) -> Callable[[], str]:
        _FACTS[name] = source
        return source

    return keep


def table(head: tuple[str, ...], rows: Sequence[tuple[str, ...]]) -> str:
    """A Markdown table on lines of its own."""
    lines = [head, tuple("---" for _ in head), *rows]
    cells = ("| " + " | ".join(cell.replace("|", "\\|") for cell in line) + " |" for line in lines)
    return "\n\n" + "\n".join(cells) + "\n\n"


# -- the code -------------------------------------------------------------------


def _lines(folder: Path) -> int:
    return sum(
        1
        for path in folder.rglob("*.py")
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    )


@fact("src.lines")
def _src_lines() -> str:
    return f"{_lines(ROOT / 'src/causeway'):,}"


@fact("tests.count")
def _tests() -> str:
    found = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "tests"],
        cwd=ROOT, env=_env(), capture_output=True, text=True, check=False,
    )
    count = re.search(r"^(\d+) tests? collected", found.stdout, re.M)
    if count is None:
        raise RuntimeError(f"pytest could not collect the tests:\n{found.stdout[-1500:]}")
    return f"{int(count[1]):,}"


@fact("dependencies.count")
def _dependencies() -> str:
    import tomllib

    listed = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    count = len(listed["project"]["dependencies"])
    return "no" if count == 0 else str(count)


@fact("steps.entry.count")
def _entry() -> str:
    from causeway.gateway.transaction_guard import ENTRY_STEPS

    return str(len(ENTRY_STEPS))


@fact("steps.commit.count")
def _commit() -> str:
    from causeway.gateway.transaction_guard import COMMIT_STEPS

    return str(len(COMMIT_STEPS))


@fact("events.table")
def _events() -> str:
    from causeway.evidence import events

    kinds = sorted(
        value
        for name, value in vars(events).items()
        if name.isupper() and isinstance(value, str) and re.fullmatch(r"[a-z]+\.[a-z_]+", value)
    )
    rows = [(f"`{k}`", ", ".join(f"`{f}`" for f in sorted(events.open_fields(k)))) for k in kinds]
    return table(("Event", "What its open part may hold"), rows)


@fact("lint.count")
def _lint_count() -> str:
    from causeway.lint.catalogue import RULES

    return str(len(RULES))


@fact("lint.table")
def _lint_table() -> str:
    from causeway.lint.catalogue import RULES

    rows = [(f"`{name}`", rule.severity.name.lower(), rule.title) for name, rule in RULES.items()]
    return table(("Rule", "Kind", "What it finds"), rows)


# -- checks and commands --------------------------------------------------------


@fact("checks.count")
def _checks() -> str:
    from causeway.conformance.catalogue import CHECKS

    return str(len(CHECKS))


@fact("checks.table")
def _checks_table() -> str:
    from causeway.conformance.catalogue import CHECKS

    checks = CHECKS.values() if isinstance(CHECKS, dict) else CHECKS
    return table(
        ("Check", "What holds when it passes", "Without it, someone could"),
        [(f"`{c.id}`", c.title, c.without_it) for c in checks],
    )


# -- profiles and applications --------------------------------------------------


def _controls(profile: str) -> list[dict[str, object]]:
    path = ROOT / "src/causeway/profiles" / profile / "controls.json"
    found = json.loads(path.read_text(encoding="utf-8"))["controls"]
    assert isinstance(found, list)
    return found


_STATUS = {
    "in_force": "in force",
    "final_not_in_effect": "final, not in effect yet",
    "proposed": "proposed, not law",
    "guidance": "guidance",
    "industry_standard": "industry standard",
}


def _control_table(profile: str) -> str:
    rows = []
    for item in _controls(profile):
        shown: list[object] = []
        for kind in ("checks", "tests"):
            named = item.get(kind)
            shown += named if isinstance(named, list) else []
        proof = [f"`{name}`" for name in shown]
        rows.append(
            (
                str(item["source"]),
                _STATUS[str(item["status"])],
                str(item["coverage"]),
                ", ".join(proof) or "none",
            )
        )
    return table(("Source", "Status", "Coverage", "Shown by"), rows)


def _control_count(profile: str) -> str:
    return str(len(_controls(profile)))


def _label_table(profile: str) -> str:
    from causeway.profiles import load_profile

    sees = {"token": "a token", "withhold": "`[withheld]`"}
    rows = [
        (
            f"`{label.id}`",
            label.title,
            sees[label.fallback.value] if label.storable else "nothing: refused everywhere",
        )
        for label in load_profile(profile).labels.all()
    ]
    return table(("Label", "What it is", "What an uncleared model sees"), rows)


def _graph(app: str) -> str:
    module = importlib.import_module(f"apps.{app}.app")
    (workflow, *_) = module.build().workflows
    return f"\n\n```mermaid\n{workflow.as_mermaid().strip()}\n```\n\n"


for _profile in ("healthcare", "financial", "government"):
    fact(f"controls.{_profile}.table")(partial(_control_table, _profile))
    fact(f"labels.{_profile}.table")(partial(_label_table, _profile))
    fact(f"controls.{_profile}.count")(partial(_control_count, _profile))


@fact("controls.summary")
def _summary() -> str:
    rows = []
    for name in ("healthcare", "financial", "government"):
        count = Counter(str(item["coverage"]) for item in _controls(name))
        kinds = ("enforced", "supported", "organisation")
        rows.append((f"`{name}`", *(str(count[kind]) for kind in kinds)))
    return table(("Profile", "Enforced", "Supported", "Your organisation"), rows)


def _scenes(app: str) -> str:
    """How many scenes an application's story has, counted in what it prints."""
    out = _shell(f"python -m apps.{app}.scenarios")
    return str(len(re.findall(r"^ ?\d+\. ", out, re.M)))


for _app in ("patient_access", "client_service", "benefits_casework"):
    fact(f"graph.{_app}")(partial(_graph, _app))
    fact(f"scenes.{_app}")(partial(_scenes, _app))


@fact("decisions.table")
def _decisions() -> str:
    rows = []
    for path in sorted((DOCS / "decisions").glob("0*.md")):
        text = path.read_text(encoding="utf-8")
        title = text.splitlines()[0].removeprefix("# ")
        number, name = title.split(" ", 1)
        status = re.search(r"\*\*Status:\*\* (.+)", text)
        rows.append((f"[{number}]({path.name})", name, status[1] if status else ""))
    return table(("", "Decision", "Status"), rows)


@fact("production.table")
def _production() -> str:
    """What each profile asks before it starts in production, read from the profiles."""
    from causeway.profiles import load_profile

    names = ("general", "healthcare", "financial", "government")
    needs = [load_profile(name).requirements for name in names]

    def row(what: str, each: Sequence[bool | str]) -> tuple[str, ...]:
        said = {True: "refused", False: "allowed"}
        return (what, *(cell if isinstance(cell, str) else said[cell] for cell in each))

    def regions(allowed: Collection[str]) -> bool | str:
        return f"refused unless {', '.join(sorted(allowed))}" if allowed else False

    return table(
        ("", *(f"`{name}`" for name in names)),
        [
            row("A store that does not survive a restart", [n.durable_store for n in needs]),
            row("A signing key that is shared", [n.asymmetric_signer for n in needs]),
            row("The offline judge", [n.forbid_offline_judge for n in needs]),
            row("A model that is not validated", [n.validated_models for n in needs]),
            row("A model in another region", [regions(n.model_residency) for n in needs]),
            row(
                "A model with an agreement missing",
                [
                    "gets tokens only" if n.agreements_by_label else bool(n.model_agreements)
                    for n in needs
                ],
            ),
            row("A use case past its review date", [True] * len(needs)),
        ],
    )


@fact("charts.count")
def _charts() -> str:
    return str(len(list((DOCS / "charts").glob("*.svg"))))


@fact("sources.date")
def _as_of() -> str:
    path = ROOT / "src/causeway/profiles/healthcare/controls.json"
    return str(json.loads(path.read_text(encoding="utf-8"))["as_of"])


# -- running what a page shows --------------------------------------------------


def _env() -> dict[str, str]:
    here = str(Path(sys.executable).parent)
    return {
        **os.environ,
        "PATH": here + os.pathsep + os.environ.get("PATH", ""),
        "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), str(ROOT)]),
        "PYTHONDONTWRITEBYTECODE": "1",
        "COLUMNS": "100",
        "NO_COLOR": "1",
    }


def _shell(command: str, folder: Path = ROOT) -> str:
    """What a command prints, errors included, whatever it exits with."""
    ran = subprocess.run(
        command, shell=True, cwd=folder, env=_env(), check=False, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=600,
    )
    return ran.stdout


def same(old: str, new: str) -> bool:
    """Whether two outputs differ only in ids, tokens and dates."""

    def plain(text: str) -> str:
        for pattern, short in VARIES:
            text = pattern.sub(short, text)
        return "\n".join(line.rstrip() for line in text.strip().splitlines())

    return plain(old) == plain(new)


def missing_part(code: str) -> str | None:
    """A part of the project this code needs and this checkout does not have."""
    needs = {
        "causeway ": "causeway.cli.check",
        "causeway.conformance": "causeway.conformance",
        "causeway.adapters": "causeway.adapters",
        "apps.sparring_partner": "apps.sparring_partner",
    }
    for text, module in needs.items():
        in_console = text != "causeway " or re.search(r"^\$ causeway ", code, re.M)
        if text in code and in_console and not _has(module):
            return module
    return None


def _has(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except ModuleNotFoundError:
        return False


def _write(match: re.Match[str]) -> None:
    """A ``file`` block starts a file, and an ``add`` block goes on with it."""
    path, start = Path(match[10]), match[9] == "file"
    if start == path.is_file():
        raise RuntimeError(f"{path} {'is there already' if start else 'was never started'}")
    before = "" if start else path.read_text(encoding="utf-8") + "\n\n"
    path.write_text(before + match[11], encoding="utf-8")


def _run_blocks(page: Path, text: str) -> str:
    """Do what a reader would do: run the page's blocks in order, in one empty folder."""
    module = types.ModuleType("docs_" + page.stem.replace("-", "_"))
    sys.modules[module.__name__] = module  # dataclasses look their module up there
    space = module.__dict__

    def python(match: re.Match[str]) -> str:
        block, code, opening, old, closing = match.group(1, 2, 3, 4, 5)
        printed = io.StringIO()
        code = "\n" * text.count("\n", 0, match.start(2)) + code  # so errors name the line
        with contextlib.redirect_stdout(printed):
            exec(compile(code, str(page), "exec", dont_inherit=True), space)
        new = printed.getvalue().rstrip() + "\n"
        if opening is None:
            if new.strip():
                raise RuntimeError(f"{page.name}: a block prints and has no output block")
            return str(block)
        return f"{block}{opening}{old if same(old, new) else new}{closing}"

    def console(match: re.Match[str]) -> str:
        opening, body, closing = match.group(6, 7, 8)
        parts = re.split(r"^(\$ .*)\n", body, flags=re.M)
        shown = ""
        for command, old in zip(parts[1::2], parts[2::2], strict=True):
            new = _shell(command[2:], Path.cwd()).strip("\n") + "\n"
            shown += command + "\n" + (old if same(old, new) else new)
        return f"{opening}{shown}{closing}"

    def run(match: re.Match[str]) -> str:
        if match[9]:
            _write(match)
            return match[0]
        return python(match) if match[1] else console(match)

    before = Path.cwd()
    with tempfile.TemporaryDirectory() as folder:
        # A page may write files, such as a store. They do not belong in the repository.
        os.chdir(folder)
        sys.path.insert(0, folder)
        try:
            for earlier in AFTER.findall(text):
                for match in BLOCKS.finditer((page.parent / earlier).read_text(encoding="utf-8")):
                    if match[9]:
                        _write(match)
            return BLOCKS.sub(run, text)
        finally:
            for name, loaded in list(sys.modules.items()):
                if str(getattr(loaded, "__file__", None) or "").startswith(folder):
                    del sys.modules[name]  # the next page may write a file of that name
            sys.path.remove(folder)
            os.chdir(before)


def refresh(page: Path) -> str:
    """The text a page should have."""
    text = page.read_text(encoding="utf-8")

    def fill(match: re.Match[str]) -> str:
        opening, name, _, closing = match.groups()
        if name not in _FACTS:
            raise KeyError(f"{page.name} asks for a fact nobody provides: {name}")
        if name.startswith("checks.") and not _has("causeway.conformance"):
            return match[0]
        return opening + value(name) + closing

    text = FACT.sub(fill, text)
    code = "\n".join(match[0] for match in BLOCKS.finditer(text))
    if not code:
        return text
    absent = missing_part(code)
    if absent is not None:
        print(f"{page.relative_to(ROOT)}: not run, this checkout has no {absent}")
        return text
    return _run_blocks(page, text)


_known: dict[str, str] = {}


def value(name: str) -> str:
    """One fact, worked out once."""
    if name not in _known:
        _known[name] = _FACTS[name]()
    return _known[name]


def pages() -> Iterator[Path]:
    """Every page this script looks after."""
    yield ROOT / "README.md"
    yield ROOT / "CHANGELOG.md"
    yield from sorted(DOCS.rglob("*.md"))


def main(arguments: list[str]) -> int:
    """Write the values, or only report the pages that are out of date."""
    sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
    check, names = "--check" in arguments, [a for a in arguments if not a.startswith("-")]
    stale = []
    for page in pages():
        if names and not any(name in str(page) for name in names):
            continue
        new = refresh(page)
        if new != page.read_text(encoding="utf-8"):
            stale.append(str(page.relative_to(ROOT)))
            if not check:
                page.write_text(new, encoding="utf-8")
    print(("out of date: " if check else "updated: ") + (", ".join(stale) or "nothing"))
    return 1 if check and stale else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

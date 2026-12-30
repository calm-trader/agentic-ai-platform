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

import ast
import contextlib
import dataclasses
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
import types
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Sequence
from functools import cache, partial
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]  # this checkout, not an installed one

from causeway.contracts.identity import DataClass  # noqa: E402
from causeway.contracts.labels import Fallback  # noqa: E402
from causeway.contracts.policy import Obligation  # noqa: E402
from causeway.contracts.risk import Touches  # noqa: E402
from causeway.policy.pack import PackKind, RuleEffect  # noqa: E402
from causeway.profiles import ControlStatus, Coverage  # noqa: E402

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


@fact("purposes.table")
def _purposes() -> str:
    from causeway.profiles import available_profiles, load_profile

    return table(("Profile", "Write this purpose", "Meaning", "Under"), [
        (name, f"`{purpose.id}`", purpose.title, purpose.parent or "")
        for name in available_profiles() for purpose in load_profile(name).purposes.all()
    ])


@fact("records.tables")
def _records() -> str:
    from tools.action_boundary import OWNERS

    names = {
        "action": "Action, delivery and check",
        "approval": "Approval or review",
        "run": "Run and workflow",
        "model": "Model call",
        "release": "Release",
        "signin": "Sign-in",
        "custody": "Retention, hold and disposal",
    }
    sections = []
    for kind, owner in OWNERS.items():
        rule = importlib.import_module(owner)
        path = owner.replace(".", "/")
        rows = [
            (row.sources, row.event, "Same" if row.target == "=" else row.target,
             row.requires, row.sentence)
            for row in rule.TABLE
        ]
        sections.append(
            f"### {names[kind]}\n\n"
            f"[`{owner}.{rule.apply.__name__}`](../../src/{path}.py)"
            + table(("From", "Event", "To", "Requires", "What happens"), rows)
        )
    return "\n\n" + "".join(sections)


@fact("records.writers")
def _writers() -> str:
    from tools.action_boundary import WRITERS

    details = {
        "switches": ("switches", "Operators stop or enable a scope. A start checks for its row."),
        "settings": ("settings", "Operators set the schedule. Custody reads the recorded terms."),
        "holds": ("holds", "A records officer sets or lifts one hold. Custody checks all of them."),
        "marks": ("run_labels, run_classes", "The guard records what a run saw and when. "
                  "A later check uses the latest time."),
        "backup": ("SQLite file header", "The backup command marks the copy. "
                   "An operator must enable it before work starts."),
        "pages": ("search index in memory", "The publisher supplies the page. "
                  "Search checks the source and the reader each time."),
        "withdrawal": ("events", "An authorised person withdraws a citation. "
                       "Search leaves it out from then on."),
        "notes": ("run memory", "A run and its helpers share notes. "
                  "Recall checks the run, subject, expiry and data class."),
        "vaults": ("run memory", "The guard keeps the run's private token map. "
                   "Only that run can resolve a token."),
        "keys": ("signer in memory", "The key custodian chooses the signing key. "
                 "Earlier keys still check earlier signatures."),
    }
    rows = []
    for kind, writer in WRITERS.items():
        location, reason = details[kind]
        path = writer.rsplit(".", 1)[0].replace(".", "/")
        rows.append((kind, location, f"[`{writer}`](../../src/causeway/{path}.py)", reason))
    return table(("Record", "Where", "One writer", "Who uses it and why one writer suffices"), rows)


@fact("action.table")
def _action_table() -> str:
    from causeway.life.action import TABLE

    rows = [
        (", ".join(f"`{state}`" for state in row.sources.split()), f"`{row.event}`",
         "Same" if row.target == "=" else f"`{row.target}`", row.requires, row.sentence,
         row.advice.value if row.advice else "")
        for row in TABLE
    ]
    return table(("From", "Event", "To", "Requires", "What happens", "Advice"), rows)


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

    mixed = {"CWL204", "CWL216", "CWL219"}
    rows = [(f"`{name}`", "error or warning" if name in mixed else rule.severity.name.lower(),
             rule.title) for name, rule in RULES.items()]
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
    """The drawing module checks the edges against each app's workflow."""
    sector, alt = {
        "patient_access": (
            "healthcare",
            "The desk either passes the request to a person or releases the sections "
            "and closes the request.",
        ),
        "client_service": (
            "financial",
            "Opening a dispute can lead straight to a message or go through credit "
            "first. Both routes end after the message.",
        ),
        "benefits_casework": (
            "government",
            "The case can end with a request for evidence. Otherwise a draft goes "
            "to a caseworker or on to issue.",
        ),
    }[app]
    return f"\n\n![{alt}](../charts/flow-{sector}.svg)\n\n"


@fact("daily.runs")
def _daily_runs() -> str:
    from causeway.sdk.app import Daily

    return f"{Daily().runs:,}"


@fact("daily.tokens")
def _daily_tokens() -> str:
    from causeway.sdk.app import Daily

    return f"{Daily().model_tokens:,}"


@fact("model.rest.failures")
def _rest_failures() -> str:
    from causeway.gateway.model_gateway import FAILURES_BEFORE_REST

    return str(FAILURES_BEFORE_REST)


@fact("model.rest.seconds")
def _rest_seconds() -> str:
    from causeway.gateway.model_gateway import REST_SECONDS

    return str(REST_SECONDS)


@fact("address.hours")
def _address_hours() -> str:
    from causeway.stores._sql import _ADDRESS_WINDOW

    return f"{_ADDRESS_WINDOW.total_seconds() / 3600:g}"


@fact("proposal.minutes")
def _proposal_minutes() -> str:
    from causeway.gateway.transaction_guard import PROPOSAL_LEASE

    return f"{PROPOSAL_LEASE.total_seconds() / 60:g}"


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
            row("A model with an agreement missing", [bool(n.model_agreements) for n in needs]),
            row("A use case past its review date", [True] * len(needs)),
        ],
    )


@cache
def _failures() -> tuple[dict[str, Any], ...]:
    path = ROOT / "src/causeway/failures/cases.toml"
    return tuple(tomllib.loads(path.read_text(encoding="utf-8"))["case"])


def _failure_table(kind: str) -> str:
    rows = []
    for case in _failures():
        if case["class"] == kind:
            source = f"[{case['kind']}]({case['source']}), {case['date']}"
            said = "" if case["source_status"] != "not opened" else " We could not open the source."
            rows.append((case["id"], f"{case['what']} ({source}){said}", case["after"]))
    return table(("", "What the source says", "Where Causeway stops it"), rows)


for _name, _kind in (("stopped", "stopped"), ("part", "in part"), ("rest", "not reached")):
    fact(f"failures.{_name}.table")(partial(_failure_table, _kind))
    fact(f"failures.{_name}.count")(partial(
        lambda kind: str(sum(case["class"] == kind for case in _failures())), _kind
    ))


@fact("failures.count")
def _failure_count() -> str:
    return str(len(_failures()))


@fact("charts.count")
def _charts() -> str:
    return str(len(list((DOCS / "charts").glob("*.svg"))))


@fact("sources.date")
def _as_of() -> str:
    path = ROOT / "src/causeway/profiles/healthcare/controls.json"
    return str(json.loads(path.read_text(encoding="utf-8"))["as_of"])


# -- the fields of a profile and a pack -----------------------------------------

_FIELDS = {
    "profile": {
        "id": "Its name. A packaged profile has the name of its folder",
        "title": "What people call it",
        "version": "Yours to raise. It is on record with each decision's rules",
        "effective_from": "The day it starts to apply. Nothing checks it",
        "labels": "The kinds of protected data. A label that is not here is an error",
        "general_facts": "Facts that are not about one record. They never allow a change alone",
        "detectors": "Which label a pattern found in text belongs to",
        "purposes": "Why somebody may use data or act. A run names one",
        "retention": "How long each class of record is kept",
        "default_retention": "The class for a record that no rule classified. One of `retention`",
        "requirements": "What must be there before `production` starts",
        "run_limits": "The most a run may use, such as `max_model_calls` and `max_model_tokens`. "
        "A run gets this when its caller asks for nothing, and never more",
        "impact_classes": "The words a `UseCase` may use for its impact",
        "notes": "For the reader. Decides nothing",
    },
    "label": {
        "id": "What capabilities, rules and models call it",
        "title": "What it is, in words",
        "min_class": "How sensitive it is at least. Delegations and models can be bounded by it",
        "fallback": "What a model without clearance sees: a token it can pass on, or `[withheld]`",
        "storable": "`false` refuses the value everywhere and keeps it nowhere",
        "obligations": "Added to every action that touches the label",
        "marking": "The banner for documents with this data. Your code prints it, nothing checks",
        "source": "The control behind it. An `id` in `controls.json`",
    },
    "purpose": {
        "id": "What a run and a rule call it",
        "title": "What it is, in words",
        "parent": "A wider purpose, which must be in the list. A deny for it covers this one too",
        "basis": "The legal or other basis. For the reader",
    },
    "retention": {
        "id": "What `retention_class` and `default_retention` name",
        "title": "What it is, in words",
        "days": "The shortest time. `null` means nobody decided, and nothing is disposed of",
        "source": "Where the period comes from. Text, not a control id",
        "minimum": "The period as the source words it",
        "note": "For the reader",
    },
    "requirements": {
        "durable_store": "Refuse a store in memory",
        "asymmetric_signer": "Refuse a signing key that is shared",
        "validated_models": "Refuse a model whose card shows no validation",
        "model_agreements": (
            "Agreements a model needs, or production does not start. By label: without one it "
            "gets tokens for that label"
        ),
        "model_residency": "Where a model may run. Empty means anywhere",
        "forbid_offline_judge": "Refuse the stand-in judge",
    },
    "control": {
        "id": "What labels and rules cite in `source`",
        "source": "The citation, as a lawyer would look it up",
        "title": "Its short name",
        "requirement": "What it asks, in your words",
        "status": "Whether it binds anyone today",
        "status_date": "The day somebody last checked that",
        "url": "Where to read it. Must start with `https://`",
        "coverage": "Who does it. `enforced` needs a check, `organisation` may not name one",
        "you_must": "What people still have to do. Never empty",
        "mechanism": "What the software does. Needed unless `organisation`",
        "checks": "Conformance checks or tests that show it",
        "evidence": "Which events an auditor can look at",
        "facts": "The facts this rests on. A check proves it only on an action that asks for one",
    },
    "pack": {
        "kind": "Who may do what with it. A profile's pack is a `guardrail`",
        "name": "Its name. Two versions are compared by it",
        "version": "On record with each decision",
        "description": "For the reader",
        "owns_domains": "A domain pack needs it and may allow only there. A guardrail has none",
        "rules": "See the next table. May be empty",
        "no_person": "Waivers: this capability runs without the person it would ask, and needs a "
        "fact. Each has an owner, a reason and an end date. Domain pack only",
        "hard_deny_capabilities": "Never run by an agent, whatever a rule says",
        "tier_posture": "What each tier demands, by its number. Guardrail only",
        "thresholds": "Where a signal starts to matter. Guardrail only",
    },
    "rule": {
        "id": "Its name in the record and in a diff",
        "effect": "`allow` permits, `deny` refuses and wins, `require` only adds",
        "capabilities": "Matches these. An `allow` must name them",
        "principal_roles": "Matches a person with any of these. A misspelled role matches nobody",
        "purposes": "Matches these. `deny` and `require` cover what is under them too",
        "domains": "Matches the capability's domain",
        "labels": "`allow`: every label of the action is listed. Otherwise: any of them is",
        "amount_over": "Matches a larger amount. Not in an `allow`",
        "risk_tier_at_least": "Matches this tier and above. Not in an `allow`",
        "touches": "Matches an action that touches any of these",
        "min_auth_strength": "Demands this sign-in",
        "obligations": "Demands these",
        "facts": "A system must say yes, and not too long ago. No age means any age",
        "unless": "One fact. A fresh yes skips only this `require` rule's facts. "
        "Ask for a person in a separate rule",
        "waivable_facts": "Which of its facts a declared emergency skips",
        "permitted_fields": "The output fields that stay visible. An empty list hides all",
        "retention_class": "How long to keep the record. One of the profile's",
        "reason_code": "The exact reason on record. Only on a `deny`",
        "disclose_reason": "Let the caller see it. A reason can be a leak",
        "description": "Your rule, read aloud",
        "source": "The control behind it. In a profile, an `id` in `controls.json`",
    },
    "posture": {
        "obligations": "Demanded from every action of the tier",
        "min_auth_strength": "The sign-in every action of the tier needs",
        "requires_attested_workload": "The program must have proved what it is",
        "review_queue": "For the reader. An approval goes to the queue of the capability",
    },
}
"""What each field is for. The code supplies the names, the values and the defaults, and a
field that is in one of the two and not in the other stops the script."""

_READERS = {
    "profile": ("profiles/__init__.py", "_load"),
    "label": ("profiles/__init__.py", "_read_label"),
    "purpose": ("profiles/__init__.py", "_read_purpose"),
    "retention": ("profiles/__init__.py", "_read_retention"),
    "requirements": ("profiles/__init__.py", "_read_requirements"),
    "control": ("profiles/controls.py", "_read_control"),
    "pack": ("policy/pack.py", "read_pack"),
    "rule": ("policy/pack.py", "_read_rule"),
    "posture": ("policy/pack.py", "_read_posture"),
}

_VALUES = {
    "strict.name": "a name",
    "strict.text": "text",
    "strict.optional_text": "text",
    "strict.day": "a date",
    "strict.boolean": "`true` or `false`",
    "strict.amount": 'an amount as text, such as `"500"`',
    "agreements": "a list of names, may be empty, or an object from label to names",
    "_read_tier": "0 to 5",
    "_read_fact": "objects such as `{\"name\": \"consent.active\", \"max_age_seconds\": 60}`",
    "_read_requirements": "an object, below",
    "_read_postures": "an object from tier to posture, below",
    "_read_thresholds": "an object, below",
}


def _allowed(reader: ast.expr, local: dict[str, ast.expr]) -> str:
    """What a field may hold, read from the function that reads it."""
    from causeway.contracts.identity import AuthStrength

    text = ast.unparse(reader)
    if text in _VALUES:
        return _VALUES[text]
    if text == "_read_auth":
        return ", ".join(f"`{item.name.lower()}`" for item in AuthStrength)
    if isinstance(reader, ast.Name) and reader.id in local:
        return _allowed(local[reader.id], local)
    if isinstance(reader, ast.Name) and reader.id.startswith("_read_"):
        return "objects, below"
    if isinstance(reader, ast.Call):
        kind, inner = ast.unparse(reader.func), reader.args[0]
        if kind == "strict.enumeration":
            members = {
                item.__name__: item
                for item in (
                    ControlStatus, Coverage, DataClass, Fallback, Obligation, PackKind, RuleEffect,
                    Touches,
                )
            }[ast.unparse(inner)]
            if members is Obligation:
                return "[obligations](#obligations)"
            values = [str(item.value) for item in members if item is not PackKind.COMPOSED]
            return ", ".join(f"`{value}`" for value in values)
        if kind == "strict.integer":
            return f"a whole number from {ast.unparse(inner)}"
        if kind == "strict.optional":
            return _allowed(inner, local) + ", or `null`"
        if kind == "strict.map_of":
            if ast.unparse(inner).startswith("strict.integer"):
                return f"an object from name to {_allowed(inner, local)}"
            return "an object from detector to label"
        if kind in ("strict.list_of", "strict.set_of"):
            said = _allowed(inner, local)
            said = "names" if said == "a name" else said
            empty = any(
                word.arg == "allow_empty" and ast.unparse(word.value) == "True"
                for word in reader.keywords
            )
            return f"a list of {said}" + (", may be empty" if empty else "")
    raise RuntimeError(f"no words for what {text} accepts")


def _field_table(part: str) -> str:
    file, function = _READERS[part]
    tree = ast.parse((ROOT / "src/causeway" / file).read_text(encoding="utf-8"))
    (body,) = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == function]
    local = {
        target.id: node.value
        for node in ast.walk(body)
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    calls = [
        node
        for node in ast.walk(body)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and ast.unparse(node.func) in ("obj.need", "obj.get")
    ]
    calls.sort(key=lambda node: node.lineno)
    said, rows = dict(_FIELDS[part]), []
    for call in calls:
        name, reader = ast.literal_eval(call.args[0]), call.args[1]
        needed = ast.unparse(call.func) == "obj.need"
        rows.append(
            (
                f"`{name}`",
                "needed" if needed else _default(call.args[2]),
                _allowed(reader, local),
                said.pop(name),
            )
        )
    if said:
        raise RuntimeError(f"{part}: the code does not read {sorted(said)}")
    return table(("Field", "Default", "Allowed", "What it does"), rows)


def _default(node: ast.expr) -> str:
    text = ast.unparse(node)
    if text in ("True", "False"):
        return f"`{text.lower()}`"
    if "." in text:
        return f"`{text.rsplit('.', 1)[1].lower()}`"
    return "none"


for _part in _READERS:
    fact(f"fields.{_part}")(partial(_field_table, _part))


@fact("fields.thresholds")
def _thresholds() -> str:
    from causeway.policy.pack import FLOORS, Thresholds

    does = {
        "injection_deny": "Refuse at this chance of an injection, or above",
        "egress_deny": "Refuse at this chance that data leaves above its class",
        "board_block_review": "Ask a person at this level of concern from the board",
        "min_decision_confidence": "Ask a person when the board is less sure than this",
        "groundedness_floor": "Ask a person when a text has less support in its sources",
        "anomaly_review": "Ask a person at this level of anomaly",
        "step_up_max_age_seconds": "A fresh sign-in is fresh for this long",
    }
    rows = [
        (
            f"`{item.name}`",
            str(item.default),
            "higher" if item.name in FLOORS else "lower",
            does[item.name],
        )
        for item in dataclasses.fields(Thresholds)
    ]
    return table(("Field", "Default", "Stricter is", "What it does"), rows)


@fact("obligations.table")
def _obligations() -> str:
    does = {
        "require_human_approval": "A person who did not ask must agree",
        "require_dual_control": "Two different people must agree",
        "require_step_up_auth": "The requester signed in again a few minutes ago",
        "require_attested_workload": "The program must have proved what it is",
        "require_idempotency_key": "The call must bring a key",
        "require_compensation_declared": "The capability must name its undo",
        "verify_after_execute": "The verifier must confirm that it happened",
        "emit_enhanced_evidence": "The protected record also holds the output and the facts",
        "redact_protected_fields": "Labelled output comes back as tokens, or is withheld",
        "require_separation_of_duties": (
            "The requester did none of the capability's `conflicts_with` on this record"
        ),
        "record_disclosure": "Write who received whose data",
        "retain_as_record": "Keep it for the time of the rule's `retention_class`",
    }
    rows = [(f"`{item.value}`", does[item.value]) for item in Obligation]
    return table(("Obligation", "What the guard then does"), rows)


@fact("detectors.list")
def _detectors() -> str:
    from causeway.protect.detect import Detector

    return ", ".join(f"`{item.value}`" for item in Detector)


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
    check, names = "--check" in arguments, [a for a in arguments if not a.startswith("-")]
    stale = []
    chosen = [p for p in pages() if not names or any(name in str(p) for name in names)]
    if not chosen:
        print("no page matches: " + ", ".join(names))
        return 2
    for page in chosen:
        new = refresh(page)
        if new != page.read_text(encoding="utf-8"):
            stale.append(str(page.relative_to(ROOT)))
            if not check:
                page.write_text(new, encoding="utf-8")
    print(("out of date: " if check else "updated: ") + (", ".join(stale) or "nothing"))
    return 1 if check and stale else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

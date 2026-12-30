"""Shared plumbing of the Causeway skills: load an app, report findings, set the exit code.

Copy this file from causeway-release-gate when packaging each skill on its own.
``tests/test_skills_layout.py`` keeps the copies identical. Anything that may be named
differently in another Causeway version is reached through this file only.
"""

from __future__ import annotations

import argparse
import importlib
import json
import subprocess
import sys
from collections.abc import Callable, Collection, Mapping, Sequence, Set
from contextlib import ExitStack, redirect_stdout
from dataclasses import asdict, dataclass, fields, is_dataclass
from functools import partial
from pathlib import Path
from typing import Any

import causeway
from causeway.canonical import canonical_json, digest
from causeway.cli import CommandParser
from causeway.cli.loading import CannotRun, load_opener
from causeway.conformance import assessment
from causeway.conformance._results import checked as _checked
from causeway.conformance.assessment import NOT_CHECKED as NOT_CHECKED
from causeway.conformance.assessment import PASSED as PASSED
from causeway.errors import CausewayError
from causeway.policy import strict
from causeway.policy.people import always_asked
from causeway.registry.capability import Capability, CapabilityRegistry
from causeway.registry.code import code_digest
from causeway.sdk.app import AppSpec
from causeway.sdk.platform import Platform

"""Exit codes. A check that could not run is never reported as a pass."""


MINIMUM_ATTACKS = 3


class CannotCheck(Exception):
    """The check has no answer: a file is missing, or the app does not load."""


def checked(root: Path, nodes: list[str], *, attacks: Path | None = None):
    try:
        return _checked(root, nodes, attacks=attacks)
    except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        raise CannotCheck(str(exc)) from exc


class Refused(CannotCheck):
    """Causeway itself refused the app. That is an answer, and it is no."""


@dataclass(frozen=True)
class Finding:
    """One thing that is wrong, or that a person must look at."""

    code: str
    where: str
    problem: str
    fix: str
    blocks: bool = True
    incomplete: bool = False


def parser(description: str) -> argparse.ArgumentParser:
    """A parser with the option every check has."""
    made = CommandParser(description=description)
    made.add_argument("--json", action="store_true", help="print the result as JSON")
    return made


def _close(platform: Platform) -> None:
    with redirect_stdout(sys.stderr):
        platform.close()


def load(reference: str) -> Any:
    """Import ``module:name`` from the current directory, and call it unless it is the app.

    This runs the team's own code. Do it where the app may safely start.
    """
    module_name, _, name = reference.partition(":")
    if not module_name or not name:
        raise CannotCheck(f"{reference!r} is not module:name")
    if str(Path.cwd()) not in sys.path:
        sys.path.insert(0, str(Path.cwd()))
    try:
        with redirect_stdout(sys.stderr):
            made = getattr(importlib.import_module(module_name), name)
            if isinstance(made, (AppSpec, Platform)):
                return made
            loaded = made()
        if isinstance(loaded, Platform):
            _opened.callback(_close, loaded)
        return loaded
    except CausewayError as exc:
        raise Refused(f"Causeway refuses to load {reference}: {exc}") from exc
    except (Exception, SystemExit) as exc:
        raise CannotCheck(f"{reference} does not load: {type(exc).__name__}: {exc}") from exc


def read_json(path: Path) -> Any:
    """Read without discarding duplicate answers."""
    try:
        return strict.read_json(path)
    except CausewayError as exc:
        raise CannotCheck(str(exc)) from exc


def load_app(reference: str) -> AppSpec:
    """Load an ``AppSpec``."""
    spec = load(reference)
    if not isinstance(spec, AppSpec):
        raise CannotCheck(f"{reference} returned {type(spec).__name__}, not an AppSpec")
    return spec


def entry_of(reference: str) -> Path | None:
    """The file ``--app`` points at, once loaded. The linter must have read it."""
    file = getattr(sys.modules.get(reference.partition(":")[0]), "__file__", None)
    return Path(file) if file else None


def sources_of(spec: AppSpec, given: Sequence[str]) -> list[str]:
    """The files to lint: what was named, or the packages the handlers live in."""
    if given:
        return list(given)
    found = set()
    for capability in spec.capabilities:
        if capability.handler is None:  # R5: there is nothing to read
            continue
        file = sys.modules[capability.handler.__module__].__file__
        if file:
            found.add(str(Path(file).parent))
    return sorted(found)


def release_id(spec: AppSpec) -> str:
    """Keep the build and policy together with callback arguments such as partials."""
    build = code_digest(spec, CapabilityRegistry(spec.capabilities))
    return digest({
        "causeway": causeway.__version__,
        "build": build.all,
        "capabilities": _plain(spec.capabilities),
        "workflows": _plain(spec.workflows),
    })


def _plain(value: Any) -> Any:
    """What somebody declared, as plain data that is the same in every process."""
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, type) or hasattr(value, "__qualname__"):
        return f"{value.__module__}.{value.__qualname__}"
    if is_dataclass(value):
        return {item.name: _plain(getattr(value, item.name)) for item in fields(value)}
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, Set):
        return sorted((_plain(item) for item in value), key=canonical_json)
    if isinstance(value, Sequence):
        return [_plain(item) for item in value]
    if isinstance(value, partial):
        return [_plain(value.func), _plain(value.args), _plain(value.keywords)]
    if callable(getattr(value, "all", None)):  # the labels and the purposes of a profile
        return _plain(value.all())
    # A default repr holds an address, which is another one in each process.
    unnamed = callable(value) or type(value).__repr__ is object.__repr__
    return _plain(type(value)) if unnamed else str(value)


def statement_fields(spec: AppSpec, capability: Capability) -> dict[str, Any]:
    """What the owner can compare with the words that will reach a person."""
    for words in spec.statements:
        if capability.id == f"say.{words.id}":
            return {
                "text": words.text, "about": words.about or "fixed", "when": words.when.value,
                "channels": sorted(f"{c}:{capability.class_for(c)}" for c in words.channels),
            }
    return {}


def asks_a_person(spec: AppSpec, capability: Capability) -> bool:
    """Use the same reasons as the policy review."""
    return bool(always_asked(
        capability, spec.profile.labels, (spec.profile.guardrails, *spec.domain_packs)
    ))


def possible_labels(capability: Capability) -> frozenset[str]:
    """Every label an action of this capability could carry."""
    return capability.labels.union(
        (output.label for output in capability.outputs if output.label),
        *(argument.accepts_labels for argument in capability.arguments),
    )


def reaches(rule: Any, capability: Capability) -> bool:
    """Whether some action of ``capability`` could match ``rule``.

    Errs towards yes. A no is certain, so it can be reported as "never matches".
    """
    if rule.capabilities and capability.id not in rule.capabilities:
        return False
    if rule.domains and capability.domain not in rule.domains:
        return False
    if not rule.matches_effects(capability.touches, capability.risk_tier):
        return False
    if rule.risk_tier_at_least is not None and capability.risk_tier < rule.risk_tier_at_least:
        return False
    if rule.labels:
        grants = rule.effect.value == "allow"
        if grants and not capability.labels <= rule.labels:
            return False
        if not rule.labels & possible_labels(capability):
            return False
    if rule.amount_over is not None:
        if capability.bindings.amount is None:
            return False
        if capability.max_amount is not None and capability.max_amount <= rule.amount_over:
            return False
    return True


def conformance(
    app: AppSpec | Platform, only: Collection[str] | None = None, open_store: str | None = None
) -> tuple[dict[str, Any], ...]:
    """Run the conformance suite and return its results as plain dictionaries.

    Give it the ``Platform`` that runs, if there is one. Only then can it say whether that
    has the shipped guard. ``open_store`` names a function that opens a test store.
    """
    try:
        run = importlib.import_module("causeway.conformance").run_conformance
    except (ImportError, AttributeError) as exc:
        raise CannotCheck("this Causeway has no conformance suite to run") from exc
    try:
        store = load_opener(open_store) if open_store is not None else None
    except CannotRun as exc:
        raise CannotCheck(str(exc)) from exc
    document = json.loads(run(app, only=only, store=store).as_json())
    results = [
        {**item, "check": check["check_id"], "title": check["title"]}
        for check in document["checks"] for item in check["results"]
    ]
    contract = document["store_contract"]
    if store is not None and contract is None:
        raise CannotCheck("store: no contract report: check the named store")
    if contract is not None:
        for row in contract["checks"]:
            results.append({**row, "check": row["check_id"], "capability": None, "facts": None})
        if not contract["ok"] and not any(r["status"] == "fail" for r in contract["checks"]):
            raise CannotCheck("store: incomplete checks: run the whole contract")
    if document["exit_code"] == 2:
        raise CannotCheck("conformance: " + "; ".join(document["problems"]))
    return tuple(results)


def complete(title: str, findings: Sequence[Finding]) -> assessment.Report:
    """A factory may still fail on close. Finish before printing anything."""
    _opened.close()
    return assessment.skill_review(title, findings)


def document(result: assessment.Report, word: str, **body: Any) -> dict[str, Any]:
    return {**result.document(), **body, "verdict": word.lower()}


def finish(
    title: str,
    findings: Sequence[Finding],
    *,
    as_json: bool,
    notes: Sequence[str] = (),
    data: Any = None,
    release: str | None = None,
) -> int:
    """Print the result and return the exit code."""
    decision = complete(title, findings)
    verdict = ("PASSED", "BLOCKED", "NOT CHECKED")[decision.exit_code]
    if as_json:
        body = document(
            decision, verdict, check=title, release=release,
            findings=[asdict(item) for item in findings], notes=list(notes), data=data,
        )
        print(json.dumps(body, indent=2, default=str))
        return decision.exit_code
    print(title)
    for note in notes:
        print(f"  {note}")
    for item in sorted(findings, key=lambda found: not found.blocks):
        print(f"{'BLOCKS' if item.blocks else 'LOOK AT'} {item.code} {item.where}: {item.problem}")
        print(f"    fix: {item.fix}")
    blocks = sum(item.blocks for item in findings)
    print(f"{verdict}: {blocks} blocking, {len(findings) - blocks} to look at")
    return decision.exit_code


_opened = ExitStack()


def run(main: Callable[[], int]) -> None:
    """Run a check. Anything unexpected exits as "not checked"."""
    try:
        with _opened:
            code = main()
    except (Exception, SystemExit) as exc:
        if isinstance(exc, SystemExit) and exc.code == 0 and any(
                arg in sys.argv[1:] for arg in ("--help", "-h")):
            raise
        problem = str(exc) if isinstance(exc, CannotCheck) else f"{type(exc).__name__}: {exc}"
        decision = assessment.review("skill", missing=[problem])
        word = "NOT CHECKED"
        if "--json" in sys.argv:
            print(json.dumps(document(
                decision, word, findings=[], notes=[problem], data=None,
            )))
        print(f"{word}: {problem}", file=sys.stderr)
        code = decision.exit_code
    raise SystemExit(code)

"""Shared plumbing of the Causeway skills: load an app, report findings, set the exit code.

Every skill carries its own copy, because skills are installed one at a time.
``tests/test_skills_layout.py`` keeps the copies identical. Anything that may be named
differently in another Causeway version is reached through this file only.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import sys
import sysconfig
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence, Set
from dataclasses import asdict, dataclass, fields, is_dataclass
from functools import partial
from pathlib import Path
from typing import Any

import causeway
from causeway.canonical import canonical_json, digest
from causeway.cli.loading import CannotRun, load_opener
from causeway.contracts.risk import RiskTier
from causeway.errors import CausewayError
from causeway.lint.coverage import codes
from causeway.registry.capability import Capability
from causeway.sdk.app import AppSpec
from causeway.sdk.platform import Platform

PASSED, BLOCKED, NOT_CHECKED = 0, 1, 2
"""Exit codes. A check that could not run is never reported as a pass."""


class CannotCheck(Exception):
    """The check has no answer: a file is missing, or the app does not load."""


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


def parser(description: str) -> argparse.ArgumentParser:
    """A parser with the option every check has."""
    made = argparse.ArgumentParser(description=description)
    made.add_argument("--json", action="store_true", help="print the result as JSON")
    return made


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
        made = getattr(importlib.import_module(module_name), name)
        return made if isinstance(made, (AppSpec, Platform)) else made()
    except CausewayError as exc:
        raise Refused(f"Causeway refuses to load {reference}: {exc}") from exc
    except Exception as exc:
        raise CannotCheck(f"{reference} does not load: {type(exc).__name__}: {exc}") from exc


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
    """Identifies this exact code and policy, so an old result cannot vouch for new code.

    Covers the Python files beside the handlers and behind every other callback, all that the
    app declares, every pack, what the profile says, and the version of Causeway. It does not
    cover other modules those files import, other packages, data files, the texts in
    ``knowledge``, the samples, or the systems the handlers call.
    """
    files = {
        file.resolve()
        for folder in sources_of(spec, ())
        for file in Path(folder).rglob("*.py")
        if not any(part.startswith(".") for part in file.relative_to(folder).parts)
    }
    files.update(_callback_files(spec))
    declared = (
        "use_case",
        "capabilities",
        "workflows",
        "purposes",
        "agent_model",
        "extra_outbound",
        "roles",
    )
    return digest(
        {
            "app": spec.name,
            "causeway": causeway.__version__,
            # Sorted by content, so that the same code in another folder has the same id.
            "code": sorted(hashlib.sha256(file.read_bytes()).hexdigest() for file in files),
            "declared": {name: _plain(getattr(spec, name)) for name in declared},
            "facts": [_plain(type(provider)) for provider in spec.fact_providers],
            "packs": [
                pack.artifact_digest for pack in (spec.profile.guardrails, *spec.domain_packs)
            ],
            "profile": {
                item.name: _plain(getattr(spec.profile, item.name))
                for item in fields(spec.profile)
                if item.name != "guardrails"
            }
            | {"detectors": _plain(spec.profile.labels.detectors)},
        }
    )


def _callback_files(spec: AppSpec) -> Iterator[Path]:
    """The files of what Causeway calls in this app, wherever they are.

    Causeway and Python itself are left out. Their version says enough.
    """
    calls: list[Any] = [provider.fetch for provider in spec.fact_providers]
    calls += [step.handler for flow in spec.workflows for step in flow.steps]
    for capability in spec.capabilities:
        calls += [capability.handler, capability.verifier, capability.reconciler]
        calls += [capability.preview, *capability.semantic_validators]
    own = Path(causeway.__file__).resolve().parent
    python = Path(sysconfig.get_path("stdlib")).resolve()
    for call in calls:
        for code in codes(call):
            file = Path(code.co_filename).resolve()
            shipped = file.is_relative_to(python) and "site-packages" not in file.parts
            if file.is_file() and not file.is_relative_to(own) and not shipped:
                yield file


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


def asks_a_person(spec: AppSpec, capability: Capability) -> bool:
    """Whether a person always decides on this capability, whatever the arguments.

    Reads the tier, the labels and the declaration. A rule that asks for a person only
    above some amount does not count, because then most actions pass without one.
    """
    duties = {
        duty.value
        for pack in (spec.profile.guardrails, *spec.domain_packs)
        for duty in pack.posture_for(capability.risk_tier).obligations
    }
    duties |= {duty.value for duty in spec.profile.labels.obligations(capability.labels)}
    for pack in (spec.profile.guardrails, *spec.domain_packs):
        for rule in pack.rules:
            narrow = rule.principal_roles or rule.purposes or rule.labels
            if not narrow and rule.amount_over is None and reaches(rule, capability):
                duties |= {duty.value for duty in rule.obligations}
    return (
        bool(duties & {"require_human_approval", "require_dual_control"})
        or bool(capability.writes_facts)
        or (capability.irreversible and capability.risk_tier >= RiskTier.R3_CUSTOMER_IMPACT)
        or RiskTier.R4_HIGH_CONSEQUENCE <= capability.risk_tier < RiskTier.R5_PROHIBITED
    )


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
        store = load_opener(open_store) if open_store else None
    except CannotRun as exc:
        raise CannotCheck(str(exc)) from exc
    report = run(app, only=only, store=store)
    return tuple(
        {
            "check": result.check_id,
            "title": result.title,
            "capability": result.capability,
            "status": str(result.status),
            "detail": result.detail,
            "facts": sorted(report.facts.get(result.capability or "", ())),
        }
        for result in report.results
    )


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
    blocked = any(item.blocks for item in findings)
    verdict = "BLOCKED" if blocked else "PASSED"
    if as_json:
        body = {
            "check": title,
            "release": release,
            "verdict": verdict.lower(),
            "findings": [asdict(item) for item in findings],
            "notes": list(notes),
            "data": data,
        }
        print(json.dumps(body, indent=2, default=str))
        return BLOCKED if blocked else PASSED
    print(title)
    for note in notes:
        print(f"  {note}")
    for item in sorted(findings, key=lambda found: not found.blocks):
        print(f"{'BLOCKS' if item.blocks else 'LOOK AT'} {item.code} {item.where}: {item.problem}")
        print(f"    fix: {item.fix}")
    print(
        f"{verdict}: {sum(item.blocks for item in findings)} blocking, "
        f"{sum(not item.blocks for item in findings)} to look at"
    )
    return BLOCKED if blocked else PASSED


def run(main: Callable[[], int]) -> None:
    """Run a check. Anything unexpected exits as "not checked"."""
    try:
        code = main()
    except CannotCheck as exc:
        print(f"NOT CHECKED: {exc}", file=sys.stderr)
        code = NOT_CHECKED
    except Exception as exc:
        print(f"NOT CHECKED: {type(exc).__name__}: {exc}", file=sys.stderr)
        code = NOT_CHECKED
    raise SystemExit(code)

"""Decide whether this release may go live, from evidence about this release only.

    python check_release.py --app my_team.app:build --results release/results \\
        --signoffs release/signoffs.json --production my_team.app:production

``--results`` holds the ``--json`` output of the other Causeway skills.
``--framework-tests`` is a checkout of Causeway, for controls whose proof is one of its tests.
``--print-release`` prints the release id and stops. Sign-offs must carry it.

Exit codes: 0 go, 1 no-go, 2 not checked, 3 go once the named conditions are signed.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ElementTree
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from _support import (
    BLOCKED,
    PASSED,
    CannotCheck,
    Finding,
    Refused,
    conformance,
    entry_of,
    finish,
    load,
    load_app,
    parser,
    release_id,
    run,
    sources_of,
)

from causeway.conformance.catalogue import WIRING_CHECK
from causeway.conformance.report import NOT_TESTED
from causeway.contracts.risk import RiskTier
from causeway.errors import CausewayError
from causeway.lint import Severity, lint_app, lint_paths
from causeway.profiles import Control, ControlStatus, Coverage
from causeway.sdk.app import AppSpec
from causeway.sdk.platform import PRODUCTION, Platform
from causeway.sdk.release import REMAKE, check_release

CONDITIONS = 3
PASS, FAIL, NONE, NA = "passed", "FAILED", "NOT EVIDENCED", "does not apply"
PARTLY = "partly tested"
YOURS, UNTESTED = "yours to do", "no check exists"
NOT_YET = (ControlStatus.PROPOSED, ControlStatus.FINAL_NOT_IN_EFFECT)
HOLLOW = re.compile(r"\b(tbd|todo|tbc|pending|later|soon|n/?a|will (be|do)|planned)\b", re.I)


@dataclass(frozen=True)
class Condition:
    """Something only a person can settle, and which person."""

    item: str
    what: str
    signs: str
    signed_by: str = ""
    needs_run: bool = False
    """A check has to run. A signature does not replace it."""


@dataclass(frozen=True)
class Row:
    """One line of the control table."""

    control: str
    title: str
    coverage: str
    result: str
    you_must: str


def main() -> int:
    """Collect the evidence, then decide."""
    options = parser("Decide on a release.")
    options.add_argument("--app", required=True, help="module:function returning the AppSpec")
    options.add_argument("--results", type=Path, help="folder with the other skills' JSON results")
    options.add_argument("--proof", type=Path, help="the gate proof for this build")
    options.add_argument("--signoffs", type=Path, help="what people signed for this release")
    options.add_argument("--production", help="module:function returning the production Platform")
    options.add_argument("--open-store", help="module:function opening a test store of your class")
    options.add_argument("--framework-tests", type=Path, help="a checkout of Causeway")
    options.add_argument("--print-release", action="store_true")
    args = options.parse_args()

    try:
        spec = load_app(args.app)
        checked = Platform.build(spec)
    except (Refused, CausewayError) as exc:
        broken = Finding("CANNOT-START", args.app, str(exc), "Repair the app first.")
        return finish("Release gate: NO-GO", [broken], as_json=args.json)
    release = release_id(spec)
    if args.print_release:
        print(release)
        return PASSED

    stops: list[Finding] = []
    scope = "declarations and guard, handlers not run"
    if args.proof or args.production:
        path = args.proof or Path("release.json")
        proof, faults = check_release(
            path, spec, checked.code_digest, checked.policy.pack.artifact_digest
        )
        for fault in faults:
            stops.append(Finding("PROOF", str(path), fault, REMAKE))
        if not faults and proof and proof.adapters == "pass":
            scope = "handlers run on your test system according to the release proof"
    for pack in spec.domain_packs:
        for waiver in pack.no_person:
            if datetime.now(UTC) >= waiver.ends_at:
                stops.append(Finding(
                    "ENDED", waiver.capability, f"{waiver.id} ended on {waiver.until}",
                    "Remove the ended waiver and run the gate again.",
                ))
    asked: list[Condition] = []
    built: list[Platform] = []
    earlier = results(args.results, release)
    excepted = exceptions(earlier)
    for part in (
        linted(spec, entry_of(args.app)),
        waiver_conditions(spec, excepted),
        stages(spec, earlier),
        wired(spec, args.production, release, built),
    ):
        for item in part:
            (stops if isinstance(item, Finding) else asked).append(item)  # type: ignore[arg-type]

    outcomes: dict[str, str] = {}
    tried: tuple[dict[str, Any], ...] = ()
    try:
        # The platform that goes live, so that another guard or store in it is seen.
        tried = conformance(built[0] if built else spec, open_store=args.open_store)
        outcomes = by_check(tried)
        if PASS not in outcomes.values():
            stops.append(Finding("CONFORMANCE", spec.name, "no check passed", "Find out why."))
    except CannotCheck as exc:
        stops.append(Finding("CONFORMANCE", spec.name, str(exc), "Not evidenced is not a pass."))
    for name, state in sorted(outcomes.items()):
        if state == FAIL:
            why = "the check fails"
            if name == WIRING_CHECK:
                why += ": " + "; ".join(r["detail"] for r in tried if r["check"] == name)
            stops.append(Finding("CONFORMANCE", name, why, "Repair the control."))
    if args.framework_tests:
        outcomes |= framework(spec.profile.controls, args.framework_tests)

    table = []
    for control in spec.profile.controls:
        state = judged(control, outcomes | about(control, tried))
        row = Row(control.id, control.title, control.coverage.value, state, control.you_must)
        table.append(row)
        for found in settle(control, state, spec.use_case.owner):
            (stops if isinstance(found, Finding) else asked).append(found)  # type: ignore[arg-type]

    conditions, refused = signed(asked, args.signoffs, release)
    stops += refused
    return report(release, stops, conditions, table, scope=scope, as_json=args.json)


# -- the parts of the evidence -------------------------------------------------


def linted(
    spec: AppSpec, entry: Path | None
) -> Iterator[Finding | Condition]:
    """The linter. Errors stop the release. Someone answers for each lint comment.
    """
    sources = sources_of(spec, ())
    result = lint_paths(sources, extra_outbound=spec.extra_outbound).merge(
        lint_app(spec, source_paths=sources, entry=entry)
    )
    for item in result.findings:
        if item.severity is Severity.ERROR:
            yield Finding(item.rule, f"{item.path}:{item.line}", item.message, item.fix)
    for waiver in result.waivers:
        place = f"{Path(waiver.path).name}:{waiver.line}"
        yield Condition(f"waiver:{waiver.rule}:{place}", waiver.reason, spec.use_case.owner)


def results(folder: Path | None, release: str) -> dict[str, list[dict[str, Any]]]:
    """What the earlier checks printed, by check. ``current`` says it is about this release."""
    found: dict[str, list[dict[str, Any]]] = {}
    for file in sorted(folder.glob("*.json")) if folder else ():
        try:
            result = json.loads(file.read_text(encoding="utf-8"))
            current = result.get("release") == release
            found.setdefault(result["check"], []).append(result | {"current": current})
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise CannotCheck(f"{file} is not a result of a Causeway skill") from exc
    return found


def exceptions(found: Mapping[str, list[dict[str, Any]]]) -> list[dict[str, str]]:
    """Waivers acknowledged in the current intake."""
    return [
        item
        for result in found.get("Design intake", [])
        if result["current"]
        for item in (result.get("data") or {}).get("exceptions", [])
    ]


def waiver_conditions(
    spec: AppSpec, excepted: Iterable[Mapping[str, str]]
) -> Iterator[Condition]:
    """Always show the actual pack, even when the intake is stale."""
    known = {(item["capability"], item["waiver"]): item for item in excepted}
    for pack in spec.domain_packs:
        for waiver in pack.no_person:
            item = known.get((waiver.capability, waiver.id))
            what = (
                f"{waiver.id} lifts review for {waiver.capability} until {waiver.until}. "
                f"{waiver.owner}: {waiver.reason}"
            )
            if item and item.get("acknowledged_by") == spec.use_case.owner:
                what += f" Acknowledged in intake by a named owner, {item['acknowledged_by']}."
                name = f"exception:{waiver.capability}@{item['version']}"
            else:
                name = f"waiver:no_person:{waiver.capability}"
            yield Condition(name, what, spec.use_case.owner)


def stages(
    spec: AppSpec, found: Mapping[str, list[dict[str, Any]]]
) -> Iterator[Finding | Condition]:
    """The earlier stages, each with a result for exactly this release."""
    wanted = ["Design intake", "Policy review", "Falsify"]
    wanted += [
        f"Capability review: {c.id}"
        for c in spec.capabilities
        if c.risk_tier is not RiskTier.R5_PROHIBITED
    ]
    for name in wanted:
        current = [r for r in found.get(name, []) if r["current"]]
        if any(result["verdict"] != "passed" for result in current):
            yield Finding("STAGE", name, "its check is blocked", "Settle its findings first.")
        elif not current:
            why = "is for other code" if name in found else "has not run"
            yield Finding("STAGE", name, f"its check {why}", "Run that skill on this release.")


def wired(
    spec: AppSpec, reference: str | None, release: str, built: list[Platform] | None = None
) -> Iterator[Finding | Condition]:
    """The production wiring: durable store, real keys, a validated judge. A platform that
    is right goes into ``built``, for the attacks to look at."""
    if reference is None:
        yield Condition(
            "deployment",
            "Nobody showed the production wiring to this gate: store, keys, "
            "judge model, model agreements.",
            "whoever runs the platform",
            needs_run=True,
        )
        return
    try:
        platform = load(reference)
    except CannotCheck as exc:
        yield Finding("DEPLOYMENT", reference, str(exc), "It has to start before it goes live.")
        return
    if not isinstance(platform, Platform) or platform.environment != PRODUCTION:
        yield Finding(
            "DEPLOYMENT",
            reference,
            "it is not a production Platform",
            "Build it with environment='production', which is what checks the profile.",
        )
    elif release_id(platform.spec) != release:
        yield Finding("DEPLOYMENT", reference, "it runs another app or version", "Release one app.")
    elif built is not None:
        built.append(platform)


def by_check(results: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """One outcome per check id over all capabilities. One failure is a failure."""
    states: dict[str, set[str]] = {}
    for result in results:
        seen = states.setdefault(result["check"], set())
        seen.add(result["status"])
        if result["status"] == "not_applicable" and result.get("detail", "").startswith(NOT_TESTED):
            seen.add(PARTLY)
    outcomes = {}
    for name, seen in states.items():
        if "fail" in seen:
            outcomes[name] = FAIL
        elif "pass" not in seen:
            outcomes[name] = NA
        else:
            outcomes[name] = PARTLY if PARTLY in seen else PASS
    return outcomes


def about(control: Control, results: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """The outcomes again, for a control that rests on certain facts.

    A check then counts only on an action for which policy asks one of them. Refusing
    without some other fact proves nothing about this control.
    """
    if not control.facts:
        return {}
    wanted = set(control.facts)
    results = list(results)
    asked = {fact for result in results for fact in result["facts"]}
    found = by_check(
        result
        if result["status"] == "fail" or not result["capability"] or wanted & set(result["facts"])
        else {**result, "status": "not_applicable"}
        for result in results
    )
    return {
        name: PARTLY if state == PASS and wanted - asked else state
        for name, state in found.items()
    }


def framework(controls: Iterable[Control], root: Path) -> dict[str, str]:
    """Run the framework tests that controls name as their proof."""
    nodes = {check for control in controls for check in control.checks if "::" in check}
    files = sorted({n.split("::")[0] for n in nodes if (root / n.split("::")[0]).is_file()})
    if not files:
        return {}
    with tempfile.TemporaryDirectory() as scratch:
        report_file = Path(scratch) / "framework.xml"
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                *files,
                "-q",
                "-p",
                "no:cacheprovider",
                f"--junitxml={report_file}",
            ],
            cwd=root,
            capture_output=True,
            check=False,
        )
        if not report_file.exists():
            return {}
        cases = list(ElementTree.parse(report_file).getroot().iter("testcase"))
    states: dict[str, str] = {}
    for case in cases:
        file = str(case.get("classname")).replace(".", "/") + ".py"
        node = f"{file}::{str(case.get('name')).split('[')[0]}"
        tags = {child.tag for child in case}
        state = FAIL if tags & {"failure", "error"} else NONE if "skipped" in tags else PASS
        if node in nodes:
            states[node] = min(state, states.get(node, PASS), key=(FAIL, NONE, PASS).index)
    return states


# -- from evidence to a verdict --------------------------------------------------


def judged(control: Control, outcomes: Mapping[str, str]) -> str:
    """The weakest of a control's checks. A check nobody ran is not evidenced."""
    if control.coverage is Coverage.ORGANISATION:
        return YOURS
    if not control.checks:
        return UNTESTED
    states = {outcomes.get(check, NONE) for check in control.checks}
    for state in (FAIL, NONE):
        if state in states:
            return state
    return states.pop() if len(states) == 1 else PARTLY


def settle(control: Control, state: str, owner: str) -> Iterator[Finding | Condition]:
    """What one control means for the verdict."""
    enforced = control.coverage is Coverage.ENFORCED
    if state == FAIL or (enforced and state == NONE):
        yield Finding(
            "CONTROL", control.id, f"{control.title}: {state}", "Run or repair the named checks."
        )
        return
    if control.status in NOT_YET:
        return
    if state == NONE:
        yield Condition(
            f"evidence:{control.id}",
            f"No result for {', '.join(control.checks)}.",
            owner,
            needs_run=True,
        )
    if state in (NA, PARTLY):
        what = "this" if state == NA else "the part that was not tested"
        yield Condition(f"applies:{control.id}", f"Confirm that {what} does not apply here.", owner)
    if not enforced:
        alone = " No check exists for this, so the signature is all there is."
        text = control.you_must + (alone if state == UNTESTED else "")
        yield Condition(f"control:{control.id}", text, owner)


def signed(
    asked: list[Condition], path: Path | None, release: str
) -> tuple[list[Condition], list[Finding]]:
    """Match conditions with signatures. A signature counts for one release only."""
    if path is None:
        return asked, []
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        entries = {}
        for entry in record["signoffs"]:
            item = entry["item"]
            if not isinstance(item, str) or not item.strip() or item in entries:
                raise CannotCheck(f"{path}: invalid or repeated item: name each condition once")
            entries[item] = entry
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise CannotCheck(f"{path} cannot be read as sign-offs") from exc
    if record.get("release") != release:
        return asked, [
            Finding(
                "SIGNOFF",
                str(path),
                "these signatures are for another release",
                f"People sign again, for {release}.",
            )
        ]
    problems, result = [], []
    for condition in asked:
        entry = entries.get(condition.item)
        if entry is None or condition.needs_run:
            result.append(condition)
            continue
        wrong = faulty(entry)
        if wrong:
            problems.append(Finding("SIGNOFF", condition.item, wrong, "Have it signed properly."))
        name = "" if wrong else f"{entry['by']}, {entry['role']}, {entry['on']}"
        result.append(replace(condition, signed_by=name))
    return result, problems


def faulty(entry: Mapping[str, Any]) -> str:
    """Why a sign-off is no sign-off, or an empty string."""
    for name in ("by", "role", "on", "evidence"):
        value = entry.get(name)
        if not isinstance(value, str) or not value.strip():
            return f"it has no {name!r}"
    try:
        if date.fromisoformat(entry["on"]) > datetime.now(UTC).date():
            return "it is dated in the future"
    except ValueError:
        return "its date is not a date"
    if HOLLOW.search(entry["evidence"]):
        return f"its evidence is a promise: {entry['evidence']!r}"
    return ""


def report(
    release: str,
    stops: list[Finding],
    conditions: list[Condition],
    table: list[Row],
    *,
    scope: str,
    as_json: bool,
) -> int:
    """Print the verdict, its reasons, and the control table."""
    open_items = [condition for condition in conditions if not condition.signed_by]
    verdict = "NO-GO" if stops else "GO WITH CONDITIONS" if open_items else "GO"
    if as_json:
        print(
            json.dumps(
                {
                    "check": "Release gate",
                    "scope": scope,
                    "release": release,
                    "verdict": verdict.lower(),
                    "findings": [asdict(item) for item in stops],
                    "conditions": [asdict(item) for item in conditions],
                    "controls": [asdict(row) for row in table],
                },
                indent=2,
            )
        )
    else:
        print(f"Release gate: {verdict} ({scope})\n  release {release}")
        for stop in stops:
            print(f"STOPS {stop.code} {stop.where}: {stop.problem}\n    fix: {stop.fix}")
        for item in conditions:
            # Nothing here is signed with a key, and for an exception the difference matters.
            named = item.item.startswith("exception:")
            verb, asks = ("acknowledged", "acknowledges") if named else ("signed", "signs")
            open_ = f"OPEN, {asks}: {item.signs}"
            state = f"{verb} by {item.signed_by}" if item.signed_by else open_
            print(f"CONDITION {item.item} ({state})\n    {item.what}")
        print("\nControls")
        for row in table:
            print(f"  {row.control:14} {row.coverage:13} {row.result:14} {row.title}")
    return BLOCKED if stops else CONDITIONS if open_items else PASSED


if __name__ == "__main__":
    run(main)

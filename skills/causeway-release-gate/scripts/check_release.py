"""Decide whether this release may go live, from evidence about this release only.

    python check_release.py --app my_team.app:build --results release/results \\
        --signoffs release/signoffs.json --production my_team.app:production

``--results`` holds the ``--json`` output of the other Causeway skills.
``--framework-tests`` is a checkout of Causeway, for controls whose proof is one of its tests.
``--print-release`` prints the release id and stops. Sign-offs must carry it.

Exit codes: 0 go, 1 no-go, 2 missing checks or signatures.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from _support import (
    MINIMUM_ATTACKS,
    PASSED,
    CannotCheck,
    Finding,
    Refused,
    checked,
    complete,
    conformance,
    document,
    entry_of,
    finish,
    load,
    load_app,
    parser,
    read_json,
    release_id,
    run,
    sources_of,
)

from causeway.canonical import digest
from causeway.cli.proof import answered, waiver_path
from causeway.conformance import assessment
from causeway.conformance.assessment import CheckKey, Result, assess
from causeway.conformance.catalogue import WIRING_CHECK
from causeway.conformance.runner import _is_prohibited
from causeway.errors import CausewayError
from causeway.lint import Severity, lint_app, lint_paths
from causeway.policy import ChangeKind, strict
from causeway.profiles import Control, ControlStatus, Coverage
from causeway.registry.capability import CapabilityRegistry
from causeway.sdk.app import AppSpec
from causeway.sdk.platform import PRODUCTION, Platform
from causeway.sdk.release import REMAKE, check_release

NOT_YET = (ControlStatus.PROPOSED, ControlStatus.FINAL_NOT_IN_EFFECT)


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
    prior = list(stages(spec, earlier, checked.registry))
    excepted = [] if any(f.where == "Design intake" for f in prior) else exceptions(earlier)
    for part in (
        linted(spec, entry_of(args.app)),
        waiver_conditions(spec, excepted),
        prior,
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
    except CannotCheck as exc:
        stops.append(Finding(
            "CONFORMANCE", spec.name, str(exc), "Supply the missing evidence.", incomplete=True,
        ))
    for name, state in sorted(outcomes.items()):
        if state == FAIL:
            why = "the check fails"
            if name == WIRING_CHECK or name.startswith("CW-STO"):
                why += ": " + "; ".join(r["detail"] for r in tried if r["check"] == name)
            stops.append(Finding("CONFORMANCE", name, why, "Repair the control."))
    if args.framework_tests:
        tests = framework(spec.profile.controls, args.framework_tests)
        outcomes |= tests
        if not tests or NONE in tests.values():
            stops.append(Finding(
                "FRAMEWORK", str(args.framework_tests), "incomplete test run",
                "Run all named tests without filters.", incomplete=True,
            ))

    table = []
    states = skill_controls(spec, tried, outcomes)
    for control in spec.profile.controls:
        state = states[control.id]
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
        if item.severity is Severity.ERROR or assessment.unread(item):
            yield Finding(item.rule, f"{item.path}:{item.line}", item.message, item.fix,
                          incomplete=assessment.unread(item))
    for waiver in result.waivers:
        place = waiver_path(waiver.path)
        item = f"waiver:{waiver.rule}:{place}:{waiver.line}:{digest(waiver.reason)}"
        yield Condition(item, waiver.reason, spec.use_case.owner)


def results(folder: Path | None, release: str) -> dict[str, list[dict[str, Any]]]:
    """What the earlier checks printed, by check. ``current`` says it is about this release."""
    found: dict[str, list[dict[str, Any]]] = {}
    for file in sorted(folder.glob("*.json")) if folder else ():
        try:
            result = read_json(file)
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


def _same_exceptions(spec: AppSpec, records: Iterable[Mapping[str, str]]) -> bool:
    """Every waiver must have exactly one acknowledgement of its current terms."""
    versions = {c.id: c.version for c in spec.capabilities}
    given = list(records)
    count = 0
    for pack in spec.domain_packs:
        for waiver in pack.no_person:
            count += 1
            if waiver.capability not in versions or given.count({
                "capability": waiver.capability,
                "version": versions[waiver.capability],
                "acknowledged_by": spec.use_case.owner,
                "waiver": waiver.id,
                "owner": waiver.owner,
                "reason": waiver.reason,
                "until": waiver.until.isoformat(),
            }) != 1:
                return False
    return count == len(given)


def waiver_conditions(
    spec: AppSpec, excepted: Iterable[Mapping[str, str]]
) -> Iterator[Condition]:
    """Always show the actual pack, even when the intake is stale."""
    acknowledged = _same_exceptions(spec, excepted)
    versions = {c.id: c.version for c in spec.capabilities}
    for pack in spec.domain_packs:
        for waiver in pack.no_person:
            what = (
                f"{waiver.id} lifts review for {waiver.capability} until {waiver.until}. "
                f"{waiver.owner}: {waiver.reason}"
            )
            if acknowledged:
                what += f" Acknowledged in intake by a named owner, {spec.use_case.owner}."
                name = f"exception:{waiver.capability}@{versions[waiver.capability]}"
            else:
                name = f"waiver:no_person:{waiver.capability}"
            yield Condition(name, what, spec.use_case.owner)


def _finding(raw: object, path: str) -> Finding:
    with strict.StrictObject(raw, path) as item:
        return Finding(
            item.need("code", strict.text), item.need("where", strict.text),
            item.need("problem", strict.text), item.need("fix", strict.text),
            item.need("blocks", strict.boolean), item.need("incomplete", strict.boolean),
        )


def _attack(raw: object, path: str) -> tuple[str, bool]:
    with strict.StrictObject(raw, path) as item:
        test = item.need("test", strict.text)
        control = item.need("control", strict.boolean)
        item.need("claim", strict.optional_text if control else strict.text)
        if item.need("outcome", strict.text) != "survived":
            strict.fail(path, "an attack did not survive")
        return test, control


def _change(raw: object, path: str) -> None:
    def value(shown: object, where: str) -> None:
        if isinstance(shown, list):
            strict.list_of(strict.optional_text, allow_empty=True)(shown, where)

    with strict.StrictObject(raw, path) as item:
        item.need("kind", strict.enumeration(ChangeKind))
        item.need("path", strict.text)
        item.need("why", strict.text)
        item.need("before", value)
        item.need("after", value)


def _stage_data(spec: AppSpec, name: str, data: object, path: str) -> None:
    if name == "Falsify":
        attacks = strict.list_of(_attack)(data, path)
        if len({test for test, _ in attacks}) != len(attacks):
            strict.fail(path, "repeated attack")
        if not assessment.attack_inventory(attacks, MINIMUM_ATTACKS):
            strict.fail(path, "missing control or attacks")
    elif name == "Design intake":
        with strict.StrictObject(data, path) as obj:
            records = obj.need(
                "exceptions", strict.list_of(strict.map_of(strict.text), allow_empty=True)
            )
            if not _same_exceptions(spec, records):
                strict.fail(path, "exceptions do not match the current waivers")
    elif name == "Policy review":
        with strict.StrictObject(data, path) as obj:
            obj.need("changes", strict.list_of(_change, allow_empty=True))
    elif data is not None:
        strict.fail(path, "unexpected capability data")


def skill_stage(key: CheckKey, verdict: str, findings: Sequence[Any]) -> Result:
    if any(item.blocks or item.incomplete for item in findings):
        return Result(key, "fail", "open finding")
    return Result(key, "pass" if verdict == "passed" else "fail", verdict)


def _stage(spec: AppSpec, key: CheckKey, raw: Mapping[str, Any]) -> Result:
    """Read a complete skill result before counting its verdict."""
    try:
        with strict.StrictObject(raw, key.id) as row:
            if row.need("check", strict.text) != key.id or not row.need("current", strict.boolean):
                strict.fail(key.id, "wrong stage or release")
            row.need("release", strict.text)
            row.need("notes", strict.list_of(strict.text))
            verdict = row.need("verdict", strict.text)
            findings = row.need("findings", strict.list_of(_finding, allow_empty=True))
            row.need("data", lambda data, path: _stage_data(spec, key.id, data, path))
            if any(row.has(k) for k in ("state", "ok", "exit_code", "open_checks", "problems")):
                summary = assessment.skill_review(key.id, findings).document()
                for name in ("state", "ok", "exit_code", "open_checks", "problems"):
                    if not row.has(name) or type(raw[name]) is not type(summary[name]) or (
                        row.need(name, lambda v, _: v) != summary[name]
                    ):
                        strict.fail(key.id, "contradictory stage results")
        return skill_stage(key, verdict, findings)
    except CausewayError as exc:
        return Result(key, "open", str(exc))


def stages(
    spec: AppSpec, found: Mapping[str, list[dict[str, Any]]],
    registry: CapabilityRegistry | None = None,
) -> Iterator[Finding]:
    """The earlier stages, each with a result for exactly this release."""
    if registry is None:
        with Platform.build(spec) as platform:
            registry = platform.registry
    wanted = ["Design intake", "Policy review", "Falsify"]
    wanted += [
        f"Capability review: {c.id}"
        for c in registry.all()
        if not _is_prohibited(spec, c)
    ]
    for name in wanted:
        current = [r for r in found.get(name, []) if r["current"]]
        key = CheckKey("skill", name, spec.name)
        review = assess(frozenset({key}), tuple(_stage(spec, key, row) for row in current))
        if review.ok:
            continue
        if current:
            why = "its check is blocked" if review.exit_code == 1 else review.reason
            yield Finding("STAGE", name, why, "Settle its findings first.")
        else:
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


def framework(controls: Iterable[Control], root: Path) -> dict[str, str]:
    """Run the framework tests that controls name as their proof."""
    nodes = {check for control in controls for check in control.checks if "::" in check}
    if not nodes:
        return {}
    try:
        answers = checked(root, sorted(nodes))
    except CannotCheck:
        return dict.fromkeys(nodes, NONE)
    return {name: {True: FAIL, False: PASS, None: NONE}[v] for name, v in answers.items()}


# Skill documents retain their audience's words for the same four states.
PASS, FAIL, NONE, NA = "passed", "FAILED", "NOT EVIDENCED", "does not apply"
PARTLY = "partly tested"
YOURS, UNTESTED = "yours to do", "no check exists"


def by_check(results: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    words = {"pass": PASS, "fail": FAIL, "open": PARTLY, "not_applicable": NA}
    return {k: words.get(str(v), NONE) for k, v in assessment.check_states(results).items()}


def about(control: Any, results: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    if not control.facts:
        return {}
    wanted = set(control.facts)
    rows = list(results)
    asked = {fact for result in rows for fact in (result["facts"] or ())}
    found = by_check(
        result if (result["status"] == "fail" or not result["capability"]
                   or wanted & set(result["facts"] or ()))
        else {**result, "status": "not_applicable", "detail": "another fact"}
        for result in rows
    )
    return {name: PARTLY if state == PASS and wanted - asked else state
            for name, state in found.items()}


def judged(control: Any, outcomes: Mapping[str, str]) -> str:
    if control.coverage is Coverage.ORGANISATION:
        return YOURS
    if not control.checks:
        return UNTESTED
    states = {outcomes.get(check, NONE) for check in control.checks}
    for state in (FAIL, NONE):
        if state in states:
            return state
    return states.pop() if len(states) == 1 else PARTLY


def control_blocked(state: str, enforced: bool) -> bool:
    return state == FAIL or (enforced and state in (NONE, PARTLY))


def skill_controls(spec: Any, rows: Iterable[Mapping[str, Any]],
                   outcomes: Mapping[str, str]) -> dict[str, str]:
    data = tuple(rows)
    readings = tuple(assessment.observation(
        CheckKey("conformance", r["check"], r["capability"] or "*", str(i)),
        r["status"], r["detail"], frozenset(r["facts"] or ()),
    ) for i, r in enumerate(data))
    tests = {k: {PASS: "pass", FAIL: "fail"}.get(v, "open") for k, v in outcomes.items()}
    claims = assessment.claim_results(spec, readings, tests, assessment.exceptions_for(spec))
    words = {"pass": PASS, "fail": FAIL, "open": NONE, "not_applicable": NA}
    known = {r.key.id: words[r.state] for r in claims}
    return {c.id: known[c.id] if c.id in known else judged(c, dict(outcomes) | about(c, data))
            for c in spec.profile.controls}


def settle(control: Control, state: str, owner: str) -> Iterator[Finding | Condition]:
    """What one control means for the verdict."""
    enforced = control.coverage is Coverage.ENFORCED
    if control_blocked(state, enforced):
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
    if not enforced and state in (NA, PARTLY):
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
    items = {condition.item for condition in asked}
    if len(items) != len(asked):
        raise CannotCheck("conditions: repeated item: name each condition once")
    if path is None:
        return asked, []
    try:
        record = read_json(path)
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
    problems = [
        Finding("SIGNOFF", name, "unused sign-off", "Sign the current conditions.")
        for name in sorted(entries.keys() - items)
    ]
    result = []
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
        if name in ("by", "role") and not answered(value, name):
            return f"{name}: placeholder: name the reviewer and their role"
    try:
        if date.fromisoformat(entry["on"]) > datetime.now(UTC).date():
            return "it is dated in the future"
    except ValueError:
        return "its date is not a date"
    if not answered(entry["evidence"], "evidence"):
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
    decision = complete("release", stops)
    verdict = ("GO", "NO-GO", "NOT CHECKED")[decision.exit_code]
    pending = [c.item for c in conditions if not c.signed_by]
    if decision.ok and pending:
        decision = assessment.review("release", missing=pending)
        verdict = "GO WITH CONDITIONS"
    if as_json:
        print(json.dumps(document(
            decision, verdict, check="Release gate", scope=scope, release=release,
            findings=[asdict(item) for item in stops],
            conditions=[asdict(item) for item in conditions],
            controls=[asdict(row) for row in table],
        ), indent=2))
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
    return decision.exit_code


if __name__ == "__main__":
    run(main)

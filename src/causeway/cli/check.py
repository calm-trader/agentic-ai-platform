"""Commands that look for problems, and the gate that runs all of them."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections.abc import Callable, Collection, Iterable
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from ..authority.ecdsa import EcdsaSigner
from ..authority.issuer import DEFAULT_LIFETIME
from ..authority.signer import Signer
from ..errors import CausewayError, EvidenceChainBroken, SignatureInvalid
from ..evidence import (
    Anchor,
    anchor,
    export_jsonl,
    read_anchor,
    verify_anchor,
    verify_jsonl,
    write_anchor,
)
from ..lint import LintReport, lint_app, lint_paths
from ..policy import strict
from ..policy.diff import ChangeKind
from ..profiles import Coverage
from ..sdk.app import AppSpec
from ..sdk.platform import PRODUCTION
from .loading import CannotRun, Outcome, Target, load_app, load_opener, table
from .packs import compare_files, compare_with
from .reading import StoreToCheck, existing_store

if TYPE_CHECKING:  # pragma: no cover
    from ..conformance import ConformanceReport
    from ..policy.diff import PolicyChange
    from ..sdk.platform import Platform

_TEST: Final = re.compile(r"tests/[A-Za-z0-9_/]+\.py(::[A-Za-z0-9_]+)+")
"""A test named by a control. Strict, because it becomes an argument to pytest."""

_STATE: Final = re.compile(r"^(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS) ", re.M)
"""How a line of pytest's summary starts."""


NOT_TESTED: Final = "not tested for this app"
"""Every check a control names had nothing to work on. That is not a pass: somebody has to
confirm that the control does not apply here."""

PARTLY: Final = "partly tested"
"""Some of its checks held, and the others had nothing, or not everything, to work on."""


# -- lint -----------------------------------------------------------------------


def lint(args: argparse.Namespace) -> Outcome:
    """Routes around the guard, and weak declarations."""
    if not args.app and not args.paths:
        raise CannotRun("give --app, a path to read, or both")
    target = load_app(args.app) if args.app else None
    report = _lint(target, args.paths)
    return Outcome(0 if report.ok else 1, report.to_text(), strict.parse_json(report.to_json(), ""))


def _lint(target: Target | None, paths: Iterable[str]) -> LintReport:
    read = [Path(path) for path in paths] or ([target.folder] if target else [])
    if target is None:
        return lint_paths(read)
    try:
        report = lint_paths(read, extra_outbound=target.spec.extra_outbound)
        declared = lint_app(target.spec, source_paths=read, entry=target.file)
    except ValueError as exc:
        raise CannotRun(str(exc)) from exc
    return report.merge(declared)


def _lint_limits(report: LintReport, spec: AppSpec) -> list[str]:
    """What the person reading a verdict should know the linter did not look at."""
    notes = [f"NOT READ {f.path}: {f.message}" for f in report.findings if f.rule == "CWL004"]
    named = ", ".join(f"{name} ({rule})" for name, rule in sorted(spec.extra_outbound.items()))
    notes.append(
        f"in-house clients it looks for, from AppSpec.extra_outbound: {named}"
        if named
        else "AppSpec.extra_outbound is empty: calls through an in-house client are not seen"
    )
    if not spec.roles:
        notes.append("AppSpec.roles is empty: a misspelled role in a rule is not seen")
    notes += [f"waived {w.rule} at {w.path}:{w.line}: {w.reason}" for w in report.waivers]
    return notes


# -- conformance ----------------------------------------------------------------


def conformance(args: argparse.Namespace) -> Outcome:
    """Attack the app's own capabilities, one control at a time."""
    target = load_app(args.app)
    report = _conform(target.built or target.spec, args.only or None, args.open_store)
    return Outcome(0 if report.ok else 1, report.as_text(), _results(report))


def _conform(
    app: AppSpec | Platform, only: Collection[str] | None, opener: str | None = None
) -> ConformanceReport:
    try:
        from ..conformance import run_conformance
    except ImportError as exc:
        raise CannotRun("this installation has no conformance suite") from exc
    report = run_conformance(app, only=only, store=load_opener(opener) if opener else None)
    if not report.results:
        raise CannotRun("no conformance check ran, which proves nothing")
    return report


def _results(report: ConformanceReport) -> dict[str, Any]:
    return {
        "ok": report.ok,
        "results": [
            {
                "check": r.check_id,
                "title": r.title,
                "capability": r.capability,
                "status": str(r.status),
                "detail": r.detail,
            }
            for r in report.results
        ],
        "store_contract": None if report.store is None else report.store.as_document(),
    }


# -- controls -------------------------------------------------------------------


def controls(args: argparse.Namespace) -> Outcome:
    """The profile's control table, and with ``--run`` whether its claims hold here."""
    target = load_app(args.app)
    spec = target.spec
    proof = _prove(target.built or spec, opener=args.open_store) if args.run else {}
    rows = [("control", "coverage", "status", "result" if args.run else "checks", "title")]
    data = []
    for item in spec.profile.controls:
        shown = proof.get(item.id, "-") if args.run else ", ".join(item.checks) or "-"
        rows.append((item.id, item.coverage.value, item.status.value, shown, item.title))
        data.append(
            {
                "id": item.id,
                "title": item.title,
                "source": item.source,
                "url": item.url,
                "coverage": item.coverage.value,
                "status": item.status.value,
                "status_date": item.status_date.isoformat(),
                "mechanism": item.mechanism,
                "checks": list(item.checks),
                "you_must": item.you_must,
                "result": proof.get(item.id),
            }
        )
    lines = [f"{spec.profile.title}, version {spec.profile.version}", "", table(rows), ""]
    lines += ["What your organisation still has to do:"]
    lines += [f"  {item.id}: {item.you_must}" for item in spec.profile.controls]
    lines += ["", "enforced: the code refuses otherwise."]
    lines += ["supported: the code helps, and people do the rest."]
    lines += ["organisation: software cannot do this. None of this is legal advice."]
    failed = _failed(proof)
    if unproven := _open(proof):
        lines += ["", f"{len(unproven)} enforced controls were not tested, or only partly. Confirm"]
        lines += ["that what was left out does not apply here:", *(f"  {it}" for it in unproven)]
    return Outcome(
        1 if failed else 0,
        "\n".join(lines),
        {"controls": data, "ok": not failed, "open_conditions": unproven},
    )


def _failed(proof: dict[str, str]) -> list[str]:
    return [f"{name}: {said}" for name, said in proof.items() if _bad(said)]


def _bad(said: str) -> bool:
    return said != "pass" and not said.startswith((NOT_TESTED, PARTLY))


def _open(proof: dict[str, str]) -> list[str]:
    return [f"{name}: {said}" for name, said in proof.items() if said != "pass" and not _bad(said)]


def _prove(
    app: AppSpec | Platform, report: ConformanceReport | None = None, opener: str | None = None
) -> dict[str, str]:
    """Run what every enforced control names. ``control id`` to ``pass`` or what is wrong.

    A check that cannot be found or run counts against the claim. "Enforced" with no
    proof is the kind of table an auditor stops reading. The attacks run on a copy with the
    shipped parts, so on a platform with other parts they prove nothing about it.
    """
    spec = app if isinstance(app, AppSpec) else app.spec
    claims = [c for c in spec.profile.controls if c.coverage is Coverage.ENFORCED]
    named = {check for claim in claims for check in claim.checks}
    ours = {check for check in named if check.startswith("CW-")}
    if ours:
        report = report or _conform(app, ours, opener)
    elif report is None and any(claim.facts for claim in claims):
        # Only the ordinary calls, for the facts they ask for. The gate has them already.
        report = _conform(app, ())
    found = _run_tests(named - ours)
    proof = {}
    for claim in claims:
        states = {
            check: _state(report, check, frozenset(claim.facts))
            if report and check in ours
            else found[check]
            for check in claim.checks
        }
        proof[claim.id] = _combine(states)
        never = set(claim.facts).difference(*(report.facts.values() if report else ()))
        if never and not _bad(proof[claim.id]) and proof[claim.id] != NOT_TESTED:
            proof[claim.id] = f"{PARTLY}, no action here asks for {', '.join(sorted(never))}"
    return proof


def _state(report: ConformanceReport, check: str, facts: frozenset[str]) -> str:
    """What one conformance check says about a claim that rests on ``facts``."""
    from ..conformance.catalogue import WIRING_CHECK
    from ..conformance.report import NOT_TESTED as UNTRIED

    results = [r for r in report.results if r.check_id == check]
    if not results:
        return "no such check"
    if any(r.status == "fail" for r in results):
        return "fail"
    if report.status_of(WIRING_CHECK) == "fail":
        return f"was tried on other parts than this platform has ({WIRING_CHECK})"
    if facts:
        # Refusing without some other fact proves nothing about this claim.
        results = [
            r
            for r in results
            if r.capability is None or facts & report.facts.get(r.capability, frozenset())
        ]
    if not any(r.status == "pass" for r in results):
        return NOT_TESTED
    left = any(r.status != "pass" and r.detail.startswith(UNTRIED) for r in results)
    return PARTLY if left else "pass"


def _combine(states: dict[str, str]) -> str:
    if bad := [f"{check} {said}" for check, said in states.items() if _bad(said)]:
        return "FAIL: " + ", ".join(bad)
    if set(states.values()) <= {NOT_TESTED}:
        return NOT_TESTED
    left = [check for check, said in states.items() if said != "pass"]
    return f"{PARTLY}, without all of {', '.join(left)}" if left else "pass"


def _run_tests(tests: Collection[str]) -> dict[str, str]:
    """Run tests named by controls, in the current folder, with pytest.

    Each by itself, because pytest does not say to which test a skipped case belongs. A
    test with a case that was skipped, or that is expected to fail, proves nothing.
    """
    found = {test: "is not a check this can run" for test in tests}
    runnable = [test for test in sorted(tests) if _TEST.fullmatch(test)]
    present = [test for test in runnable if Path(test.partition("::")[0]).is_file()]
    found |= dict.fromkeys(runnable, "test file is not here")
    for test in present:
        done = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-rA", "--color=no", test],
            capture_output=True,
            text=True,
            check=False,
        )
        # Only what follows the last heading. What a test prints comes before it.
        _, heading, summary = done.stdout.rpartition(" short test summary info ")
        states = set(_STATE.findall(summary)) if heading else set()
        if states <= {"SKIPPED"}:
            found[test] = "did not run"
        elif states & {"FAILED", "ERROR", "XFAIL", "XPASS"} or done.returncode != 0:
            found[test] = "fail"
        else:
            found[test] = "ran only in part, cases were skipped" if len(states) > 1 else "pass"
    return found


# -- policy diff ----------------------------------------------------------------


def policy_diff(args: argparse.Namespace) -> Outcome:
    """What a policy change lets through that was stopped before."""
    changes = compare_files(args.old, args.new)
    widened = [c for c in changes if c.kind is ChangeKind.WIDENING]
    text = "\n".join(_change(c) for c in changes) or "no difference"
    if widened:
        text += f"\n{len(widened)} widening: a person must agree to each"
    return Outcome(1 if widened else 0, text, {"ok": not widened, "changes": _plain(changes)})


def _change(change: PolicyChange) -> str:
    return (
        f"{change.kind.value.upper():10} {change.path}: {change.why}\n"
        f"           {_short(change.before)} -> {_short(change.after)}"
    )


def _short(value: Any) -> str:
    text = str(sorted(value, key=str) if isinstance(value, frozenset) else value)
    return text if len(text) <= 160 else text[:157] + "..."


def _plain(changes: Iterable[PolicyChange]) -> list[dict[str, str]]:
    return [
        {
            "kind": c.kind.value,
            "path": c.path,
            "why": c.why,
            "before": _short(c.before),
            "after": _short(c.after),
        }
        for c in changes
    ]


# -- evidence -------------------------------------------------------------------


def evidence_export(args: argparse.Namespace) -> Outcome:
    """Write the whole chain to a file that can be checked without the platform.

    It holds open events only. Protected detail stays in the store, behind its reference.
    """
    if bool(args.app) == bool(args.store):
        raise CannotRun("give --store, or an --app that returns its Platform, one of the two")
    if not args.by.strip() or not args.reason.strip():
        raise CannotRun("say who takes the copy and why: it goes on the record")
    target = Path(args.out)
    if target.exists():
        raise CannotRun(f"{target} already exists, and evidence is not written over")
    if not target.parent.is_dir():
        raise CannotRun(f"there is no folder {target.parent}")
    try:
        if args.store:
            with closing(existing_store(Path(args.store))) as store:
                head = export_jsonl(store, target, reader=args.by, reason=args.reason)
        else:
            platform = load_app(args.app).built
            if platform is None:
                raise CannotRun("this app returns no Platform, so it has no store to export")
            head = export_jsonl(platform.store, target, reader=args.by, reason=args.reason)
    except EvidenceChainBroken as exc:
        return Outcome(
            1, f"BROKEN, and nothing was written: {exc}", {"ok": False, "problem": str(exc)}
        )
    text = (
        f"wrote {head.sequence} events to {target}, ending in {head.event_hash}\n"
        f"check it anywhere with: causeway evidence verify {target}\n"
        "Give an anchor and its public key along with it, by another route. Without them the "
        "file only shows that it agrees with itself."
    )
    data = {
        "ok": True,
        "file": str(target),
        "events": head.sequence,
        "head": head.event_hash,
    }
    return Outcome(0, text, data)


def evidence_anchor(args: argparse.Namespace) -> Outcome:
    """Sign where the chain ends now, with the app's own key, and write that to a file."""
    platform = load_app(args.app).built
    if platform is None:
        raise CannotRun("this app returns no Platform, so it has no store or key of its own")
    signer = platform.signer
    if args.public_key and not isinstance(signer, EcdsaSigner):
        raise CannotRun(
            "this app signs with a shared secret, so there is no public key to give away. "
            "Use EcdsaSigner if somebody outside must be able to check"
        )
    for path in filter(None, (args.out, args.public_key)):
        if Path(path).exists():
            raise CannotRun(f"{path} already exists, and it is not written over")
    try:
        held = anchor(platform.store, signer)
    except EvidenceChainBroken as exc:
        return Outcome(
            1, f"BROKEN, and nothing was written: {exc}", {"ok": False, "problem": str(exc)}
        )
    try:
        write_anchor(held, args.out)
        if args.public_key and isinstance(signer, EcdsaSigner):
            with Path(args.public_key).open("xb") as handle:
                handle.write(signer.public_key(held.key_id))
    except OSError as exc:
        raise CannotRun(f"{exc.filename} cannot be written: {exc.strerror}") from exc
    text = (
        f"anchored the chain at event {held.sequence} in {args.out}\n"
        "Keep it where nobody who can write the store can reach it. "
        "Events after it are not covered until the next anchor."
    )
    return Outcome(0, text, {"ok": True, "file": args.out, "anchored_at": held.sequence})


def evidence_verify(args: argparse.Namespace) -> Outcome:
    """Recompute an evidence chain, and hold it to an anchor if there is one."""
    target = load_app(args.app) if args.app else None
    return _verify(args, target)


def _verify(args: argparse.Namespace, target: Target | None) -> Outcome:
    if bool(args.file) == bool(args.store):
        raise CannotRun("give an exported file or --store, one of the two")
    path = Path(args.file or args.store)
    if not path.is_file():
        raise CannotRun(f"there is no file {path}")
    held = _read_anchor(Path(args.anchor)) if args.anchor else None
    signer = _anchor_signer(args, target, held) if held else None
    try:
        if args.file:
            head = verify_jsonl(path, held=held, signer=signer)
        else:
            with closing(StoreToCheck(path)) as store:
                store.verify()
                if held is not None and signer is not None:
                    verify_anchor(store, held, signer)
                head = store.head()
    except (EvidenceChainBroken, SignatureInvalid) as exc:
        return Outcome(1, f"BROKEN {path}: {exc}", {"ok": False, "problem": str(exc)})
    if head.sequence == 0:
        raise CannotRun(f"{path} holds no events, so there is nothing to check")
    text = f"intact: {head.sequence} events, ending in {head.event_hash}"
    text += (
        f"\nit contains the history anchored at event {held.sequence}"
        if held
        else "\nNo anchor was given. This shows the events agree with each other, "
        "not that none were cut off or that the whole chain was not rebuilt."
    )
    data = {
        "ok": True,
        "events": head.sequence,
        "head": head.event_hash,
        "anchored_at": held.sequence if held else None,
    }
    return Outcome(0, text, data)


def _read_anchor(path: Path) -> Anchor:
    try:
        return read_anchor(path)
    except (OSError, ValueError) as exc:
        raise CannotRun(f"{path} is not a readable anchor: {exc}") from exc


def _anchor_signer(args: argparse.Namespace, target: Target | None, held: Anchor) -> Signer:
    if args.public_key:
        try:
            pem = Path(args.public_key).read_bytes()
        except OSError as exc:
            raise CannotRun(f"{args.public_key} cannot be read: {exc.strerror}") from exc
        return EcdsaSigner(active_key_id=held.key_id, public_keys={held.key_id: pem})
    if target is not None and target.built is not None:
        return target.built.signer
    raise CannotRun(
        "checking an anchor needs a key: give --public-key, or an --app that returns the "
        "Platform it was signed with"
    )


# -- the gate -------------------------------------------------------------------


PARTS: Final = ("lint", "conformance", "controls", "policy", "evidence")


@dataclass(frozen=True, slots=True)
class Part:
    """One part of the gate and what it said."""

    name: str
    state: str
    """``pass``, ``fail``, ``skipped`` or ``could not run``."""
    reasons: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    """What it did not look at, or took on someone's word. Shown even when it passes."""


def _platform_notes(target: Target) -> list[str]:
    """What the attacks do not say about the platform that will run."""
    built = target.built
    if built is None:
        return ["--app gave no Platform, so nothing here looked at the one that will run"]
    where = f"this platform started as {built.environment}, with {type(built.store).__name__} and "
    where += f"{built.signer.algorithm} signatures"
    if built.environment != PRODUCTION:
        where += ": what the profile asks of production was not checked"
    notes = [where]
    lifetime = built.issuer._default_lifetime
    if lifetime > DEFAULT_LIFETIME:
        notes.append(
            f"its signed envelopes last {lifetime}, and the attacks ran with {DEFAULT_LIFETIME}: "
            "a copied one is good for as long, and so is a role that was taken away"
        )
    return notes


def gate(args: argparse.Namespace) -> Outcome:
    """Everything a release should pass, as one verdict.

    A part you leave out has to be named with ``--skip``, and the verdict repeats it. A
    gate that quietly checks less than it seems to is worse than none.
    """
    skip = set(args.skip)
    if "policy" not in skip and not args.against:
        raise CannotRun("say what to compare policy with: --against REF, or --skip policy")
    if skip == set(PARTS):
        raise CannotRun("every part is left out, so there is nothing to give a verdict on")
    if "evidence" not in skip and not (args.file or args.store):
        raise CannotRun("give --evidence FILE or --store FILE to verify, or --skip evidence")
    target = load_app(args.app)
    reports: list[ConformanceReport] = []

    def run_lint() -> list[str]:
        report = _lint(target, args.source)
        limits.extend(_lint_limits(report, target.spec))
        return [
            f"{f.rule} {f.path}:{f.line}: {f.message}"
            for f in report.findings
            if f.severity.value == "error"
        ]

    def run_conform() -> list[str]:
        from ..conformance.report import NOT_TESTED as UNTRIED

        # The platform itself when there is one, so that a guard put into it is seen.
        reports.append(_conform(target.built or target.spec, None, args.open_store))
        seen = {r.check_id for r in reports[0].results if r.status == "pass"}
        idle = sorted({r.check_id for r in reports[0].results if r.status != "fail"} - seen)
        if idle:
            notes["conformance"].append(f"had nothing to try in this app: {', '.join(idle)}")
        # A check that held on one capability says nothing about another.
        notes["conformance"] += [
            f"{r.check_id} {r.capability}: {r.detail}"
            for r in reports[0].results
            if r.status == "not_applicable" and r.detail.startswith(UNTRIED) and r.capability
        ]
        return [
            f"{r.check_id} {r.capability or 'app'}: {r.detail or r.title}"
            for r in reports[0].failures
        ] + [
            f"{r.check_id} store: {r.detail or r.title}"
            for r in (reports[0].store.failures if reports[0].store else ())
        ]

    def run_controls() -> list[str]:
        report = reports[0] if reports else None
        proof = _prove(target.built or target.spec, report, args.open_store)
        conditions.extend(_open(proof))
        return _failed(proof)

    def run_policy() -> list[str]:
        folders = [Path(place) for place in args.source] or [target.folder]
        found = compare_with(args.against, folders, target.spec)
        if args.accept_widening:
            accepted.extend(found.widening)
            return found.problems
        return found.problems + found.widening

    def run_evidence() -> list[str]:
        outcome = _verify(args, target)
        if outcome.code != 0:
            return [outcome.text]
        notes["evidence"] = outcome.text.splitlines()
        return []

    accepted: list[str] = []
    limits: list[str] = []
    notes = {"lint": limits, "conformance": _platform_notes(target)}
    conditions: list[str] = []
    work: dict[str, Callable[[], list[str]]] = {
        "lint": run_lint,
        "conformance": run_conform,
        "controls": run_controls,
        "policy": run_policy,
        "evidence": run_evidence,
    }
    parts = [
        Part(name, "skipped", ("left out with --skip",)) if name in skip else _part(name, check)
        for name, check in work.items()
    ]
    parts = [
        p if p.name in skip else replace(p, notes=tuple(notes.get(p.name, ()))) for p in parts
    ]
    states = {part.state for part in parts}
    code = 2 if "could not run" in states else 1 if "fail" in states else 0
    verdict = "PASS" if code == 0 else "FAIL"
    lines = [f"{verdict} {target.spec.name}, profile {target.spec.profile.id}"]
    if missed := sum(note.startswith("NOT READ") for note in limits):
        lines[0] += f" (lint left {missed} unread, listed below)"
    if skip:
        lines[0] += f"; left out: {', '.join(p.name for p in parts if p.name in skip)}"
    if "evidence" not in skip and not args.anchor:
        lines[0] += "; evidence not held to an anchor"
    for part in parts:
        lines.append(f"  {part.state:14}{part.name}")
        lines += [f"      {reason}" for reason in part.reasons[:20]]
        if len(part.reasons) > 20:
            lines.append(f"      and {len(part.reasons) - 20} more")
        lines += [f"      note: {note}" for note in part.notes]
    if conditions:
        lines[0] += f"; open conditions: {len(conditions)}"
        lines.append("  open: a person has to confirm that what was not tested does not apply here")
        lines += [f"      {item}" for item in conditions]
    if accepted:
        lines.append(f"  policy widening accepted, because: {args.accept_widening}")
        lines += [f"      {item}" for item in accepted]
    data = {
        "ok": code == 0,
        "partial": bool(skip),
        "app": target.spec.name,
        "profile": f"{target.spec.profile.id}@{target.spec.profile.version}",
        "parts": [
            {
                "name": p.name,
                "state": p.state,
                "reasons": list(p.reasons),
                "notes": list(p.notes),
            }
            for p in parts
        ],
        "open_conditions": conditions,
        "accepted_widening": {"because": args.accept_widening, "changes": accepted},
    }
    return Outcome(code, "\n".join(lines), data)


def _part(name: str, check: Callable[[], list[str]]) -> Part:
    try:
        reasons = check()
    except (CannotRun, CausewayError) as exc:
        return Part(name, "could not run", (str(exc),))
    except Exception as exc:  # one broken part must not hide what the others found
        return Part(name, "could not run", (f"{type(exc).__name__}: {exc}",))
    return Part(name, "fail" if reasons else "pass", tuple(reasons))

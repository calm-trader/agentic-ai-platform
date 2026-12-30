"""Commands that look for problems, and the gate that runs all of them."""

from __future__ import annotations

import argparse
import re
import subprocess
from collections.abc import Callable, Collection, Iterable
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from ..authority.ecdsa import EcdsaSigner
from ..authority.issuer import DEFAULT_LIFETIME
from ..authority.signer import Signer
from ..canonical import utc
from ..conformance import assessment
from ..conformance.assessment import Report, Result, evidence_options, omission
from ..errors import EvidenceChainBroken, SignatureInvalid
from ..evidence import (
    Anchor,
    anchor,
    export_jsonl,
    read_anchor,
    verify_jsonl,
    write_anchor,
)
from ..evidence.anchor import verified_head, write_bundle
from ..lint import LintReport, lint_app, lint_paths
from ..policy import strict
from ..policy.diff import ChangeKind
from ..profiles import Coverage
from ..registry.code import code_digest
from ..sdk.app import AppSpec
from ..sdk.platform import PRODUCTION
from ..sdk.release import PARTS as GATE_PARTS
from ..sdk.release import fact_cases, waivers
from ..stores.sqlite import has_store_mark
from . import proof as release
from .loading import CannotRun, Outcome, Target, close_stores, load_app, load_opener, table
from .packs import compare_files, compare_with
from .reading import StoreToCheck, existing_store

if TYPE_CHECKING:  # pragma: no cover
    from ..conformance import ConformanceReport
    from ..policy.diff import PolicyChange
    from ..sdk.platform import Platform

_TEST: Final = re.compile(r"tests/[A-Za-z0-9_/]+\.py(::[A-Za-z0-9_]+)+")
"""A test named by a control. Strict, because it becomes an argument to pytest."""

# -- lint -----------------------------------------------------------------------


def lint(args: argparse.Namespace) -> Outcome:
    """Routes around the guard, and weak declarations."""
    if not args.app and not args.paths:
        raise CannotRun("give --app, a path to read, or both")
    target = load_app(args.app) if args.app else None
    report = _lint(target, args.paths)
    return Outcome(report.verdict.exit_code, report.to_text(),
                   strict.parse_json(report.to_json(), ""))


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
    notes = [f"NOT READ {f.path}: {f.message}" for f in report.findings if assessment.unread(f)]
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
    report = _conform(target.built or target.spec, args.only, args.open_store)
    return Outcome(report.verdict.exit_code, report.as_text(), _results(report))


def _conform(
    app: AppSpec | Platform, only: Collection[str] | None, opener: str | None = None,
    *, controls_only: bool = False,
) -> ConformanceReport:
    try:
        from ..conformance import run_conformance
    except ImportError as exc:
        raise CannotRun("this installation has no conformance suite") from exc
    store = load_opener(opener) if opener is not None else None
    report = run_conformance(app, only=only, store=store)
    if opener is not None and report.store is None:
        raise CannotRun("--open-store: missing store report: run the contract")
    return replace(report, selected=frozenset()) if controls_only else report


def _results(report: ConformanceReport) -> Any:
    return strict.parse_json(report.as_json(), "conformance")


# -- controls -------------------------------------------------------------------


def controls(args: argparse.Namespace) -> Outcome:
    """The profile's control table, and with ``--run`` whether its claims hold here."""
    target = load_app(args.app)
    spec = target.spec
    if not args.run and args.open_store is not None:
        raise CannotRun("--open-store: needs a control run: add --run")
    reports: list[ConformanceReport] = []
    evidence: list[Result] = []
    proof = (_prove(target.built or spec, reports, args.open_store, evidence=evidence)
             if args.run else {})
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
    report = reports[0] if reports else None
    store = report.store if report else None
    if store:
        lines.extend(["", store.as_text()])
    decision = (assessment.controls_review(tuple(evidence), report.verdict if report else None)
                if args.run else assessment.review("control listing"))
    lines.extend(decision.problems)
    return Outcome(
        decision.exit_code, "\n".join(lines),
        {"controls": data, **decision.document(), "open_conditions": list(decision.issues),
         "conformance": _results(report) if report else None,
         "store_contract": store.as_document() if store else None},
    )


def _prove(
    app: AppSpec | Platform, reports: list[ConformanceReport] | None = None,
    opener: str | None = None, *, evidence: list[Result] | None = None,
    closed: dict[str, str] | None = None,
) -> dict[str, str]:
    spec = app if isinstance(app, AppSpec) else app.spec
    claims = [c for c in spec.profile.controls if c.coverage is Coverage.ENFORCED]
    named = {check for claim in claims for check in claim.checks}
    ours = {check for check in named if check.startswith("CW-")}
    report = reports[0] if reports else None
    if report is None and (ours or opener is not None or any(c.facts for c in claims)):
        report = _conform(app, ours, opener, controls_only=True)
        if reports is not None:
            reports.append(report)
    tests = _run_tests(named - ours)
    rows = assessment.claim_results(
        spec, report.verdict.results if report else (), tests,
        assessment.exceptions_for(spec) if closed is None else closed,
    )
    if evidence is not None:
        evidence.extend(rows)
        evidence.extend(assessment.test_results(spec.name, tests))
    return {row.key.id: row.reason for row in rows}


def _run_tests(tests: Collection[str]) -> dict[str, str]:
    found = {test: "is not a check this can run" for test in tests}
    for node in sorted(tests):
        if not _TEST.fullmatch(node):
            continue
        if not Path(node.partition("::")[0]).is_file():
            found[node] = "test file is not here"
            continue
        try:
            from ..conformance._results import checked
            from ..conformance.assessment import test_word
            found[node] = test_word(checked(Path.cwd(), [node])[node])
        except (ImportError, RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
            found[node] = f"incomplete tests: {exc}"
    return found


# -- policy diff ----------------------------------------------------------------


def policy_diff(args: argparse.Namespace) -> Outcome:
    """What a policy change lets through that was stopped before."""
    changes = compare_files(args.old, args.new)
    widened = [c for c in changes if c.kind is ChangeKind.WIDENING]
    text = "\n".join(_change(c) for c in changes) or "no difference"
    if widened:
        text += f"\n{len(widened)} widening: a person must agree to each"
    decision = assessment.review("policy", (_change(c) for c in widened))
    return Outcome(decision.exit_code, text, {**decision.document(), "changes": _plain(changes)})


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


def custody(args: argparse.Namespace) -> Outcome:
    platform = load_app(args.app).built
    if platform is None:
        raise CannotRun("custody: no platform: give an app with a sign-in verifier")
    try:
        token = input()
    except EOFError:
        raise CannotRun("custody: missing sign-in: supply the token on standard input") from None
    answers = platform.custody(reader=platform.sign_in(token), run_id=args.run,
                               action_id=args.action, subject_ref=args.subject_ref)
    return Outcome(assessment.review("evidence").exit_code, "\n".join(a.words() for a in answers), [
        {**a._asdict(), "since": a.since.isoformat(), "until": a.until and a.until.isoformat()}
        for a in answers
    ])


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
        return Outcome.reviewed(
            assessment.review("evidence", [str(exc)]), f"BROKEN: {exc}", {"problem": str(exc)}
        )
    text = (
        f"wrote {head.sequence} events to {target}, ending in {head.event_hash}\n"
        f"check it anywhere with: causeway evidence verify {target}\n"
        "Give an anchor and its public key along with it, by another route. Without them the "
        "file only shows that it agrees with itself."
    )
    data = {
        "file": str(target),
        "events": head.sequence,
        "head": head.event_hash,
    }
    return Outcome.reviewed(assessment.review("evidence"), text, data)


def evidence_anchor(args: argparse.Namespace) -> Outcome:
    """Sign where the chain ends now, with the app's own key, and write that to a file."""
    platform = load_app(args.app).built
    if platform is None:
        raise CannotRun("this app returns no Platform, so it has no store or key of its own")
    signer = platform.signer
    if args.bundle and not isinstance(signer, EcdsaSigner):
        raise CannotRun(
            "this app signs with a shared secret, so there is no public key to give away. "
            "Use EcdsaSigner if somebody outside must be able to check"
        )
    if Path(args.out).exists():
        raise CannotRun(f"{args.out} already exists, and it is not written over")
    try:
        held = anchor(platform.store, signer, now=platform.clock())
    except EvidenceChainBroken as exc:
        return Outcome.reviewed(
            assessment.review("evidence", [str(exc)]), f"BROKEN: {exc}", {"problem": str(exc)}
        )
    try:
        if args.bundle and isinstance(signer, EcdsaSigner):
            write_bundle(held, args.out, signer.public_key(held.key_id))
        else:
            write_anchor(held, args.out)
    except OSError as exc:
        raise CannotRun(f"{exc.filename} cannot be written: {exc.strerror}") from exc
    text = (
        f"anchored the chain at event {held.sequence} in {args.out}\n"
        "Keep it where nobody who can write the store can reach it. "
        "Events after it are not covered until the next anchor."
    )
    return Outcome.reviewed(assessment.review("evidence"), text,
                            {"file": args.out, "anchored_at": held.sequence})


def evidence_verify(args: argparse.Namespace) -> Outcome:
    """Recompute an evidence chain, and hold it to an anchor if there is one."""
    target = load_app(args.app) if args.app else None
    return _verify(args, target)


def _verify(args: argparse.Namespace, target: Target | None, build: str | None = None) -> Outcome:
    count = None
    try:
        evidence_options(args.anchor, args.public_key)
    except ValueError as exc:
        raise CannotRun(str(exc)) from exc
    if bool(args.file) == bool(args.store):
        raise CannotRun("give an exported file or --store, one of the two")
    path = Path(args.file or args.store)
    if not path.is_file():
        raise CannotRun(f"there is no file {path}")
    if args.file and has_store_mark(path):
        raise CannotRun("evidence: store supplied as an export: use --store FILE")
    held = _read_anchor(Path(args.anchor)) if args.anchor else None
    signer = _anchor_signer(args, target, held) if held else None
    try:
        if args.file:
            head = verify_jsonl(path, held=held, signer=signer)
        else:
            with closing(StoreToCheck(path)) as store:
                head = verified_head(store, held, signer, records=True)
                if build is not None:
                    count = store.other_builds(build)
                    if store.head() != head:
                        raise CannotRun("store: evidence changed during the count: check again")
    except (EvidenceChainBroken, SignatureInvalid) as exc:
        return Outcome.reviewed(assessment.review("evidence", [str(exc)]),
                                f"BROKEN {path}: {exc}", {"problem": str(exc)})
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
        "events": head.sequence,
        "head": head.event_hash,
        "anchored_at": held.sequence if held else None,
    }
    if count is not None:
        data["waiting_under_other_build"] = count
    return Outcome.reviewed(assessment.review("evidence"), text, data)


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


PARTS: Final = tuple(name for name in GATE_PARTS if name != "adapters")


def _platform_notes(target: Target) -> list[str]:
    """What the attacks do not say about the platform that will run."""
    built = target.built
    if built is None:
        return ["--app gave no Platform, so nothing here looked at the one that will run"]
    store = built._store
    name = type(store).__name__
    where = f"this platform started as {built.environment}, with {name} and "
    where += f"{built.signer.algorithm} signatures"
    if built.environment != PRODUCTION:
        where += ": what the profile asks of production was not checked"
    notes = [where]
    clock = getattr(store, "_clock", getattr(store, "clock", None))
    if clock is None:
        notes.append(f"{name} clock unknown: check it against the platform clock")
    elif clock != built.clock:
        notes.append(
            f"{name} uses a different clock from the platform: "
            "pass the same clock= to both for a disposal drill"
        )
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
    if args.proof is None:
        return _gate(args, "")
    if not args.proof.strip():
        raise CannotRun("--proof: empty path: name a file")
    with release.reserve(Path(args.proof)) as previous:
        try:
            return _gate(args, previous)
        except Exception as exc:
            if previous:
                raise CannotRun(f"{previous}. {exc}") from exc
            raise


def _gate(args: argparse.Namespace, previous: str) -> Outcome:
    if args.accept_widening is not None and not args.accept_widening.strip():
        raise CannotRun("--accept-widening: missing reason: say who agreed and why")
    evidence_options(args.anchor, args.public_key)  # before omissions
    skip = set(args.skip)
    supplied = release.exceptions(args.not_here)
    if args.proof:
        if not args.against:
            skip.add("policy")
        if not args.store and not args.file:
            skip.add("evidence")
    if args.anchor and "evidence" in skip:
        raise CannotRun("--anchor: evidence skipped: give --store or --evidence and check it")
    if args.open_store is not None and {"controls", "conformance"} <= skip:
        raise CannotRun("--open-store: no check selected: run controls or conformance")
    if "policy" not in skip and not args.against:
        raise CannotRun("say what to compare policy with: --against REF, or --skip policy")
    if skip == set(PARTS):
        raise CannotRun("every part is left out, so there is nothing to give a verdict on")
    if "evidence" not in skip and not (args.file or args.store):
        raise CannotRun("give --evidence FILE or --store FILE to verify, or --skip evidence")
    target = load_app(args.app)
    platform = target.platform()
    spec = target.spec
    closed = assessment.exceptions_for(spec) if "controls" not in skip else {}
    if unexpected := supplied.keys() - closed.keys():
        raise CannotRun(f"--not-here: cannot confirm {sorted(unexpected)}: remove the exception "
                        "and supply the missing sample or test")
    closed.update(supplied)
    reports: list[ConformanceReport] = []
    sources: list[str] = []
    comments: list[str] = []
    adapters: list[dict[str, Any]] = []
    adapter_rows: list[Result] = []
    control_rows: list[Result] = []
    claims: dict[str, str] = {}
    accepted: list[str] = []
    notes: dict[str, list[str]] = {}
    evidence: dict[str, tuple[str, ...]] = {}
    scopes: dict[str, str] = {}

    def run_lint() -> Report:
        report = _lint(target, args.source)
        notes["lint"] = _lint_limits(report, spec)
        sources.extend(report.files_read)
        if args.proof:
            comments.extend(release.waiver_ids(report, platform.code_digest.all))
        evidence["lint"] = tuple(comments)
        return report.verdict

    def run_conform() -> Report:
        app = platform if args.proof else target.built or spec
        report = _conform(app, None, args.open_store)
        reports.append(report)
        notes["conformance"] = [*_platform_notes(target), *report.substitutions()]
        scopes["conformance"] = "app"
        evidence["conformance"] = ()
        if args.open_store is not None and (store := report.store):
            scopes["conformance"] = "durable" if store.durable else "one connection"
            evidence["conformance"] = (args.open_store, store.store)
            notes["conformance"].extend(store.as_text().splitlines())
        return report.verdict

    def run_controls() -> Report:
        claims.update(_prove(target.built or spec, reports, args.open_store,
                             evidence=control_rows, closed=closed))
        notes["controls"] = [f"{r.key.id}: does not apply here: {', '.join(r.evidence)}"
                             for r in control_rows if r.evidence]
        extra = reports[0] if reports and "conformance" in skip else None
        if extra and extra.store:
            notes["controls"].extend(extra.store.as_text().splitlines())
        return assessment.controls_review(tuple(control_rows), extra.verdict if extra else None)

    def run_policy() -> Report:
        folders = [Path(place) for place in args.source] or [target.folder]
        found = compare_with(args.against, folders, spec)
        if args.accept_widening:
            accepted.extend(found.widening)
        evidence["policy"] = (args.against, *accepted)
        if accepted:
            evidence["policy"] += (args.accept_widening,)
        return assessment.review("policy", found.problems + ([] if accepted else found.widening))

    count = None

    def run_evidence() -> Report:
        nonlocal count
        outcome = _verify(args, target, platform.code_digest.all)
        count = outcome.data.get("waiting_under_other_build")
        notes["evidence"] = outcome.text.splitlines()
        return assessment.verified(outcome.code, outcome.text)

    def run_adapters() -> Report:
        from ..conformance.adapters import adapter_plan, check_adapters

        plan = adapter_plan(spec)
        results = check_adapters(spec)
        for result in results:
            row = result.observation()
            adapter_rows.append(replace(row, key=replace(row.key, part="adapters")))
            adapters.append({"check_id": result.check_id, "title": result.title,
                             **result.document()})
        evidence["adapters"] = fact_cases(set(plan))
        notes["adapters"] = [
            f"{r.check_id} {r.capability} {r.observation().state}: {r.detail}" for r in results
        ]
        return assessment.adapter_review(spec, plan, tuple(adapter_rows))

    work: dict[str, Callable[[], Report]] = {
        "lint": run_lint, "conformance": run_conform, "controls": run_controls,
        "policy": run_policy, "evidence": run_evidence, "adapters": run_adapters,
    }
    if not args.adapters:
        skip.add("adapters")
    rows: list[Result] = []
    parts: list[dict[str, Any]] = []
    conditions: list[str] = []

    def record(name: str, result: Report) -> None:
        row = assessment.part(name, spec.name, result)
        rows.append(replace(row, evidence=evidence.get(name, tuple(notes.get(name, ()))),
                            scope=scopes.get(name, "")))
        conditions.extend(result.issues)
        parts.append(assessment.part_document(row, notes.get(name, ()), result.problems))

    for name in GATE_PARTS:
        if name in skip:
            row = omission(name, target.spec.name, frozenset(args.skip))
            rows.append(row)
            parts.append(assessment.part_document(row, (), (row.reason,)))
            continue
        try:
            result = work[name]()
        except (Exception, SystemExit) as exc:
            result = assessment.review(name, missing=[f"{type(exc).__name__}: {exc}"])
        record(name, result)
    now = utc(platform.clock())
    ended = [f"{w.id}: waiver ended: remove it or approve a new waiver"
             for w in waivers(spec) if w.until < now.date()]
    if ended:
        record("waivers", assessment.review("waivers", ended))
    if args.proof and platform.code_digest != code_digest(platform.spec, platform.registry):
        reason = "the build changed after start: rebuild the platform and run the gate again"
        record("build", assessment.review("build", [reason]))
    decision = assessment.gate_review(spec, tuple(rows), proof=bool(args.proof))
    handlers = assessment.handlers(adapter_rows, args.adapters)
    scope = "declarations and guard" if "conformance" not in skip else "guard not checked"
    heading = f"{decision.heading} {spec.name}: {scope}; handlers {handlers}"
    if conditions:
        heading += f"; {len(conditions)} open, production will not start"
    if unread := sum(line.startswith("NOT READ") for line in notes.get("lint", ())):
        heading += f" (lint left {unread} unread, listed below)"
    lines = [heading]
    if args.proof or "conformance" not in skip:
        lines.append(f"  profile {spec.profile.id}")
    if skip - {"adapters"}:
        lines[-1] += f"; left out: {', '.join(name for name in PARTS if name in skip)}"
    if "evidence" not in skip and not args.anchor:
        lines[-1] += "; evidence not held to an anchor"
    if previous:
        lines.append(f"  {previous}")
    for item in parts:
        lines.append(f"  {item['state']:16}{item['name']}")
        lines += [f"      {reason}" for reason in item["reasons"]]
        lines += [f"      note: {note}" for note in item["notes"]]
    if accepted:
        lines.append(f"  policy widening accepted, because: {args.accept_widening}")
        lines += [f"      {item}" for item in accepted]
    if args.store:
        lines.append(f"  waiting under another build: {count if count is not None else 'unknown'}")
    lines.extend(f"  not here {name}: {why}" for name, why in closed.items())
    declared = list(release.declarations(platform, sources))
    if not args.adapters:
        declared.extend(f"{c.id}: ownership not tested on the real handler"
                        for c in spec.capabilities if c.handler)
    lines.extend(f"  {entry}" for entry in declared)
    if args.proof and decision.ok:
        close_stores()
        release.write(args.proof, platform, decision.results, closed, tuple(comments),
                      reports[0], tuple(control_rows), tuple(adapter_rows), now)
    data = {
        **decision.document(), "previous_proof": previous or None, "not_here": closed,
        "waiting_under_other_build": count, "declarations": declared,
        "handlers": handlers, "adapters": adapters,
        "partial": bool(skip - {"adapters"}) or bool(decision.issues),
        "controls": claims,
        "conformance": _results(reports[0]) if reports else None,
        "store_contract": (reports[0].store.as_document()
                           if reports and reports[0].store else None),
        "app": spec.name, "profile": f"{spec.profile.id}@{spec.profile.version}",
        "parts": parts, "open_conditions": conditions,
        "accepted_widening": {"because": args.accept_widening, "changes": accepted},
    }
    return Outcome(decision.exit_code, "\n".join(lines), data)


def failures(args: argparse.Namespace) -> Outcome:
    """Use the declarations only, even if the module holds a platform."""
    from ..failures import checks

    target = load_app(args.app)
    comments = release.comments(lint_paths([target.folder]))
    report = checks.run(target.spec, args.only, comments)
    return Outcome(report["exit_code"], checks.render(report), report)

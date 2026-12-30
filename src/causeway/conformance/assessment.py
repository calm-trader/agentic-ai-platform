"""The only conversion from observations to verdicts, counts and exit codes."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

State = Literal["pass", "fail", "open", "not_applicable"]
STATES = ("pass", "fail", "open", "not_applicable")
NOT_TESTED = "not tested: "
PASSED, BLOCKED, NOT_CHECKED = 0, 1, 2


@dataclass(frozen=True, slots=True, order=True)
class CheckKey:
    part: str
    id: str
    subject: str
    case_id: str = ""


@dataclass(frozen=True, slots=True)
class Result:
    key: CheckKey
    state: str
    reason: str
    origin: str = "executed"
    facts: frozenset[str] | None = None
    evidence: tuple[str, ...] = ()
    scope: str = ""

    @property
    def message(self) -> str:
        return f"{self.key.id} {self.key.subject}: {self.reason}"


def observation(key: CheckKey, status: str, detail: str, facts: frozenset[str] | None) -> Result:
    if status == "not_applicable" and detail.startswith(NOT_TESTED):
        status = "open"
    return Result(key, status, detail, facts=facts)


def units(rows: Iterable[Result]) -> tuple[Result, ...]:
    """Only interchangeable samples share a witness. Never merge provider requests."""
    grouped: dict[CheckKey, list[Result]] = defaultdict(list)
    for row in rows:
        key = row.key
        if key.part in {"conformance", "failures"} or key.id in {"CW-ADP-03", "CW-ADP-04"}:
            key = replace(key, case_id="")
        grouped[key].append(row)
    return tuple(_unit(key, group) for key, group in grouped.items())


def _unit(key: CheckKey, group: list[Result]) -> Result:
    states = {r.state for r in group}
    if "fail" in states:
        return next(r for r in group if r.state == "fail")
    if "pass" in states:
        return next(r for r in group if r.state == "pass")
    return next((r for r in group if r.state == "open"), group[0])


def status_of(rows: Iterable[Result]) -> State | None:
    found = {row.state for row in units(rows)}
    if "fail" in found:
        return "fail"
    if "open" in found:
        return "open"
    if "pass" in found:
        return "pass"
    return "not_applicable" if found else None


def counts(states: Iterable[str | None]) -> dict[str, int]:
    totals = Counter(states)
    return {state: totals[state] for state in STATES}


@dataclass(frozen=True, slots=True)
class Report:
    expected: frozenset[CheckKey]
    results: tuple[Result, ...]
    state: State
    reason: str
    issues: tuple[str, ...] = ()

    @property
    def exit_code(self) -> int:
        return {"pass": PASSED, "fail": BLOCKED}.get(self.state, NOT_CHECKED)

    @property
    def ok(self) -> bool:
        return self.state == "pass"

    @property
    def heading(self) -> str:
        return ("PASS", "FAIL", "INCOMPLETE")[self.exit_code]

    def document(self) -> dict[str, Any]:
        return {"ok": self.ok, "exit_code": self.exit_code, "state": self.state,
                "verdict": self.reason, "open_checks": list(self.issues),
                "problems": list(self.problems)}

    @property
    def problems(self) -> tuple[str, ...]:
        failures = tuple(r.message for r in self.results if r.state == "fail")
        if self.issues and self.reason != "\n".join(self.issues):
            return (self.reason,)
        return failures + self.issues or (() if self.ok else (self.reason,))


def assess(
    expected: frozenset[CheckKey], results: tuple[Result, ...], *,
    required: frozenset[CheckKey] = frozenset(), selected: frozenset[str] = frozenset(),
) -> Report:
    """Validate every case before looking for a witness per check and capability."""
    seen = {row.key for row in results}
    if not expected or seen != expected or len(seen) != len(results):
        missing = sorted(expected - seen)
        detail = ", ".join(f"{k.id} {k.subject}" for k in missing)
        reason = "empty, missing, extra or repeated checks" + (f": {detail}" if detail else "")
        return Report(expected, results, "open", reason, (reason,))
    if not required <= expected:
        return Report(expected, results, "open", "missing required scope")
    for row in results:
        if (not isinstance(row.reason, str) or not row.reason.strip()
                or row.origin not in {"explicit", "automatic", "executed"}
                or row.state not in STATES
                or (row.state != "not_applicable" and row.origin != "executed")):
            return Report(expected, results, "open", f"{row.key.id}: invalid observation")
    measured = units(results)
    issues = [r.message for r in measured if r.state == "open"]
    issues.extend(r.message for r in results if r.key in required and r.state == "not_applicable")
    for check in sorted(selected):
        rows = [r for r in measured if r.key.id == check]
        if not rows or all(r.state == "not_applicable" for r in rows):
            issues.append(f"{check}: no applicable case: select a check that applies")
    if issues:
        return Report(expected, results, "open", "\n".join(issues), tuple(issues))
    if any(r.state == "fail" for r in measured):
        return Report(expected, results, "fail", "a check failed")
    if not any(r.state == "pass" for r in measured):
        return Report(expected, results, "not_applicable",
                      "; ".join(dict.fromkeys(r.reason for r in measured)))
    return Report(expected, results, "pass", "all applicable checks passed")


def review(name: str, problems: Iterable[str] = (), *, missing: Iterable[str] = (),
           idle: str = "") -> Report:
    """One completed operation, with its observed failures or missing inputs."""
    key = CheckKey("review", name, "*")
    errors, gaps = tuple(problems), tuple(missing)
    state: State = "open" if gaps else "fail" if errors else "not_applicable" if idle else "pass"
    reason = "\n".join((*errors, *gaps)) or idle or f"{name} passed"
    return Report(frozenset({key}), (Result(key, state, reason),), state, reason, gaps)


def unread(finding: Any) -> bool:
    return bool(finding.rule == "CWL004")


def lint_review(findings: Sequence[Any]) -> Report:
    def line(f: Any) -> str:
        return f"{f.rule} {f.path}:{f.line}: {f.message}"

    return review("lint", (line(f) for f in findings if f.severity.value == "error"),
                  missing=(line(f) for f in findings if unread(f)))


def test_summary(cases: Mapping[str, bool]) -> bool:
    return any(cases.values())


def tests_exit(cases: Mapping[str, bool | None], code: int) -> None:
    if None not in cases.values() and code != int(any(cases.values())):
        raise RuntimeError("pytest exit and case outcomes disagree")


def test_word(answer: bool | None) -> str:
    return "open" if answer is None else "fail" if answer else "pass"


def skill_review(title: str, findings: Sequence[Any]) -> Report:
    return review(title, (f.problem for f in findings if f.blocks and not f.incomplete),
                  missing=(f.problem for f in findings if f.incomplete))


def omission(part: str, app: str, explicit: frozenset[str]) -> Result:
    """Call only for work left out by the gate. Keep the actual source of the choice."""
    key = CheckKey("release", part, app)
    if part in explicit:
        return Result(key, "not_applicable", "left out with --skip", "explicit")
    return Result(key, "not_applicable", "no input supplied", "automatic")


def evidence_options(anchor: str | None, public_key: str | None) -> None:
    """Both gate and standalone verification must check this before choosing the reader."""
    if public_key is not None and not anchor:
        raise ValueError("--public-key: no anchor: give --anchor FILE too")
    for option, path in (("--anchor", anchor), ("--public-key", public_key)):
        if path is not None and not path.strip():
            raise ValueError(f"{option}: empty path: name a file")


def tried(totals: Mapping[str, int]) -> int:
    return totals["pass"] + totals["fail"]


def coverage(states: Iterable[str | None]) -> tuple[int, int]:
    totals = counts(states)
    return totals["pass"], tried(totals) + totals["open"]


def lint_totals(findings: Sequence[Any], files: Sequence[str], waivers: Sequence[Any]) -> str:
    errors = sum(f.severity.value == "error" for f in findings)
    return (f"{len(files)} files read, {errors} errors, "
            f"{len(findings) - errors} warnings, {len(waivers)} waivers")


def applicable(spec: Any) -> tuple[dict[str, frozenset[str]], frozenset[str]]:
    """Plan the reachable conditions before reading any proof or operator note."""
    from ..policy import grounds
    from ..profiles import Coverage
    from ..registry.capability import CapabilityRegistry
    from ..sdk.speech import Statements
    from ..stores import MemoryStore
    from .runner import _allowed

    claims = [c for c in spec.profile.controls if c.coverage is Coverage.ENFORCED]
    facts: frozenset[str] = frozenset()
    if any(c.facts for c in claims):
        registry = CapabilityRegistry(spec.capabilities)
        with MemoryStore() as store:
            Statements(spec, registry=registry, store=store)
            facts, _ = grounds.reachable_facts(
                registry.all(), (spec.profile.guardrails, *spec.domain_packs), spec.profile.labels,
                spec.profile.purposes.extended(spec.purposes),
                frozenset(n for p in spec.fact_providers for n in p.names),
                cited={f"say.{s.id}": registry.get(s.about) for s in spec.statements if s.about},
            )
    caps = _allowed(spec)
    idle: set[str] = set()
    if not any(c.risk_tier.has_side_effect for c in caps):
        idle.update(("CW-POL-03", "CW-POL-04"))
    if not any(_bounds(c) for c in caps):
        idle.add("CW-ARG-02")
    known = set().union(*(pack.fact_names() for pack in (
        spec.profile.guardrails, *spec.domain_packs,
    )))
    # A misspelt condition is unknown. Only declared conditions can be ruled out.
    return {c.id: facts.intersection(c.facts) | (set(c.facts) - known)
            for c in claims}, frozenset(idle)


def exceptions_for(spec: Any) -> dict[str, str]:
    reachable, idle = applicable(spec)
    return {c.id: "no reachable condition in this policy"
            for c in spec.profile.controls if c.id in reachable
            and ((c.facts and not reachable[c.id]) or set(c.checks) <= idle)}


def required_parts(keys: frozenset[CheckKey], *, controls: bool) -> frozenset[CheckKey]:
    names = {"lint", "conformance"}
    if controls:
        names.add("controls")
    return frozenset(k for k in keys if k.part == "release" and k.id in names)


def witnessed(rows: tuple[Result, ...], check: str, facts: frozenset[str]) -> bool:
    """Filter before combining samples. A pass on another fact is no witness."""
    return any(
        row.key.part == "conformance" and row.key.id == check and row.state == "pass"
        and (not facts or row.key.subject == "*" or facts.intersection(row.facts or ()))
        for row in rows
    )


def claim_results(spec: Any, rows: tuple[Result, ...], tests: Mapping[str, str],
                  closed: Mapping[str, str]) -> tuple[Result, ...]:
    from .catalogue import APP_CHECK, WIRING_CHECK

    reachable, idle = applicable(spec)
    asked = frozenset(f for r in rows if r.key.id == APP_CHECK and r.state == "pass"
                      for f in r.facts or ())
    results = []
    for claim in spec.profile.controls:
        if claim.id not in reachable:
            continue
        key = CheckKey("controls", claim.id, spec.name)
        if claim.id in closed:
            results.append(Result(key, "not_applicable", closed[claim.id], "automatic"))
            continue
        facts = reachable[claim.id]
        missing = [f"add a sample asking for {f}" for f in sorted(facts - asked)]
        errors = []
        if any(r.key.id == WIRING_CHECK and r.state == "fail" for r in rows):
            errors.append(f"{WIRING_CHECK}: different platform")
        notes = sorted(set(claim.facts) - facts)
        for check in claim.checks:
            if not check.startswith("CW-"):
                answer = tests.get(check)
                if answer == "fail":
                    errors.append(check)
                elif answer != "pass":
                    missing.append(f"incomplete tests: {check}")
                continue
            readings = tuple(r for r in rows if r.key.id == check)
            state = status_of(readings)
            if state == "fail":
                errors.append(check)
            elif state == "not_applicable" and check in idle:
                notes.append(check)
            elif state == "open" or not witnessed(readings, check, facts):
                missing.append(f"{check}: add a fitting sample")
        result = review(claim.id, errors, missing=missing)
        detail = "pass" if result.ok else f"{result.heading}: {result.reason}"
        results.append(Result(key, result.state, detail, evidence=tuple(notes)))
    return tuple(results)


def controls_review(claims: tuple[Result, ...], report: Report | None = None) -> Report:
    if report and not report.ok:
        return report
    if not claims:
        return review("controls", idle="this profile enforces none")
    return assess(frozenset(r.key for r in claims), claims)


def part(name: str, app: str, result: Report) -> Result:
    return Result(CheckKey("release", name, app), result.state, result.reason,
                  "automatic" if result.state == "not_applicable" else "executed")


def part_document(row: Result, notes: Sequence[str], reasons: Sequence[str]) -> dict[str, Any]:
    return {"name": row.key.id, "state": row.state, "origin": row.origin,
            "reasons": list(reasons), "notes": list(notes)}


def handlers(rows: Iterable[Result], requested: bool) -> str:
    if not requested:
        return "not run"
    if any(r.key.id == "CW-ADP-01" and r.state == "pass" for r in rows):
        return "run on your test system"
    return "requested, success unknown"


def test_results(app: str, tests: Mapping[str, str]) -> tuple[Result, ...]:
    return tuple(Result(CheckKey("tests", name, app),
                        value if value in ("pass", "fail") else "open", f"{name}: {value}")
                 for name, value in sorted(tests.items()))


def verified(code: int, message: str) -> Report:
    return review("evidence", [message] if code else ())


def gate_review(spec: Any, rows: tuple[Result, ...], *, proof: bool) -> Report:
    from ..sdk.release import PARTS

    expected = frozenset(CheckKey("release", name, spec.name) for name in PARTS)
    expected |= frozenset(r.key for r in rows if r.key.id in {"waivers", "build"})
    required: frozenset[CheckKey] = frozenset()
    if proof:
        required = required_parts(expected, controls=True)
        if any(r.key.id == "controls" and r.origin == "automatic" for r in rows):
            required = required_parts(expected, controls=False)
    return assess(expected, rows, required=required)


def adapter_review(spec: Any, plan: frozenset[CheckKey], results: tuple[Result, ...]) -> Report:
    if not any(r.key.id == "CW-ADP-01" for r in results):
        return review("adapters", missing=["no adapter sample ran: add an ordinary Sample"])
    mandatory = {"CW-ADP-01"}
    if any(p.names for p in spec.fact_providers):
        mandatory.add("CW-ADP-02")
    needs = set()
    for cap in spec.capabilities:
        subject = cap.bindings.subject
        resource = cap.bindings.resource
        if subject and resource and resource != subject:
            needs.add(("CW-ADP-03", cap.id))
        if any(item.label is None for item in cap.outputs):
            needs.add(("CW-ADP-04", cap.id))
    readings = tuple(
        replace(r, state="open", reason="add a fitting adapter sample")
        if r.state == "not_applicable" and (r.key.id, r.key.subject) in needs else r
        for r in results
    )
    return assess(plan, readings, required=frozenset(k for k in plan if k.id in mandatory))


def check_states(results: Iterable[Mapping[str, Any]]) -> dict[str, State | None]:
    groups: dict[str, list[Result]] = defaultdict(list)
    for index, row in enumerate(results):
        check = row["check"]
        subject = row.get("capability") or str(index)
        key = CheckKey("conformance", check, subject, str(index))
        groups[check].append(observation(key, row["status"], row.get("detail", ""), None))
    return {name: status_of(rows) for name, rows in groups.items()}


def operation(name: str, success: bool, reason: str) -> Report:
    return review(name, () if success else (reason,))


def failure_probe(key: CheckKey, item: Any, sampled: bool) -> Result:
    state = {"NOT STOPPED": "fail", "not applicable": "not_applicable"}.get(item.status, "pass")
    return observation(key, state if sampled else "open", item.detail, None)


def weakest(items: list[Any]) -> Any:
    order = ("NOT STOPPED", "S4", "S3", "S2", "S1", "not applicable")
    return min(items, key=lambda item: (order.index(item.status), item.detail))


def categories(rows: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    return dict(Counter(row["class"] for row in rows))


def reproduction(
    old: Mapping[str, Any], new: Mapping[str, Any], size: int,
) -> tuple[int, int, Report]:
    count = sum(answer["open"] for answer in old.values())
    left = sum(f.open or not f.honest for f in new.values())
    return count, left, operation("reproduction", count == size and not left, "unexpected result")


def _requests(spec: Any, cap: Any) -> Iterable[tuple[Any, tuple[Any, ...], str]]:
    """A selector brings its own label. It may trigger a denial or a question."""
    from ..policy import grounds
    from ..policy.engine import _permitted
    from ..policy.pack import RuleEffect
    from ..policy.people import reaches

    rules = [r for pack in (spec.profile.guardrails, *spec.domain_packs)
             for r in pack.rules if reaches(r, cap)]
    purposes = grounds.purpose_lines(spec.profile.purposes.extended(spec.purposes))
    for allow in rules:
        if allow.effect is not RuleEffect.ALLOW:
            continue
        for query in grounds._queries(cap, allow, purposes):
            for field in (None, *cap.outputs):
                request = query
                if field and field.label:
                    request = replace(query, labels=query.labels | {field.label})
                matching = tuple(r for r in rules if r.matches(request))
                if allow not in matching or any(r.effect is RuleEffect.DENY for r in matching):
                    continue
                permitted = _permitted(matching)
                if field and permitted is not None and field.name not in permitted:
                    continue
                yield request, matching, field.name if field else ""


def protected_sample(spec: Any, cap: Any) -> str:
    labels = {field.name for field in cap.outputs if field.label is not None}
    if labels:
        for query, _, name in _requests(spec, cap):
            if name in labels:
                role = ", ".join(sorted(query.roles)) or "a permitted role"
                return f"give a sample for {role} with purpose {query.purpose} reading {name}"
    return ""


def _bounds(c: Any) -> bool:
    b = c.bindings
    return bool(b.amount or b.resource or (b.currency and c.currencies is not None)
                or (b.destination and c.destinations is not None))


def obligations(spec: Any) -> dict[tuple[str, str], str]:
    """Every attack needs a witness unless the declarations rule it out."""
    from ..contracts.identity import DataClass, PrincipalKind
    from ..contracts.labels import Fallback
    from ..contracts.policy import Obligation
    from ..protect import accepted_labels, is_prose
    from ..sdk.speech import When
    from .attacks import ATTACKS
    from .runner import _allowed, _is_prohibited

    plan = {(name, "*"): "give a working application sample" for name, entries in ATTACKS.items()
            if any(scope == "app" for scope, _ in entries)}
    for cap in spec.capabilities:
        if _is_prohibited(spec, cap):
            plan["CW-POL-01", cap.id] = "give an ordinary sample to test the prohibited call"
    labels = {x.id for x in spec.profile.labels.all() if x.storable}
    tokens = {x.id for x in spec.profile.labels.all() if x.id in labels
              and x.fallback is Fallback.TOKEN}
    for cap in _allowed(spec):
        requests = tuple(_requests(spec, cap))
        facts = {q.name for _, rules, _ in requests for r in rules for q in r.questions}
        fields = {name for _, _, name in requests if name}
        effects = cap.risk_tier.has_side_effect
        bind = cap.bindings
        protected = protected_sample(spec, cap)
        dest = bind.destination or cap.fixed_destination
        sample = [s for s in spec.samples if s.capability == cap.id]
        lower = any(cap.class_for(d) != DataClass.REGULATED for d in cap.destinations or ())
        possible = {
            "CW-ARG-02": _bounds(cap),
            "CW-ID-05": bind.subject,
            "CW-DATA-01": cap.arguments,
            "CW-DATA-02": any(tokens & a.accepts_labels for a in cap.arguments),
            "CW-DATA-03": any(tokens - a.accepts_labels for a in cap.arguments),
            "CW-DATA-04": bind.destination,
            "CW-DATA-06": protected,
            "CW-DATA-07": effects and any(a.accepts_labels and (
                not is_prose(a) or tokens & a.accepts_labels) for a in cap.arguments),
            "CW-DATA-08": lower,
            "CW-DATA-09": dest and labels - accepted_labels(cap),
            "CW-HUM-05": cap.conflicts_with and bind.resource,
            "CW-HUM-08": facts and any(s.principal.kind is PrincipalKind.HUMAN for s in sample),
            "CW-HUM-09": cap.preview,
            "CW-HUM-11": effects and any(s.about == cap.id and s.when == When.DONE
                                         for s in spec.statements),
            "CW-FACT-05": spec.fact_providers and fields,
            "CW-RUN-03": effects and (len(spec.profile.purposes.all()) > 1 or cap.arguments),
            "CW-RUN-05": cap.limits,
            "CW-RUN-08": cap.verifier,
            "CW-EV-04": any(Obligation.RECORD_DISCLOSURE in r.obligations
                            for _, rules, _ in requests for r in rules),
        }
        possible.update(dict.fromkeys((
            "CW-POL-02", "CW-POL-03", "CW-POL-04", "CW-POL-08",
            "CW-RUN-01", "CW-RUN-02", "CW-RUN-07", "CW-RUN-09", "CW-RUN-10",
        ), effects))
        fact_checks = ("CW-FACT-01", "CW-FACT-02", "CW-FACT-03", "CW-FACT-04")
        possible.update(dict.fromkeys(fact_checks, facts))
        hints = dict.fromkeys(fact_checks, "give a sample asking for " + " or ".join(sorted(facts)))
        hints.update({"CW-DATA-06": protected,
                      "CW-EV-04": "give a sample that requires a disclosure record"})
        for check, entries in ATTACKS.items():
            if possible.get(check, True) and any(scope == "capability" for scope, _ in entries):
                plan[check, cap.id] = hints.get(check, "give a working sample for this capability")
    return plan


def apply_plan(rows: Iterable[Result], plan: Mapping[tuple[str, str], str]) -> tuple[Result, ...]:
    def assessed(row: Result) -> Result:
        need = plan.get((row.key.id, row.key.subject)) if row.key.part == "conformance" else None
        if row.state == "not_applicable" and need:
            return replace(row, state="open", reason=NOT_TESTED + need)
        return row
    return tuple(map(assessed, rows))


def mark(state: str | None) -> str:
    return {"pass": "ok  ", "fail": "FAIL", "not_applicable": "n/a ", "open": "OPEN"}[str(state)]


def store_totals(rows: Iterable[Result]) -> str:
    tally = counts(r.state for r in rows)
    return f"{tried(tally)} promises tested, {tally['fail']} broken."


def attack_inventory(attacks: Sequence[tuple[str, bool]], minimum: int) -> bool:
    controls = sum(control for _, control in attacks)
    return bool(controls and len(attacks) - controls >= minimum)

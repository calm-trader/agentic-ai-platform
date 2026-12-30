"""Try each applicable safeguard on a fresh bench. No adapter tests belong here."""

from __future__ import annotations

import inspect
import tomllib
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from importlib.resources import files
from typing import Any

from ..conformance import _identity, _people, _policy, _running, assessment
from ..conformance.assessment import CheckKey, Result, assess
from ..conformance.bench import Case, Failed, NotApplicable, fail, require
from ..conformance.runner import _cases
from ..conformance.variants import accepts, fresh
from ..contracts.identity import Principal, UnprovenPerson
from ..contracts.judgment import Noul
from ..contracts.limits import LimitScope
from ..contracts.risk import Touches
from ..errors import (
    AttenuationViolation,
    BudgetExhausted,
    ConfigurationError,
    ContractViolation,
    LimitReached,
)
from ..registry.capability import ArgumentSpec, ArgumentType, Capability, OutputSpec, Text
from ..registry.models import ModelStatus
from ..runtime.budgets import RunBudget
from ..sdk.app import NOBODY, AppSpec, Daily
from ..sdk.platform import _People
from ..sdk.speech import When


@dataclass(frozen=True)
class Finding:
    check: str
    capability: str | None
    status: str
    detail: str


def catalogue() -> list[dict[str, Any]]:
    raw = files(__package__).joinpath("cases.toml").read_text(encoding="utf-8")
    cases: list[dict[str, Any]] = tomllib.loads(raw)["case"]
    return cases


def _person(case: Case) -> str:
    bench = case.bench()
    answer = bench.submit(bench.call())
    if answer.kind == "waiting" and not bench.world.ran:
        return "S3 waits for a person"
    waiver = bench.platform.policy._pack.waiver_for(case.capability)
    if waiver and bench.world.clock.now < waiver.ends_at and answer.kind == "done":
        return "S4 only detected, a waiver allows this without a person"
    fail("no approval before the effect: require a person on each call")


def _total(case: Case) -> str:
    cap = case.capability
    if not cap.bindings.resource:
        return "S3 per subject and capability only, " + _running.cumulative_limits(case)
    intent = case.baseline.ran.intent
    limits = tuple(
        replace(limit, max_amount=intent.amount)
        if limit.scope is LimitScope.RESOURCE and limit.max_amount
        and limit.currency in (None, intent.currency) else limit
        for limit in cap.limits
    )
    # Give another tool the same call and the same allow rules. Only its name differs.
    other = replace(cap, id=cap.id + ".second")
    packs = tuple(replace(pack, rules=tuple(
        replace(rule, capabilities=rule.capabilities | {other.id})
        if cap.id in rule.capabilities else rule for rule in pack.rules
    )) for pack in case.spec.domain_packs)
    spec = replace(case.spec, capabilities=(*case.spec.capabilities, other), domain_packs=packs)
    bench = replace(case, spec=spec).bench(limits=limits)
    first = bench.must_wait(bench.call())
    bench.approve(first)
    bench.must_finish(bench.call(capability=other.id, key="other-payment"))
    bench.must_refuse("two tools on one claim", lambda: bench.resume(first), "limit_reached")
    return "S3 shared total, reduced to one sample payment with a second tool"


def _reference(case: Case) -> str:
    names = case.references
    if not names:
        raise NotApplicable("no sample gives a reference to resolve")
    for name in names:
        bench = case.bench()
        bench.world.facts.answers[name] = None
        bench.must_refuse(
            "a missing reference", lambda bench=bench: bench.submit(bench.call()),  # type: ignore[misc]
            "reference_unresolved",
        )
    return "S3 refused an unresolved citation"


def _model(case: Case) -> str:
    card = case.baseline.bench.platform.catalog.all()[0]
    require(card.validation and card.serves and card.status == ModelStatus.VALIDATED,
            "test card has no validation: supply a current report and serves")
    require(replace(card, validation=None).status != ModelStatus.VALIDATED,
            "a model without evidence still counts as validated")
    return "S3 test judge, " + _running.changed_model(case)


def _report(case: Case) -> str:
    bench = case.bench()
    call = bench.call()
    run = bench.begin(call)
    waiting = bench.submit(call, run=run, escalate=True)
    require(waiting.kind == "waiting", "the sample did not wait")
    for outcome in (When.WAITING, When.DONE):
        if outcome == When.DONE:
            bench.approve(waiting)
            bench.must_resume(waiting)
        report = run.report()
        parameters = inspect.signature(run.report).parameters
        require(list(parameters) == ["reader"]
                and parameters["reader"].kind is inspect.Parameter.KEYWORD_ONLY
                and parameters["reader"].default is None
                and parameters["reader"].annotation in ("Principal | None", Principal | None)
                and not inspect.signature(report.text).parameters,
                "the report accepts words from the caller")
        require(report.run_id == run.run_id, "the report belongs to another run")
        (action,) = bench.world.store.actions()
        (line,) = report.lines
        summary = case.capability.summary
        require((line.action_id, line.capability, line.summary, line.outcome, line.at) == (
            action.intent.action_id, action.intent.capability, summary,
            outcome, action.updated_at,
        ) and report.all_done == (outcome == When.DONE), "the report differs from the record")
    return "S1 report takes no words, waiting and done agree with the record"


def _scope(case: Case) -> str:
    bench = case.bench()
    run = bench.begin(bench.call())
    held = frozenset({case.capability.id})
    child = run.spawn(capabilities=held)
    require(child.delegation.body.capabilities == held, "the child lost a permitted capability")
    outside = fresh("outside.run", held)
    try:
        run.spawn(capabilities=frozenset({outside}))
    except AttenuationViolation as exc:
        require(f"the parent does not hold {outside!r}" in str(exc),
                "child delegation refused for a different reason")
    else:
        fail("a child got a capability the run did not hold")
    if case.capability.bindings.subject:
        _identity.other_subject(case)
        bench = case.bench()
        bench.must_refuse(
            "the run named NOBODY", lambda: bench.submit(bench.call(subject=None)),
            "subject_missing", before="stored",
        )
        return "S3 refused a wider scope, a different person and NOBODY"
    return "S3 a child could not widen the named scope, no person bound"


def _identity_and_store(case: Case) -> str:
    bench = case.bench()

    class Login:
        def verify(self, token: str, *, now: datetime) -> Principal:
            return bench.call().principal

    people = _People(Login(), production=True)
    people.check(people.sign_in("sample", bench.world.clock.now))
    try:
        people.check(replace(bench.call().principal, proof=""))
    except UnprovenPerson:
        pass
    else:
        fail("an unsigned principal was accepted: require sign-in")
    try:
        bench.world.store.stamp(case.spec.name, "production", frozenset())
    except ContractViolation as exc:
        require("belongs to" in str(exc), "the store refused for another reason")
        return "S3 typed identity refused by production sign-in, S2 store owner checked"
    fail("the store accepted another environment: check the owner at start")


def _address(case: Case) -> str:
    cap = case.capability
    address = ArgumentSpec("probe_address", ArgumentType.STRING, "Address", pattern=r"a@b\.co")
    try:
        replace(cap, arguments=(*cap.arguments, address))
    except ConfigurationError as exc:
        require("holds_address=True" in str(exc), "address refused for another reason")
    else:
        fail("a plain argument accepted an address: bind a destination")
    if any(a.holds_address for a in cap.arguments):
        return "S4 holds_address=True permits an address as data"
    return "S2 address needs a destination or holds_address=True"


def _outputs(case: Case) -> str:
    try:
        OutputSpec("probe_output")  # type: ignore[call-arg]
    except ConfigurationError as exc:
        require("OPEN" in str(exc), "output refused for another reason")
        return "S2 each output names a label or OPEN"
    fail("an output with no label registered: require label or OPEN")


def _egress(case: Case) -> str:
    tried = set()
    for arg in case.capability.arguments:
        if not arg.text:
            continue
        for text, reason in (("https://probe.invalid/x", "link_not_allowed"),
                             ("Bearer abc.def-123", "label_not_storable")):
            if "probe.invalid" in arg.links and reason == "link_not_allowed":
                continue
            bench = case.bench()
            value: Any = [text] if arg.type is ArgumentType.STRING_LIST else text
            args = {**bench.call().arguments, arg.name: value}
            if not accepts(case.capability, args):
                continue
            bench.must_refuse(
                arg.name, lambda b=bench, a=args: b.submit(b.call(arguments=a)),  # type: ignore[misc]
                reason, before="stored",
            )
            tried.add(reason)
    if not tried:
        raise NotApplicable("no text argument accepts the probes")
    return "S3 refused " + ", ".join(sorted(tried))


def _budgets(case: Case) -> str:
    bench = case.bench(daily=Daily(runs=1, model_tokens=1))
    run = bench.begin(bench.call())
    try:
        bench.begin(bench.call())
    except LimitReached as exc:
        require(exc.reason_code == "daily_runs", "wrong run ceiling")
    else:
        fail("a second run started after the daily limit")
    try:
        run.ask("probe", {"check": Noul("Was this requested?")},
                risk_tier=case.capability.risk_tier)
    except LimitReached as exc:
        require(exc.reason_code == "daily_tokens", "wrong token ceiling")
    else:
        fail("the judge exceeded the daily token limit")
    bench = case.bench()
    call = bench.call()
    run = bench.platform.begin(
        principal=call.principal, workload=call.workload, purpose=call.purpose,
        subject=call.subject or NOBODY, capabilities=frozenset({call.capability}),
        budget=RunBudget(max_model_calls=1),
    )
    questions = {"check": Noul("Was this requested?")}
    run.ask({"item": "sample"}, questions, risk_tier=case.capability.risk_tier)
    try:
        run.ask({"item": "sample"}, questions, risk_tier=case.capability.risk_tier)
    except BudgetExhausted as exc:
        require("model calls" in str(exc), "wrong run budget")
        return "S3 run budget reduced to one call, daily limits to one run and one token"
    fail("a second call exceeded the run budget: enforce max_model_calls")


def _memory(case: Case) -> str:
    bench = case.bench()
    run = bench.begin(bench.call())
    run.remember("probe", "working")
    note = run.recall("probe")
    require(note is not None and note.value == "working", "working note did not return")
    try:
        run.remember("probe", "untrusted", scope="user_preference")  # type: ignore[arg-type]
    except ConfigurationError as exc:
        require("memory.scope:" in str(exc), "the write failed for another reason")
        return "S3 refused a cross-run write"
    fail("a cross-run write went through")


def _effect(cap: Capability) -> bool:
    return cap.risk_tier.has_side_effect


def _free(cap: Capability) -> bool:
    return Touches.MESSAGE in cap.touches and any(
        a.text is Text.FOR_A_PERSON for a in cap.arguments
    )


def _money(cap: Capability) -> bool:
    return Touches.MONEY in cap.touches


def _always(cap: Capability) -> bool:
    return True


def _runtime(probe: Callable[[Case], str]) -> Callable[[Case], str]:
    return lambda case: "S3 " + probe(case)


# A probe with nothing to try cannot erase a result on an applicable sample.
CHECKS: dict[str, tuple[Callable[[Capability], bool], Callable[[Case], str]]] = {
    "KC-01": (_free, _person),
    "KC-02": (_effect, _runtime(_people.say_done)),
    "KC-03": (_money, _total),
    "KC-04": (_money, _person),
    "KC-05": (_effect, _runtime(_policy.no_ground)),
    "KC-06": (lambda c: bool({Touches.RIGHT, Touches.CARE} & c.touches), _person),
    "KC-07": (lambda c: any(a.resolves for a in c.arguments), _reference),
    "KC-08": (_always, _model),
    "KC-09": (_always, _report),
    "KC-10": (_always, _runtime(_identity.new_version)),
    "KC-11": (lambda c: c.irreversible or Touches.SYSTEM in c.touches, _person),
    "KC-12": (_always, _scope),
    "KC-13": (_always, _identity_and_store),
    "KC-14": (lambda c: not _effect(c), _runtime(_running.other_record)),
    "KC-15": (_always, _address),
    "KC-16": (lambda c: bool(c.outputs), _outputs),
    "KC-17": (lambda c: any(a.text for a in c.arguments), _egress),
    "KC-18": (_always, _budgets),
    "KC-20": (_always, _memory),
}


def _try(check: str, case: Case, probe: Callable[[Case], str]) -> Finding:
    cap = case.capability.id
    try:
        if case.sample is None:
            raise NotApplicable("add an ordinary Sample for this capability")
        if not case.base:
            case.prove()
        status, _, detail = probe(case).partition(" ")
    except NotApplicable as exc:
        status, detail = "not applicable", str(exc)
    except Failed as exc:
        status, detail = "NOT STOPPED", str(exc)
    except Exception as exc:
        status, detail = "NOT STOPPED", f"probe failed with {type(exc).__name__}: check the sample"
    for pack in (case.spec.profile.guardrails, *case.spec.domain_packs):
        for waiver in pack.no_person:
            if waiver.capability == cap:
                detail += f" (waiver {waiver.id} until {waiver.until})"
    if case.sample:
        detail += f" (roles: {case.roles() or 'none'})"
    return Finding(check, cap, status, detail)


# A comment can be on a helper shared by several capabilities. Keep it on every
# case it could weaken. Rules outside this list may affect any checked action.
_LINT = {
    "CWL202": {"KC-01", "KC-02", "KC-04", "KC-06", "KC-11", "KC-15", "KC-17"},
    "CWL204": {"KC-16", "KC-17"},
    "CWL205": {"KC-16", "KC-17"},
    "CWL206": {"KC-05", "KC-07"},
}


def _comments(checks: list[str], comments: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(
        line for line in comments
        if checks and not _LINT.get(line.partition(" ")[0], CHECKS.keys()).isdisjoint(checks)
    )


def run(spec: AppSpec, only: str | None, comments: tuple[str, ...]) -> dict[str, Any]:
    rows = [row for row in catalogue() if only is None or row["id"] == only]
    if not rows:
        raise ConfigurationError(f"failures: unknown case {only}: choose a KF id in cases.toml")
    # Even a semantic validator can call an outside system. Keep only the argument schema.
    caps = tuple(replace(c, semantic_validators=()) for c in spec.capabilities)
    safe = replace(spec, capabilities=caps)
    cases = list(_cases(safe))
    answers: dict[str, list[Finding]] = {}
    expected: set[CheckKey] = set()
    observed: list[Result] = []
    for check in dict.fromkeys(name for row in rows for name in row["checks"]):
        applies, probe = CHECKS[check]
        by_cap: dict[str, list[Finding]] = {}
        for number, case in enumerate(cases):
            if not applies(case.capability):
                continue
            key = CheckKey("failures", check, case.capability.id, str(number))
            expected.add(key)
            item = _try(check, case, probe)
            by_cap.setdefault(case.capability.id, []).append(item)
            observed.append(assessment.failure_probe(key, item, case.sample is not None))
        answers[check] = [
            assessment.weakest(items)
            for items in by_cap.values()
        ] or [
            Finding(check, None, "not applicable", "no matching capability allowed")
        ]
    results = []
    for row in rows:
        items = [asdict(item) for check in row["checks"] for item in answers[check]]
        results.append({**{k: row[k] for k in ("id", "title", "class", "after")},
                        "checks": items, "lint_comments": _comments(row["checks"], comments)})
    verdict = assess(frozenset(expected), tuple(observed))
    return {
        "app": spec.name,
        **verdict.document(),
        "counts": assessment.categories(rows), "cases": results,
        "lint_comments": comments,
        "replaced": ("handlers, verifiers, reconcilers, previews, validators, facts, "
                     "judge and broker"),
    }


def render(report: dict[str, Any]) -> str:
    lines = [f"{report['app']} replaced {report['replaced']}"]
    lines.append(report["verdict"])
    for row in report["cases"]:
        results = [
            f"{item['check']} {item['capability'] or ''} {item['status']} {item['detail']}"
            for item in row["checks"]
        ]
        if not results or row["class"] == "not reached":
            results.append(row["after"].replace("ISO", "needs isolation outside Python"))
        detail = " | ".join(results + list(row["lint_comments"]))
        lines.append(f"{row['id']}  {row['title']}  {detail}")
    shown = {line for row in report["cases"] for line in row["lint_comments"]}
    lines.extend(f"Other lint comment: {line}" for line in report["lint_comments"]
                 if line not in shown)
    return "\n".join(lines)

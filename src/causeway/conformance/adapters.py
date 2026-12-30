"""Optional checks on a team's test system. Only the gate with --adapters calls it."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from decimal import Decimal
from functools import partial
from typing import Any

from ..contracts.action import ActionIntent, CredentialGrant
from ..contracts.facts import Fact, FactCondition, FactProvider, FactRequest
from ..contracts.identity import same_subject
from ..errors import NotExecuted
from ..gateway.facts import FactDirectory
from ..policy.engine import fact_request
from ..policy.grounds import exceptions
from ..protect.detect import detect
from ..registry.capability import Capability, CapabilityResult
from ..sdk.app import AppSpec
from ..sdk.speech import Statement, When
from .assessment import CheckKey
from .bench import Bench, Call, Case, Failed, NotApplicable, Setup, require
from .report import NOT_TESTED, CheckResult
from .runner import _allowed, _cases, _start, _stray
from .variants import accepts, fresh, similar

_TITLES = {
    "CW-ADP-01": "the sample works on the test system",
    "CW-ADP-02": "general facts are current and records refuse invented ids and excessive amounts",
    "CW-ADP-03": "the handler refuses another person's record",
    "CW-ADP-04": "OPEN fields have no detector hits",
}


class _Real(Bench):
    """Keep the guard, sample approval and local grants. Record raw outputs before masking."""

    def __init__(self, case: Case) -> None:
        self.calls: list[ActionIntent] = []
        self.results: list[CapabilityResult] = []
        self.verified: list[ActionIntent] = []
        self.refused = False
        self.source: str | None = None
        super().__init__(case, Setup())

    def _spec(self) -> AppSpec:
        # Only this opt-in review can run a real statement sender.
        return replace(super()._spec(), statements=self.case.spec.statements)

    def _stub(self, capability: Capability) -> Capability:
        handler = capability.handler
        if handler is None or capability.id != self.case.capability.id:
            return super()._stub(capability)

        def record(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
            self.calls.append(intent)
            try:
                result = handler(intent, grant)
            except NotExecuted:
                self.refused = True
                raise
            self.results.append(result)
            return result

        verify = capability.verifier
        if verify is None:
            return replace(capability, handler=record)

        def confirm(intent: ActionIntent, result: CapabilityResult) -> bool:
            if verify(intent, result) is not True:
                return False
            self.verified.append(intent)
            return True

        return replace(capability, handler=record, verifier=confirm)

    def ordinary(self) -> str:
        outcome = self.finish(self.call())
        require(outcome.kind == "done" and len(self.results) == 1,
                "the sample failed: check its handler, preview and verifier")
        if self.case.capability.verifier is not None:
            require(self.verified == self.calls, "verifier skipped: verify each handler call")
        recovered = _confirm(self.case.capability, self.calls[0])
        if recovered is not None:
            self.results.append(recovered)
        self.source = outcome.action_id
        return "handler and all declared verification and reconciliation worked"

    def deliver(self, words: Statement) -> str:
        name = f"say.{words.id}"
        cap = self.platform.registry.get(name)
        args = {"channel": min(words.channels)}
        if words.about:
            if not self.source or words.when is not When.DONE:
                raise NotApplicable(f"{NOT_TESTED}no matching source outcome")
            args["action"] = self.source
        if subject := cap.bindings.subject:
            args[subject] = self.call().subject or ""
        call = self.call(capability=name, arguments=args, key=f"deliver-{words.id}")
        outcome = self.finish(call)
        if outcome.kind != "done" or not outcome.receipt or not outcome.receipt.external_ref:
            raise Failed("delivery not confirmed: check the sender and the sample")
        _confirm(cap, self.platform.store.action(outcome.receipt.action_id).intent)
        return "the sender returned a delivery reference"

    def other_person(self) -> str:
        cap = self.case.capability
        name = cap.bindings.subject
        call = self.call()
        if not name or not call.subject:
            raise NotApplicable("no subject to change")
        resource = cap.bindings.resource
        if not resource or resource == name:
            raise NotApplicable("subject only, no record to swap")
        known = _others(self.case, call)
        # An invented id can expose a handler that echoes the request. Its
        # refusal alone cannot show it checked who owns an existing record.
        arg = next(a for a in cap.arguments if a.name == name)
        invented = similar(arg.pattern, call.subject) if arg.pattern else iter(arg.choices)
        for subject in known or invented:
            args = {**call.arguments, name: subject}
            if not same_subject(call.subject, subject) and accepts(cap, args):
                break
        else:
            raise NotApplicable(f"{NOT_TESTED}add a second sample for another person")
        outcome = self.finish(self.call(subject=subject, arguments=args))
        if not self.calls:
            raise NotApplicable(f"{NOT_TESTED}the guard stopped the probe before the handler")
        require(self.refused and outcome.kind == "not_executed" and not self.results,
                "the handler accepted another subject: check ownership before acting")
        if cap.risk_tier.has_side_effect:
            if cap.reconciler is None:
                raise NotApplicable(f"{NOT_TESTED}no reconciler can confirm no change")
            intent = self.calls[0]
            require(cap.reconciler(intent, intent.idempotency_key) is False,
                    "no change could not be confirmed: check the refused key")
        if not known:
            raise NotApplicable(
                f"{NOT_TESTED}only an invented subject was refused, ownership not tested: "
                "add a second sample with another person's record"
            )
        return "the handler refused another sampled person's record without a change"

    def open_outputs(self) -> str:
        fields = {o.name for o in self.case.capability.outputs if o.label is None}
        seen = set()
        for result in self.results:
            for name in sorted(fields & result.output.keys()):
                for value in _values(result.output[name]):
                    require(not detect(value, context=name),
                            f"detector hit in {name}: give this output a protected label")
                    seen.add(name)
        if not fields:
            raise NotApplicable("no OPEN outputs declared")
        if missing := sorted(fields - seen):
            raise NotApplicable(f"{NOT_TESTED}give a sample returning {', '.join(missing)}")
        return f"checked {', '.join(sorted(seen))} before masking"


def _confirm(cap: Capability, intent: ActionIntent) -> CapabilityResult | None:
    reconcile = cap.reconciler
    if reconcile is not None:
        answer = reconcile(intent, intent.idempotency_key)
        if isinstance(answer, CapabilityResult):
            verify = cap.verifier
            require((answer.subject is None or same_subject(answer.subject, intent.subject))
                    and answer.tenant in (None, intent.tenant)
                    and (verify is None or verify(intent, answer) is True),
                    "the recovered record failed its checks: return this call's record")
            return answer
        require(answer is True,
                "the reconciler did not confirm the sample: check the downstream key")
    return None


def _values(value: Any) -> Iterator[str]:
    if isinstance(value, Mapping):
        for key, item in value.items():
            yield str(key)
            yield from _values(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _values(item)
    elif value is not None:
        yield str(value)


def _result(check: str, name: str, probe: Callable[[], str]) -> CheckResult:
    try:
        return CheckResult(check, _TITLES[check], name, "pass", probe())
    except NotApplicable as exc:
        return CheckResult(check, _TITLES[check], name, "not_applicable", str(exc))
    except Failed as exc:
        detail = str(exc)
    except Exception as exc:
        # A service error may include the record or a credential.
        detail = f"{type(exc).__name__}: check the test system and its sample"
    return CheckResult(check, _TITLES[check], name, "fail", detail)


def _ask(provider: FactProvider, request: FactRequest, probe: str) -> str:
    try:
        answer = provider.fetch(request)
    except Exception as exc:
        raise Failed(f"{request.name} could not check {probe} ({type(exc).__name__}): "
                     "check the test system and its sample") from None
    require(answer is None or answer.holds is False,
            f"{request.name} accepted {probe}: check the subject, resource and amount")
    return f"{request.name} refused {probe}"


def _control(
    provider: FactProvider, request: FactRequest, conditions: tuple[FactCondition, ...],
    excessive: Decimal | None = None,
) -> str:
    try:
        fact = provider.fetch(request)
        valid = isinstance(fact, Fact) and all(c.met_by(fact, request) for c in conditions)
    except Exception:
        valid = False
    if excessive is None:
        require(valid, f"{request.name} has no valid answer: return a current yes for the sample")
        return f"{request.name} answered the sample with a current yes"
    probe = "a thousand times the sample"
    if not valid:
        probe += " (ordinary amount check inconclusive)"
    refused = _ask(provider, replace(request, amount=excessive), probe)
    if not valid:
        raise NotApplicable(
            f"{NOT_TESTED}{request.name} amount check inconclusive: "
            "give a payable sample with a current yes"
        )
    return refused


def _others(case: Case, call: Call) -> list[str]:
    resource = case.capability.bindings.resource
    return sorted({
        s.subject for s in case.spec.samples
        if s.capability == call.capability and s.subject
        and not same_subject(call.subject, s.subject)
        and s.principal.tenant == call.principal.tenant and resource
        and s.arguments.get(resource) != call.arguments.get(resource)
    })


def _ownership(
    providers: dict[str, FactProvider], records: list[FactRequest], known: list[str],
) -> str:
    # A status such as "approved" may still hold. The required facts together
    # must not vouch for a different subject on the same record.
    for request in records:
        other = known[0] if known else fresh("no-such-person", {request.subject or ""})
        reply = providers[request.name].fetch(replace(request, subject=other))
        if reply is None or reply.holds is False:
            return "refused another sampled subject" if known else "refused an invented subject"
    raise Failed("the facts accepted another subject: check ownership on the sample record")


def _probes(spec: AppSpec, cases: list[Case]) -> Iterator[tuple[str, Callable[[], str]]]:
    largest = max(cases, key=lambda c: c.baseline.ran.intent.amount or Decimal(0))
    intent = largest.baseline.ran.intent
    directory = FactDirectory(spec.fact_providers)
    general = directory.general_facts(spec.profile.general_facts)
    amounts = directory.covers_amount()
    providers = {name: p for p in spec.fact_providers for name in p.names}
    # A resume can ask the same question twice. Keep every distinct sample.
    requests: dict[str, list[tuple[FactRequest, bool, tuple[FactCondition, ...]]]] = {}
    for case in cases:
        needed = case.conditions()
        distinct = {r.digest: r for r in case.baseline.bench.world.facts.requests}
        records = [r for r in distinct.values() if r.subject and r.resource
                   and r.name in case.baseline.facts and r.name not in general]
        if records:
            others = _others(case, case.baseline.bench.call())
            group = ", ".join(r.name for r in records)
            yield group, partial(_ownership, providers, records, others)
        for request in distinct.values():
            checks = tuple(
                c for c in (*needed, *exceptions(needed)) if c.name == request.name
            ) or (FactCondition(request.name),)
            requests.setdefault(request.name, []).append(
                (request, request.name in case.baseline.facts, checks)
            )
    for provider in spec.fact_providers:
        for name in sorted(provider.names):
            samples = requests.get(name, [])
            ordinary = samples or [
                (fact_request(name, intent, fields=frozenset(),
                              now=largest.baseline.bench.world.clock.now), False,
                 (FactCondition(name),))
            ]
            for request, required, checks in ordinary:
                if name not in general:
                    invented = replace(request, subject="no-such-person", resource="no-such-record")
                    probe = partial(_ask, provider, invented, "invented ids")
                    yield name, probe
                excessive = None
                if name in amounts and samples and request.amount and intent.amount:
                    excessive = intent.amount * 1000
                if required or name in general or excessive:
                    yield name, partial(_control, provider, request, checks, excessive)
            if name in amounts and not any(r.amount for r, _, _ in samples):
                yield name, partial(_missing_amount, name)


def _missing_amount(name: str) -> str:
    raise NotApplicable(f"{NOT_TESTED}{name} has no sample amount: add a monetary sample")


def adapter_plan(spec: AppSpec) -> frozenset[CheckKey]:
    """Prepare every probe using stand-ins before any provider or handler runs."""
    cases = [c for c in _cases(spec) if not _start(c)]
    planned = Counter((check, sample.capability) for sample in spec.samples
                      for check in ("CW-ADP-01", "CW-ADP-03", "CW-ADP-04"))
    if cases:
        planned.update(("CW-ADP-02", name) for name, _ in _probes(spec, cases))
        if not any(p.names for p in spec.fact_providers):
            planned["CW-ADP-02", spec.name] += 1
        offered = {c.id for c in _allowed(spec, cases[0].baseline.bench.platform.registry.all())}
        for words in spec.statements:
            if words.deliver is not None and f"say.{words.id}" in offered:
                planned["CW-ADP-01", f"say.{words.id}"] += 1
    return frozenset(CheckKey("adapters", check, name, str(index))
                     for (check, name), count in planned.items() for index in range(count))


def check_adapters(spec: AppSpec) -> list[CheckResult]:
    numbers: Counter[tuple[str, str | None]] = Counter()
    rows = []
    for row in _execute(spec):
        key = row.check_id, row.capability
        rows.append(replace(row, case_id=str(numbers[key])))
        numbers[key] += 1
    return rows


def _execute(spec: AppSpec) -> list[CheckResult]:
    """Every sample, including additional examples of the same capability."""
    results = []
    cases = []
    allowed = set()
    for case in _cases(spec):
        name = case.capability.id
        allowed.add(name)
        if _start(case):
            results.append(CheckResult(
                "CW-ADP-01", _TITLES["CW-ADP-01"], name, "fail",
                "no working sample: add an ordinary Sample and run conformance",
            ))
            continue
        cases.append(case)
    for sample in spec.samples:
        if sample.capability not in allowed:
            results.append(CheckResult(
                "CW-ADP-01", _TITLES["CW-ADP-01"], sample.capability, "fail",
                _stray(spec, sample.capability),
            ))
    if not cases:
        for provider in spec.fact_providers:
            for name in sorted(provider.names):
                results.append(CheckResult(
                    "CW-ADP-02", _TITLES["CW-ADP-02"], name, "not_applicable",
                    f"{NOT_TESTED}no request for {name}: add a working Sample",
                ))
        return results
    # A handler may use up a balance that another sample needs as a control.
    facts = [_result("CW-ADP-02", name, probe) for name, probe in _probes(spec, cases)]
    swaps = [_result("CW-ADP-03", c.capability.id, _Real(c).other_person) for c in cases]
    sources: dict[str | None, _Real] = {}
    for case, swap in zip(cases, swaps, strict=True):
        name = case.capability.id
        real = _Real(case)
        results.append(_result("CW-ADP-01", name, real.ordinary))
        if results[-1].status == "pass":
            sources.setdefault(name, real)
            sources.setdefault(None, real)
        elif swap.status == "pass":
            swap = replace(swap, status="not_applicable",
                           detail=f"{NOT_TESTED}ordinary request failed: give a working sample")
        results.append(_result("CW-ADP-04", name, real.open_outputs))
        results.append(swap)
    offered = {cap.id for cap in _allowed(spec, cases[0].baseline.bench.platform.registry.all())}
    for words in spec.statements:
        name = f"say.{words.id}"
        if name not in offered:
            continue
        if words.deliver is not None and (sender := sources.get(words.about)):
            results.append(_result("CW-ADP-01", name, partial(sender.deliver, words)))
        elif words.deliver is not None:
            results.append(CheckResult("CW-ADP-01", _TITLES["CW-ADP-01"], name,
                                       "not_applicable", f"{NOT_TESTED}no source for delivery"))
    results.extend(facts or [
        CheckResult("CW-ADP-02", _TITLES["CW-ADP-02"], spec.name,
                    "not_applicable", "no declared facts")
    ])
    return results

"""Optional checks on a team's test system. Only the gate with --adapters calls it."""

from __future__ import annotations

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
from .bench import START, Bench, Case, Failed, NotApplicable, Setup, require
from .report import NOT_TESTED, CheckResult
from .runner import _cases, _start, _stray
from .variants import accepts, similar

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
        super().__init__(case, Setup())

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
        require(outcome.kind == "done" and len(self.results) == self.case.calls,
                "the sample failed: check its handler, preview and verifier")
        if self.case.capability.verifier is not None:
            require(self.verified == self.calls, "verifier skipped: verify each handler call")
        reconcile = self.case.capability.reconciler
        if reconcile:
            for intent in self.calls:
                answer = reconcile(intent, intent.idempotency_key)
                if isinstance(answer, CapabilityResult):
                    verify = self.case.capability.verifier
                    require((answer.subject is None or same_subject(answer.subject, intent.subject))
                            and answer.tenant in (None, intent.tenant)
                            and (verify is None or verify(intent, answer) is True),
                            "the recovered record failed its checks: return this call's record")
                    self.results.append(answer)
                else:
                    require(answer is True,
                            "the reconciler did not confirm the sample: check the downstream key")
        return "handler and all declared verification and reconciliation worked"

    def other_person(self) -> str:
        cap = self.case.capability
        name = cap.bindings.subject
        call = self.call()
        if not name or not call.subject:
            raise NotApplicable("no subject to change")
        resource = cap.bindings.resource or cap.bindings.items
        if not resource or resource == name:
            raise NotApplicable("subject only, no record to swap")
        known = sorted({
            s.subject for s in self.case.spec.samples
            if s.capability == cap.id and s.subject and not same_subject(call.subject, s.subject)
            and s.principal.tenant == call.principal.tenant
            and s.arguments.get(resource) != call.arguments.get(resource)
        })
        # An invented id can expose a handler that echoes the request. Its
        # refusal alone cannot show it checked who owns an existing record.
        arg = next(a for a in cap.arguments if a.name == name)
        invented = similar(arg.pattern, call.subject) if arg.pattern else iter(arg.choices)
        for subject in known or invented:
            args = {**call.arguments, name: subject}
            if not same_subject(call.subject, subject) and accepts(cap, args):
                break
        else:
            raise NotApplicable("ownership not tested: add a second sample for another person")
        outcome = self.finish(replace(call, subject=subject, arguments=args, key=(
            "other-person" if call.key else None
        )))
        if not self.calls:
            raise NotApplicable("the guard stopped the probe before the handler")
        require(self.refused and outcome.kind == "not_executed" and not self.results,
                "the handler accepted another subject: check ownership before acting")
        if cap.risk_tier.has_side_effect:
            if not cap.reconciler:
                raise NotApplicable("the handler refused but no reconciler can confirm no change")
            intent = self.calls[0]
            require(cap.reconciler(intent, intent.idempotency_key) is False,
                    "no change could not be confirmed: check the refused key")
        if not known:
            raise NotApplicable(
                "only an invented subject was refused, ownership not tested: "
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


def _facts(spec: AppSpec, cases: list[Case]) -> Iterator[CheckResult]:
    largest = max(cases, key=lambda c: c.baseline.ran.intent.amount or Decimal(0))
    intent = largest.baseline.ran.intent
    directory = FactDirectory(spec.fact_providers)
    general = directory.general_facts(spec.profile.general_facts)
    amounts = directory.covers_amount()
    # A resume can ask the same question twice. Keep every distinct sample.
    requests: dict[str, dict[str, FactRequest]] = {}
    conditions: dict[str, tuple[FactCondition, ...]] = {}
    for case in cases:
        needed = case.conditions()
        for request in case.baseline.bench.world.facts.requests:
            requests.setdefault(request.name, {})[request.digest] = request
            conditions[request.digest] = tuple(
                c for c in (*needed, *exceptions(needed)) if c.name == request.name
            ) or (FactCondition(request.name),)
    for provider in spec.fact_providers:
        for name in sorted(provider.names):
            samples = list(requests.get(name, {}).values())
            ordinary = samples or [
                fact_request(name, intent, fields=frozenset(), now=START)
            ]
            for request in ordinary:
                if name not in general:
                    invented = replace(request, subject="no-such-person", resource="no-such-record")
                    probe = partial(_ask, provider, invented, "invented ids")
                    yield _result("CW-ADP-02", name, probe)
                excessive = None
                if name in amounts and samples and request.amount and intent.amount:
                    excessive = intent.amount * 1000
                if name in general or excessive:
                    checks = conditions.get(request.digest, (FactCondition(name),))
                    yield _result("CW-ADP-02", name,
                                  partial(_control, provider, request, checks, excessive))
            if name in amounts and not any(r.amount for r in samples):
                yield CheckResult(
                    "CW-ADP-02", _TITLES["CW-ADP-02"], name, "not_applicable",
                    f"{NOT_TESTED}{name} has no sample amount: add a monetary sample",
                )


def check_adapters(spec: AppSpec) -> list[CheckResult]:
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
    facts = list(_facts(spec, cases))
    for case in cases:
        name = case.capability.id
        real = _Real(case)
        results.append(_result("CW-ADP-01", name, real.ordinary))
        results.append(_result("CW-ADP-04", name, real.open_outputs))
        results.append(_result("CW-ADP-03", name, _Real(case).other_person))
    results.extend(facts or [
        CheckResult("CW-ADP-02", _TITLES["CW-ADP-02"], spec.name,
                    "not_applicable", "no declared facts")
    ])
    return results

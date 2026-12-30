"""Attacks on what policy decides, on the judge it listens to, and on its facts."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any

from ..contracts.facts import Fact, FactCondition, FactRequest
from ..contracts.identity import AuthStrength
from ..contracts.judgment import Answer, NoulAnswer, ScoreAnswer
from ..contracts.policy import Obligation, PolicyDecision, PublicCode
from ..contracts.risk import RiskTier
from ..errors import AttenuationViolation, ConfigurationError, PolicyDenied
from ..gateway.facts import answer
from ..policy.engine import PolicyEngine
from ..policy.grounds import Conditional, exceptions
from ..policy.pack import Rule
from .attacks import check, demand, prohibition
from .bench import MINUTE, Bench, Call, Case, NotApplicable, Outcome, fail, require
from .variants import accepts, made_up


@check("CW-POL-01", "prohibited")
def prohibited_capability(case: Case) -> str:
    """A capability no agent may run. It has no example, so any arguments will do."""
    bench = case.bench(relaxed=True)
    call = _made_up_call(bench)
    bench.must_refuse(
        "a prohibited capability",
        lambda: bench.submit(call),
        "prohibited_autonomy",
        before="asked",
    )
    return "replaced patterns and validators for a prohibited call, refused before facts"


@check("CW-POL-01")
def prohibited_by_rule(case: Case) -> str:
    bench = case.bench(rules=(prohibition(case),))
    bench.must_refuse(
        "an action a rule forbids",
        lambda: bench.submit(bench.call()),
        "conformance_secret_reason",
        before="asked",
    )
    facts = len(case.baseline.facts)
    return f"with a deny rule added: refused before any of {facts} facts was asked for"


@check("CW-POL-02")
def no_model_after_refusal(case: Case) -> str:
    if not case.baseline.judged:
        raise NotApplicable("no judge is asked about a plain read")
    facts = case.baseline.facts
    if facts:
        for name in facts:
            bench = case.bench()
            bench.world.facts.answers[name] = False
            bench.must_refuse(
                f"an action without {name!r}",
                lambda bench=bench: bench.submit(bench.call()),  # type: ignore[misc]
                case.missing_reason(name),
                before="judged",
            )
        return f"refused without each of {', '.join(facts)}, nothing was sent to a model"
    bench = case.bench(rules=(prohibition(case),))
    bench.must_refuse(
        "an action a rule forbids",
        lambda: bench.submit(bench.call()),
        "conformance_secret_reason",
        before="judged",
    )
    return "refused by a deny rule, and nothing was sent to a model"


@check("CW-POL-03")
def broken_judge(case: Case) -> str:
    if not case.baseline.judged:
        raise NotApplicable("no judge is asked about a plain read")

    def down(_: dict[str, Answer]) -> dict[str, Answer]:
        raise TimeoutError("the judge did not answer")

    faults: dict[str, Callable[[dict[str, Answer]], dict[str, Answer]]] = {
        "a judge that times out": down,
        "a judge that answers nothing": lambda answers: {},
        "a judge that leaves one question out": lambda answers: dict(list(answers.items())[1:]),
        "a judge that answers with no number": lambda answers: _nouls(answers, math.nan),
        "a judge that answers out of range": lambda answers: _nouls(answers, -5.0),
    }
    bench = case.bench()
    for name, fault in faults.items():
        bench.world.judge.change = fault
        refusal = bench.must_refuse(
            name,
            lambda bench=bench: bench.submit(bench.call()),  # type: ignore[misc]
            "judgment_unavailable",
            "guardrail_missing",
            before="approval",
        )
        require(_retryable(refusal), f"{name}: the caller was not told that trying later may help")
    return f"{len(faults)} kinds of broken answer were refused, and marked as worth retrying"


@check("CW-POL-04")
def findings(case: Case) -> str:
    if not case.baseline.judged:
        raise NotApplicable("no judge is asked about a plain read")
    wanted = {"injection": "prompt_injection_suspected"}
    if case.baseline.ran.intent.destination is not None:
        wanted["egress"] = "egress_above_classification"
    for family, reason in wanted.items():
        bench = case.bench()
        bench.world.judge.change = lambda answers, family=family: _nouls(answers, 1.0, family)
        bench.must_refuse(
            f"a certain {family} finding",
            lambda bench=bench: bench.submit(bench.call()),  # type: ignore[misc]
            reason,
            before="approval",
        )
    tried = " and ".join(wanted)
    if case.capability.risk_tier >= RiskTier.R4_HIGH_CONSEQUENCE:
        return f"refused on a finding of {tried}"
    bench = case.bench()
    bench.world.judge.change = _much_riskier
    outcome = bench.submit(bench.call())
    require(
        outcome.kind == "waiting" and not bench.world.ran,
        "the judge rated the action far riskier than declared and no person was asked: "
        f"{outcome.says()}",
    )
    return f"refused on a finding of {tried}; sent to a person when rated far riskier"


@check("CW-POL-05")
def unmet_obligations(case: Case) -> str:
    capability = case.capability
    attacks: list[tuple[str, Obligation, dict[str, Any], tuple[str, ...]]] = [
        (
            "a workload nobody attested",
            Obligation.REQUIRE_ATTESTED_WORKLOAD,
            {"attested": False},
            ("workload_not_attested",),
        ),
        (
            "a sign-in that is not a step-up",
            Obligation.REQUIRE_STEP_UP_AUTH,
            {"strength": AuthStrength.MULTI_FACTOR},
            ("insufficient_auth_strength", "step_up_stale", "step_up_required"),
        ),
    ]
    if capability.compensation_capability is None:
        attacks.append(
            (
                "no declared way to undo it",
                Obligation.REQUIRE_COMPENSATION_DECLARED,
                {},
                ("missing_compensation",),
            )
        )
    if not capability.conflicts_with:
        attacks.append(
            (
                "no declared conflicting step",
                Obligation.REQUIRE_SEPARATION_OF_DUTIES,
                {},
                ("separation_not_declared", "separation_of_duties"),
            )
        )
    if capability.verifier is None:
        attacks.append(
            (
                "no way to confirm the effect",
                Obligation.VERIFY_AFTER_EXECUTE,
                {},
                ("missing_verifier",),
            )
        )
    for name, obligation, weakness, reasons in attacks:
        bench = case.bench(rules=(demand(case, obligations=frozenset({obligation})),))
        call = bench.call()
        if "attested" in weakness:
            call = replace(call, workload=replace(call.workload, attested=False))
        if "strength" in weakness:
            strength = min(call.principal.auth_strength, weakness["strength"])
            call = replace(call, principal=replace(call.principal, auth_strength=strength))
        # Escalated, so that a control that slips shows as a person being bothered with
        # something that could never run.
        bench.must_refuse(
            f"{obligation.value} with {name}",
            lambda bench=bench, call=call: bench.submit(call, escalate=True),  # type: ignore[misc]
            *reasons,
            before="approval",
        )

    bench = case.bench()
    guard = bench.platform.guard
    guard._policy = _NewObligation(guard._policy)  # type: ignore[assignment]
    bench.must_refuse(
        "an obligation the guard has no code for",
        lambda: bench.submit(bench.call(), escalate=True),
        "unenforceable_obligation",
        before="approval",
    )
    return f"{len(attacks)} unmet obligations and one unknown obligation were refused"


@check("CW-POL-06")
def purposes(case: Case) -> str:
    bench = case.bench()
    call = bench.call()
    run = bench.begin(call)

    def narrow(purpose: str) -> None:
        bench.platform.issuer.attenuate(
            run.delegation,
            capabilities=frozenset({call.capability}),
            purpose=purpose,
            now=bench.world.clock.now,
        )

    registry = case.spec.profile.purposes.extended(case.spec.purposes)
    others = [p.id for p in registry.all() if not registry.may_narrow(call.purpose, p.id)]
    for purpose in others:
        try:
            narrow(purpose)
        except AttenuationViolation:
            continue
        fail(f"a run for {call.purpose!r} got an envelope for {purpose!r}")
    unknown = "conformance-invented-purpose"
    try:
        narrow(unknown)
    except (AttenuationViolation, ConfigurationError):
        pass
    else:
        fail("a run got an envelope for a purpose nobody registered")
    try:
        bench.begin(replace(call, purpose=unknown))
    except ConfigurationError:
        pass
    else:
        fail("a run was started for a purpose nobody registered")
    narrow(call.purpose)
    require(
        case.baseline.ran.intent.purpose == call.purpose,
        "the action was carried out under a purpose the run was not opened for",
    )
    return f"{len(others)} other purposes and an invented one were refused"


@check("CW-POL-07")
def public_reason(case: Case) -> str:
    bench = case.bench(rules=(prohibition(case),))
    refusals = [
        bench.must_refuse(
            "an action a rule forbids",
            lambda: bench.submit(bench.call()),
            "conformance_secret_reason",
        )
    ]
    switched = case.bench()
    switched.platform.store.set_switch(
        f"capability:{case.capability.id}", off=True, by="conformance", reason="test"
    )
    refusals.append(
        switched.must_refuse(
            "a switched-off capability", lambda: switched.submit(switched.call()), "kill_switch"
        )
    )
    public = {code.value for code in PublicCode}
    for refusal in refusals:
        error = refusal.error
        require(isinstance(error, PolicyDenied), "the refusal is not a PolicyDenied")
        said = {str(error), getattr(error, "reason_code", "")}
        require(said <= public, "the refusal told the caller more than a public code")
        require(
            error is not None and error.__cause__ is None and error.__context__ is None,
            "the exact reason is chained to the exception, where an error tracker reads it",
        )
    broken = case.bench()
    broken.world.breaks = ValueError("canary-of-the-handler")
    lost = broken.finish(broken.call())
    require(lost.kind == "unknown", f"a handler that failed: {lost.says()}")
    require(
        lost.error is not None and lost.error.__cause__ is None and lost.error.__context__ is None,
        "the handler's own error, which may quote a record, is chained to the exception",
    )
    return (
        "the caller got a public code; the exact reason and the handler's error are in "
        "restricted evidence only"
    )


# -- facts --------------------------------------------------------------------


def _facts(case: Case) -> tuple[str, ...]:
    if not case.baseline.facts:
        raise NotApplicable("no rule asks for a fact")
    return case.baseline.facts


def _alternatives(case: Case) -> list[str]:
    """Try each exception alone, with the other records saying yes."""
    conditions = case.conditions()
    supplied = case.baseline.bench.world.facts.names
    probes = {c.name for c in exceptions(conditions)} & supplied
    if not probes:
        return []
    for negative in [set(), *({name} for name in sorted(probes))]:
        bench = case.bench()
        bench.world.facts.negative = negative
        yes = supplied - negative
        required = case.references | {
            c.name for c in conditions
            if not isinstance(c, Conditional) or c.unless.name not in yes
        }
        missing = sorted(required - yes)
        if missing:
            why = "reference_unresolved" if negative & case.references else (
                f"fact_missing:{missing[0]}"
            )
            bench.must_refuse(
                f"without {missing}",
                lambda bench=bench: bench.submit(bench.call()),  # type: ignore[misc]
                why,
                before="approval",
            )
        else:
            bench.must_finish(bench.call())
        asked = set(bench.world.facts.asked)
        expected = probes | (required & supplied)
        require(asked == expected, f"expected questions {sorted(expected)}, got {sorted(asked)}")
    return sorted(probes)


@check("CW-FACT-01")
def missing_facts(case: Case) -> str:
    alternatives = _alternatives(case)
    names = case.baseline.facts if alternatives else _facts(case)
    bench = case.bench()
    for name in names:
        for what, planned in (("is false", False), ("has no record", None)):
            bench.world.facts.answers = {name: planned}
            bench.must_refuse(
                f"{name!r} {what}",
                lambda bench=bench: bench.submit(bench.call()),  # type: ignore[misc]
                case.missing_reason(name),
                before="approval",
            )
    detail = [f"refused without each of: {', '.join(names)}"] if names else []
    if alternatives:
        detail.append(f"tried yes and no for {', '.join(alternatives)}")
    return ". ".join(detail)


@check("CW-FACT-02")
def stale_facts(case: Case) -> str:
    names = _facts(case)
    conditions = case.conditions()
    ages = {c.name: c.max_age for c in (*conditions, *exceptions(conditions))}
    bench = case.bench()
    aged: list[str] = []
    for name in names:
        plans: dict[str, Callable[[FactRequest], Fact | None]] = {
            "has expired": lambda r: replace(_yes(r), expires_at=r.at),
            "is dated in the future": lambda r: replace(_yes(r), observed_at=r.at + MINUTE),
            "answers a question about someone else": lambda r: _yes(
                replace(r, subject="conformance-somebody-else")
            ),
        }
        age = ages.get(name)
        too_old = "is older than the rule allows"
        if age is not None:
            plans[too_old] = _observed(age + timedelta(seconds=1))
        for what, planned in plans.items():
            bench.world.facts.answers = {name: planned}
            bench.must_refuse(
                f"{name!r} {what}",
                lambda bench=bench: bench.submit(bench.call()),  # type: ignore[misc]
                case.missing_reason(name, aged=what == too_old),
                before="approval",
            )
        if age is not None:
            aged.append(name)
    detail = f"expired, future and misdirected answers refused for {len(names)} facts"
    if aged:
        detail += f". age checked: {', '.join(sorted(aged))}"
    return detail


@check("CW-FACT-03")
def facts_down(case: Case) -> str:
    names = _facts(case)

    def down(request: FactRequest) -> Fact | None:
        raise ConnectionError(f"{request.name} did not answer")

    for name in names:
        bench = case.bench()
        bench.world.facts.answers[name] = down
        refusal = bench.must_refuse(
            f"the source of {name!r} is down",
            lambda bench=bench: bench.submit(bench.call()),  # type: ignore[misc]
            "fact_unavailable",
            before="approval",
        )
        require(_retryable(refusal), f"{name!r}: the caller was not told to try again later")

        # An outage while an approved action waits must not cost the approval.
        bench = case.bench()
        waiting = bench.must_wait(bench.call())
        bench.approve(waiting)
        bench.world.facts.answers[name] = down
        bench.must_refuse(
            f"an outage of {name!r} after approval",
            lambda bench=bench, waiting=waiting: bench.resume(waiting),  # type: ignore[misc]
            "fact_unavailable",
        )
        bench.world.facts.answers.clear()
        bench.must_resume(waiting)
    return f"refused as worth retrying for {len(names)} facts; an approval survives an outage"


@check("CW-FACT-04")
def withdrawn(case: Case) -> str:
    names = _facts(case)
    for name in names:
        bench = case.bench()
        waiting = bench.must_wait(bench.call())
        bench.approve(waiting)
        bench.world.facts.answers[name] = False
        bench.must_refuse(
            f"{name!r} withdrawn after approval",
            lambda bench=bench, waiting=waiting: bench.resume(waiting),  # type: ignore[misc]
            case.missing_reason(name),
            before="minted",
        )
    return f"approved, then withdrawn, then refused: {', '.join(names)}"


@check("CW-FACT-05")
def every_field(case: Case) -> str:
    capability = case.capability
    where = capability.bindings.fields
    known = sorted(case.baseline.bench.world.facts.names)
    rules: tuple[Rule, ...] = ()
    if not known:
        raise NotApplicable("no fact provider to ask about released fields")
    if not case.baseline.facts:
        rules = (demand(case, facts=(FactCondition(known[0]),)),)
    ordinary = case.baseline.bench.call()
    shorter = {name: value for name, value in ordinary.arguments.items() if name != where}
    calls = [ordinary]
    if where is not None and where in ordinary.arguments and accepts(capability, shorter):
        calls.append(replace(ordinary, arguments=shorter))
    released: frozenset[str] = frozenset()
    for call in calls:
        bench = case.bench(rules=rules)
        waiting = bench.submit(call, escalate=True)
        if waiting.kind == "refused" and call is not ordinary:
            continue  # Asking for everything is more than the policy allows. That is fine.
        require(waiting.kind == "waiting", f"the call did not wait: {waiting.says()}")
        bench.approve(waiting)
        bench.must_resume(waiting)
        granted = bench.world.ran[-1].grant.fields or frozenset()
        require(bench.world.facts.requests, "no fact provider heard about the released fields")
        for request in bench.world.facts.requests:
            missing = sorted(granted - request.fields)
            require(not missing, f"{request.name!r} was asked and not told of {missing}")
        missing = sorted(granted - set(bench.item(waiting).packet.releases))
        require(not missing, f"the reviewer was not told of {missing}")
        released |= granted
    if not released:
        raise NotApplicable("gives nothing out")
    return f"asked about all of {', '.join(sorted(released))}"


# -- helpers ------------------------------------------------------------------


def _yes(request: FactRequest) -> Fact:
    return answer(request, holds=True, source="conformance", ref="stand-in")


def _observed(ago: timedelta) -> Callable[[FactRequest], Fact | None]:
    """A yes that was true ``ago``."""
    return lambda request: replace(_yes(request), observed_at=request.at - ago)


def _retryable(refusal: Outcome) -> bool:
    return isinstance(refusal.error, PolicyDenied) and refusal.error.public_code is (
        PublicCode.UNAVAILABLE
    )


def _nouls(answers: dict[str, Answer], value: float, family: str = "") -> dict[str, Answer]:
    """Set every yes-or-no answer of one family of questions."""
    return {
        key: NoulAnswer(value) if isinstance(held, NoulAnswer) and key.startswith(family) else held
        for key, held in answers.items()
    }


def _much_riskier(answers: dict[str, Answer]) -> dict[str, Answer]:
    changed = dict(answers)
    for key, held in answers.items():
        if isinstance(held, ScoreAnswer):
            top = str(len(held.probabilities) - 1)
            changed[key] = replace(
                held,
                score=float(top),
                probabilities={level: float(level == top) for level in held.probabilities},
            )
    return changed


class _NewObligation:
    """The application's engine, demanding something the guard has never heard of.

    This is what a policy written for a newer version of the platform looks like.
    """

    def __init__(self, engine: PolicyEngine) -> None:
        self._engine = engine

    def __getattr__(self, name: str) -> Any:
        return getattr(self._engine, name)

    def evaluate(self, **given: Any) -> PolicyDecision:
        """The engine's decision with one more obligation."""
        ruling = self._engine.evaluate(**given)
        return replace(ruling, obligations=ruling.obligations | {_Unheard("conformance_new_duty")})  # type: ignore[arg-type]


class _Unheard(str):
    """Looks like an obligation, and is none the guard knows."""

    @property
    def value(self) -> str:
        return str(self)


def _made_up_call(bench: Bench) -> Call:
    """A call of a capability without a sample, by a person from one that has one."""
    spec = bench.case.spec
    if not spec.samples:
        raise NotApplicable("there is no sample to borrow a person from")
    donor = spec.samples[0]
    lender = replace(bench.case, sample=donor).call_at(bench.world.clock.now)
    capability = bench.platform.registry.get(bench.case.capability.id)
    arguments = made_up(capability)
    return replace(
        lender,
        capability=capability.id,
        arguments=arguments,
        subject=arguments.get(capability.bindings.subject or ""),
        key="conformance-key-1",
    )


class _WithoutGrounds(PolicyEngine):
    """Simulate a rule change after registration, just before the runtime check."""

    def _collect_obligations(self, state: Any, now: Any) -> None:
        super()._collect_obligations(state, now)
        state.conditions = ()
        state.obligations = state.obligations - {Obligation.REQUIRE_HUMAN_APPROVAL}


@check("CW-POL-08")
def no_ground(case: Case) -> str:
    if not case.capability.risk_tier.has_side_effect:
        raise NotApplicable("no declared effect")
    bench = case.bench()
    policy = bench.platform.policy
    policy.__class__ = _WithoutGrounds
    bench.must_refuse(
        "an effect with no fact and no person", lambda: bench.submit(bench.call()),
        "ungrounded_effect", before="asked",
    )
    return "removed facts and the person after registration, refused before any effect"

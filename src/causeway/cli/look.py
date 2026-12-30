"""Commands that show what an app declares, and what policy would say about it."""

from __future__ import annotations

import argparse
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from typing import Any

from .. import strict
from ..adapters.tools import export_tools, plain
from ..conformance import assessment
from ..contracts.identity import AuthStrength, Principal, PrincipalKind
from ..contracts.policy import DecisionTier, Effect, Obligation, PolicyDecision
from ..errors import CausewayError, StoreUnavailable
from ..ids import new_run_id
from ..lint.declarations import closest
from ..policy.engine import SIGNAL_RANGES, Reason
from ..policy.people import built_in_reasons, rule_reasons
from ..registry.capability import Capability
from ..sdk.platform import Platform
from .loading import CannotRun, Outcome, cli_workload, load_app, table


def capabilities(args: argparse.Namespace) -> Outcome:
    """What the app can do, with what each thing touches and who has to agree."""
    spec = load_app(args.app).spec
    ordered = sorted(spec.capabilities, key=lambda c: (c.risk_tier, c.id))
    schemas = {tool.capability: tool for tool in export_tools(ordered)}
    rows = [("capability", "tier", "undo", "approved by", "labels", "summary")]
    data = []
    for item in ordered:
        labels = sorted(item.labels | {out.label for out in item.outputs if out.label})
        approvers = sorted(item.approval.authority) if item.approval else []
        rows.append(
            (
                item.id,
                item.risk_tier.label,
                _undo(item),
                ", ".join(approvers) or "-",
                ", ".join(labels) or "-",
                item.summary,
            )
        )
        tool = schemas.get(item.id)
        data.append(
            {
                "id": item.id,
                "version": item.version,
                "owner": item.owner,
                "domain": item.domain,
                "risk_tier": item.risk_tier.value,
                "undo": _undo(item),
                "approved_by": approvers,
                "labels": labels,
                "summary": item.summary,
                "tool": tool
                and {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": tool.schema,
                },
            }
        )
    return Outcome(assessment.PASSED, table(rows), {"app": spec.name, "capabilities": data})


def _undo(item: Capability) -> str:
    if not item.risk_tier.has_side_effect:
        return "-"
    return item.compensation_capability or "no"


def graph(args: argparse.Namespace) -> Outcome:
    """The app's workflows as Mermaid text."""
    spec = load_app(args.app).spec
    chosen = [w for w in spec.workflows if args.workflow in (None, w.id)]
    if not chosen:
        known = ", ".join(w.id for w in spec.workflows) or "none"
        raise CannotRun(f"no workflow to draw; {spec.name} declares: {known}")
    drawn = {f"{w.id}@{w.version}": w.as_mermaid() for w in chosen}
    text = "\n\n".join(f"%% {name}\n{lines}" for name, lines in drawn.items())
    return Outcome(assessment.PASSED, text, {"workflows": drawn})


def signal(name: str, value: object) -> float:
    low, high = SIGNAL_RANGES[name]
    return strict.finite(value, f"--signal {name}", low=low, high=high, open_low=False)


def simulate(args: argparse.Namespace) -> Outcome:
    """Ask the real decision path about one call, without making it.

    This tells an operator the exact reason, which the agent never learns.
    """
    target = load_app(args.app)
    platform = target.platform()
    if not platform.registry.has(args.capability):
        raise CannotRun(f"{args.capability} is not one of {sorted(platform.registry.ids())}")
    sample = next((s for s in target.spec.samples if s.capability == args.capability), None)
    purpose = sample.purpose if args.purpose is None and sample else args.purpose
    subject = sample.subject if args.subject is None and sample else args.subject
    if args.subject is not None:
        strict.text(args.subject, "--subject")
    if args.purpose is not None:
        strict.name(args.purpose, "--purpose")
    if (args.arguments is None and sample is None) or purpose is None:
        raise CannotRun("the app has no sample of this capability: give --arguments and --purpose")
    try:
        if args.arguments is None:
            assert sample is not None
            arguments = dict(sample.arguments)
        else:
            arguments = strict.parse_json(args.arguments, "--arguments")
        given_signals = _pairs(args.signal, "--signal")
        facts = {name: _yes(value) for name, value in _pairs(args.fact, "--fact").items()}
    except ValueError as exc:
        raise CannotRun(str(exc)) from exc
    if not isinstance(arguments, dict):
        raise CannotRun("--arguments must be a JSON object")
    known = {
        "fact": platform.facts.names() | platform.policy.pack.fact_names(),
        "signal": frozenset(SIGNAL_RANGES),
    }
    for kind, given in (("fact", facts), ("signal", given_signals)):
        for name in sorted(set(given) - known[kind]):
            # Assuming something about a name nobody reads would answer another question.
            raise CannotRun(
                f"no provider or rule knows a {kind} {name!r}{closest(name, known[kind])}"
            )
    try:
        signals = {name: signal(name, Decimal(value)) for name, value in given_signals.items()}
    except InvalidOperation as exc:
        raise CannotRun("--signal: invalid number: write NAME=NUMBER") from exc
    if args.all_facts:
        facts = dict.fromkeys(platform.facts.names(), True) | facts
    data: dict[str, Any] = {"capability": args.capability, "purpose": purpose}
    try:
        # Not ``platform.begin``: that records a run, and a question must leave no trace.
        delegation = platform.issuer.root(
            principal=_principal(args, sample.principal if sample else None),
            workload=cli_workload(attested=args.attested),
            run_id=new_run_id(),
            domain=target.spec.name,
            capabilities=frozenset({args.capability}),
            purpose=purpose,
            audience=platform.audience,
            policy_version=platform.policy.version,
            subject=subject,
            now=platform.clock(),
        )
    except CausewayError as exc:
        raise CannotRun(f"no run can start like this: {exc}") from exc

    def ask(scores: dict[str, float] | None) -> PolicyDecision:
        return platform.guard.simulate(
            capability_id=args.capability, arguments=arguments, delegation=delegation,
            signals=scores, facts=facts,
        )

    try:
        decision = ask(signals or None)
    except StoreUnavailable:
        raise
    except CausewayError as exc:
        data |= {"effect": "deny", "reason_code": exc.reason_code, "explanation": str(exc)}
        return Outcome.reviewed(
            assessment.review("policy", [str(exc)]),
            f"DENY {args.capability}\nreason: {exc.reason_code}: {exc}\npolicy: not asked", data
        )
    people = _why_a_person(platform, args.capability, decision)
    partial = not decision.complete and decision.effect is not Effect.DENY
    public_code = None if decision.effect is Effect.ALLOW else decision.public_code.value
    data |= {
        "effect": decision.effect.value,
        "permitted_fields": sorted(decision.permitted_fields),
        "public_code": public_code,
        "complete": decision.complete,
        "reason_code": decision.reason_code,
        "explanation": decision.explanation,
        "obligations": sorted(o.value for o in decision.obligations),
        "matched_rules": list(decision.matched_rules),
        "person_asked_because": people,
        "facts_assumed": facts,
        "signals": plain(decision.signals),
        "policy_version": decision.policy_version,
    }
    missing_signals = (
        decision.reason_code == Reason.GUARDRAIL_MISSING
        and decision.tier_reached is DecisionTier.L2_TRANSACTIONAL_RISK
    )
    if partial or missing_signals:
        # Only the engine knows which signals this request still needs.
        missing = ask({}).explanation if partial else decision.explanation
        hint = f"{missing}: give --signal NAME=NUMBER for each missing signal"
        review = assessment.review("policy", missing=[hint])
    else:
        hint = str(data["signals"] or "not asked")
        review = assessment.operation("policy", decision.effect is not Effect.DENY,
                                      decision.explanation)
    lines = [
        f"{decision.effect.value.upper()} {args.capability}",
        *(["partial decision, more checks are required"] if partial else []),
        *([f"public code: {public_code}"] if public_code else []),
        f"reason: {decision.reason_code}: {decision.explanation}",
        f"rules: {', '.join(decision.matched_rules) or 'none matched'}",
        f"obligations: {', '.join(data['obligations']) or 'none'}",
        *(f"a person is asked because {reason}" for reason in people),
        f"facts assumed: {', '.join(f'{k}={v}' for k, v in sorted(facts.items())) or 'none'}",
        f"guardrail judge: {hint}",
        f"policy: {decision.policy_version}",
        f"permitted fields: {sorted(decision.permitted_fields)}",
    ]
    return Outcome.reviewed(review, "\n".join(lines), data)


def _why_a_person(platform: Platform, name: str, decision: PolicyDecision) -> list[str]:
    if Obligation.REQUIRE_HUMAN_APPROVAL not in decision.obligations:
        return []
    spec, capability = platform.spec, platform.registry.get(name)
    packs = (spec.profile.guardrails, *spec.domain_packs)
    matched = [r for r in platform.policy.pack.rules if r.id in decision.matched_rules]
    found = built_in_reasons(capability, spec.profile.labels, packs) + rule_reasons(matched)
    return found or ["a label of the data or a guardrail signal asks for it"]


def _principal(args: argparse.Namespace, known: Principal | None) -> Principal:
    person = known or Principal(id="cli-user", kind=PrincipalKind.HUMAN, tenant="cli-tenant")
    if args.role:
        strict.members(args.role, "--role", strict.name, kind=list, empty=False)
        person = replace(person, roles=frozenset(args.role))
    if args.auth:
        person = replace(person, auth_strength=AuthStrength[args.auth.upper()])
    return person


def _pairs(values: list[str], option: str) -> dict[str, str]:
    pairs = {}
    for name, value in map(_pair, values):
        if name in pairs:
            raise CannotRun(f"{option}: repeated {name!r}: give each name once")
        pairs[name] = value
    return pairs


def _pair(text: str) -> tuple[str, str]:
    name, equals, value = text.partition("=")
    if not (name and equals and value):
        raise ValueError(f"write name=value, not {text!r}")
    return name, value


def _yes(value: str) -> bool:
    if value.lower() not in ("true", "false"):
        raise ValueError(f"a fact holds or does not: write true or false, not {value!r}")
    return value.lower() == "true"

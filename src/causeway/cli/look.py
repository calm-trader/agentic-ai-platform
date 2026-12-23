"""Commands that show what an app declares, and what policy would say about it."""

from __future__ import annotations

import argparse
import json
from dataclasses import replace
from typing import Any

from ..adapters.tools import export_tools, plain
from ..contracts.identity import AuthStrength, Principal, PrincipalKind
from ..contracts.policy import Effect, Obligation, PolicyDecision
from ..errors import CausewayError
from ..ids import new_run_id
from ..lint.declarations import closest
from ..policy.engine import SIGNAL_RANGES
from ..policy.people import built_in_reasons, rule_reasons
from ..registry.capability import Capability
from ..sdk.platform import AUDIENCE, Platform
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
    return Outcome(0, table(rows), {"app": spec.name, "capabilities": data})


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
    return Outcome(0, text, {"workflows": drawn})


def simulate(args: argparse.Namespace) -> Outcome:
    """Ask the real decision path about one call, without making it.

    This tells an operator the exact reason, which the agent never learns.
    """
    target = load_app(args.app)
    platform = target.platform()
    if not platform.registry.has(args.capability):
        raise CannotRun(f"{args.capability} is not one of {sorted(platform.registry.ids())}")
    sample = next((s for s in target.spec.samples if s.capability == args.capability), None)
    purpose = args.purpose or (sample.purpose if sample else None)
    if (args.arguments is None and sample is None) or purpose is None:
        raise CannotRun("the app has no sample of this capability: give --arguments and --purpose")
    try:
        arguments = json.loads(args.arguments) if args.arguments else {}
        if sample is not None and args.arguments is None:
            arguments = dict(sample.arguments)
        signals = {name: float(value) for name, value in map(_pair, args.signal)}
        facts = {name: _yes(value) for name, value in map(_pair, args.fact)}
    except ValueError as exc:
        raise CannotRun(str(exc)) from exc
    if not isinstance(arguments, dict):
        raise CannotRun("--arguments must be a JSON object")
    known = {
        "fact": platform.facts.names() | platform.policy.pack.fact_names(),
        "signal": frozenset(SIGNAL_RANGES),
    }
    for kind, given in (("fact", facts), ("signal", signals)):
        for name in sorted(set(given) - known[kind]):
            # Assuming something about a name nobody reads would answer another question.
            raise CannotRun(
                f"no provider or rule knows a {kind} {name!r}{closest(name, known[kind])}"
            )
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
            audience=AUDIENCE,
            policy_version=platform.policy.version,
            subject=args.subject or (sample.subject if sample else None),
            now=platform.clock(),
        )
    except CausewayError as exc:
        raise CannotRun(f"no run can start like this: {exc}") from exc
    try:
        decision = platform.guard.simulate(
            capability_id=args.capability,
            arguments=arguments,
            delegation=delegation,
            signals=signals or None,
            facts=facts,
        )
    except CausewayError as exc:
        data |= {"effect": "deny", "reason_code": exc.reason_code, "explanation": str(exc)}
        return Outcome(
            1, f"DENY {args.capability}\nreason: {exc.reason_code}: {exc}\npolicy: not asked", data
        )
    people = _why_a_person(platform, args.capability, decision)
    data |= {
        "effect": decision.effect.value,
        "reason_code": decision.reason_code,
        "explanation": decision.explanation,
        "obligations": sorted(o.value for o in decision.obligations),
        "matched_rules": list(decision.matched_rules),
        "person_asked_because": people,
        "facts_assumed": facts,
        "signals": plain(decision.signals),
        "policy_version": decision.policy_version,
    }
    judged = "not asked; add --signal injection_probability=0.1 to include one"
    lines = [
        f"{decision.effect.value.upper()} {args.capability}",
        f"reason: {decision.reason_code}: {decision.explanation}",
        f"rules: {', '.join(decision.matched_rules) or 'none matched'}",
        f"obligations: {', '.join(data['obligations']) or 'none'}",
        *(f"a person is asked because {reason}" for reason in people),
        f"facts assumed: {', '.join(f'{k}={v}' for k, v in sorted(facts.items())) or 'none'}",
        f"guardrail judge: {data['signals'] or judged}",
        f"policy: {decision.policy_version}",
    ]
    return Outcome(1 if decision.effect is Effect.DENY else 0, "\n".join(lines), data)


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
        person = replace(person, roles=frozenset(args.role))
    if args.auth:
        person = replace(person, auth_strength=AuthStrength[args.auth.upper()])
    return person


def _pair(text: str) -> tuple[str, str]:
    name, equals, value = text.partition("=")
    if not (name and equals and value):
        raise ValueError(f"write name=value, not {text!r}")
    return name, value


def _yes(value: str) -> bool:
    if value.lower() not in ("true", "false"):
        raise ValueError(f"a fact holds or does not: write true or false, not {value!r}")
    return value.lower() == "true"

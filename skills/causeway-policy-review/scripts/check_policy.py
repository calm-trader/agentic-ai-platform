"""Check a policy pack: what a change widens, what never matches, and a table of cases.

    python check_policy.py --app my_team.app:build --cases policy_cases.json
    python check_policy.py --app my_team.app:build --cases policy_cases.json \\
        --old previous.json --accepted accepted_widenings.json

``--old`` is the pack that is live now. ``git show main:path/policy.json > previous.json``
gets it. The new pack is the one the app loads.

Exit codes: 0 passed, 1 blocked, 2 not checked.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from _support import (
    CannotCheck,
    Finding,
    finish,
    load_app,
    parser,
    possible_labels,
    reaches,
    release_id,
    review_capabilities,
    run,
)

from causeway.contracts.delegation import Constraints
from causeway.contracts.identity import (
    AuthStrength,
    Principal,
    PrincipalKind,
    WorkloadIdentity,
)
from causeway.contracts.risk import RiskTier
from causeway.errors import CausewayError
from causeway.gateway.facts import FactDirectory
from causeway.policy import ChangeKind, PolicyChange, PolicyPack, RuleEffect, diff, load_pack
from causeway.policy.engine import SIGNAL_RANGES
from causeway.policy.grounds import reachable_facts, ungrounded
from causeway.registry.capability import CapabilityRegistry
from causeway.sdk.app import MANY, NOBODY, AppSpec
from causeway.sdk.platform import Platform

CLEAR = {"injection_probability": 0.0, "egress_probability": 0.0}
"""What a judge says about harmless text. A case may state worse."""

CASE_FIELDS = {
    "name",
    "capability",
    "arguments",
    "purpose",
    "subject",
    "resources",
    "tenant",
    "roles",
    "auth",
    "attested",
    "facts",
    "signals",
    "fields",
    "expect",
    "reason",
}


def main() -> int:
    """Read the rules, the change and the cases."""
    options = parser("Check a policy pack.")
    options.add_argument("--app", required=True, help="module:function returning the AppSpec")
    options.add_argument("--old", type=Path, help="the pack that is live now")
    options.add_argument("--accepted", type=Path, help="widenings a named person accepted")
    options.add_argument("--cases", type=Path, help="the table of cases")
    args = options.parse_args()

    spec = load_app(args.app)
    grounds = list(bare_rules(spec))
    findings = grounds.copy()
    platform = None
    try:
        platform = Platform.build(spec)
    except CausewayError as exc:
        if not grounds:
            findings.append(Finding("REGISTRATION", spec.name, str(exc), "Fix the app first."))
    registry = platform.registry if platform else CapabilityRegistry(spec.capabilities)
    findings.extend(facts(spec, registry))
    if platform:
        findings.extend(unreachable(spec, registry))
    findings.extend(breadth(spec, registry))
    notes = ["packs: " + ", ".join(pack.label for pack in spec.domain_packs)]
    changes: tuple[PolicyChange, ...] = ()
    before = None
    if args.old:
        before, changes = compared(spec, load(args.old))
        findings += widenings(changes, before, accepted(args.accepted, spec, args.old))
        notes.append(f"changes since {args.old}: {len(changes)}")
    else:
        notes.append("compared with the live pack: no. Give --old to see what a change widens.")
    for statement in spec.statements:
        if statement.about:
            notes.append(
                f"say.{statement.id} needs a recorded {statement.about} action. "
                "Test delivery in a real run. Simulation checks the missing action only."
            )
    for pack in spec.domain_packs:
        for waiver in pack.no_person:
            notes.append(
                f"no_person {waiver.id} for {waiver.capability} until {waiver.until}, "
                f"{waiver.owner}: {waiver.reason}"
            )
            if datetime.now(UTC) >= waiver.ends_at:
                findings.append(Finding(
                    "ENDED", waiver.capability, f"{waiver.id} ended on {waiver.until}",
                    "Remove the waiver and have a person decide.",
                ))
    if platform is None:
        notes.append("Cases could not run because the app cannot start.")
    elif args.cases:
        findings += cases(platform, before, read_json(args.cases))
    else:
        findings.append(
            Finding("NO-CASES", "cases", "there is no table of cases", "Write policy_cases.json.")
        )
    data = {
        "changes": [
            {
                "kind": c.kind.value,
                "path": c.path,
                "before": show(c.before),
                "after": show(c.after),
                "why": c.why,
            }
            for c in changes
        ]
    }
    return finish(
        "Policy review",
        findings,
        as_json=args.json,
        notes=notes,
        data=data,
        release=release_id(spec),
    )


def show(value: Any) -> Any:
    """A rule value as something a person can read."""
    if isinstance(value, (frozenset, set, tuple)):
        return sorted(map(str, value))
    return value if value is None or isinstance(value, (dict, bool, int, float)) else str(value)


def load(path: Path) -> PolicyPack:
    """One pack from a file."""
    try:
        return load_pack(path)
    except CausewayError as exc:
        raise CannotCheck(f"{path} is not a valid pack: {exc}") from exc


def read_json(path: Path) -> Any:
    """One JSON file."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CannotCheck(f"{path} cannot be read: {exc}") from exc


# -- the change ---------------------------------------------------------------


def current(spec: AppSpec, old: PolicyPack) -> PolicyPack:
    """The app's own version of ``old``, which may be the profile's guardrail pack."""
    for pack in (spec.profile.guardrails, *spec.domain_packs):
        if pack.name == old.name:
            return pack
    raise CannotCheck(f"the app loads no pack called {old.name!r} to compare with")


def compared(spec: AppSpec, old: PolicyPack) -> tuple[AppSpec, tuple[PolicyChange, ...]]:
    """The app as it was, and what changed since."""
    new = current(spec, old)
    if new is spec.profile.guardrails:
        before = replace(spec, profile=replace(spec.profile, guardrails=old))
    else:
        packs = tuple(old if pack is new else pack for pack in spec.domain_packs)
        before = replace(spec, domain_packs=packs)
    return before, diff(old, new)


def written(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def accepted(path: Path | None, spec: AppSpec, old: Path) -> dict[str, str]:
    """Widenings a person accepted, by path. They count for these two packs only."""
    if path is None:
        return {}
    record = read_json(path)
    before = load(old)
    after = current(spec, before)
    if (record.get("from"), record.get("to")) != (before.artifact_digest, after.artifact_digest):
        raise CannotCheck(
            f"{path} is about other packs. For these, write from={before.artifact_digest} "
            f"and to={after.artifact_digest}, after a person has looked"
        )
    if not written(record.get("accepted_by")):
        raise CannotCheck(f"{path} does not say who accepted it: write a name in accepted_by")
    return {
        item["path"]: item["reason"].strip() for item in record["widenings"]
        if written(item.get("path")) and written(item.get("reason"))
    }


def widenings(
    changes: tuple[PolicyChange, ...], before: AppSpec, taken: Mapping[str, str]
) -> Iterator[Finding]:
    """Every change that could let more through needs a person who said yes."""
    for change in changes:
        if change.kind is not ChangeKind.WIDENING:
            continue
        reason = taken.get(change.path)
        yield Finding(
            "ACCEPTED-WIDENING" if reason else "WIDENING",
            change.path,
            f"{change.why}: {show(change.before)} -> {show(change.after)}"
            + (f" (accepted: {reason})" if reason else ""),
            "The policy owner accepts it in writing, or it goes back.",
            blocks=not reason,
        )


# -- rules that do nothing, or too much ----------------------------------------


def unreachable(spec: AppSpec, registry: CapabilityRegistry) -> Iterator[Finding]:
    """Rules no registered capability can ever trigger. A misfiring deny protects nobody."""
    guardrails = spec.profile.guardrails
    for cap in registry.all():
        if cap.compiled and not any(
            rule.effect is RuleEffect.ALLOW and reaches(rule, cap)
            for pack in spec.domain_packs for rule in pack.rules
        ):
            yield Finding(
                "NO-ALLOW", cap.id, "no domain rule permits this statement",
                f"Allow {cap.id} for the intended role and purpose, or remove the statement.",
            )
    prohibited = set(guardrails.hard_deny_capabilities) | {
        c.id for c in registry.all() if c.risk_tier is RiskTier.R5_PROHIBITED
    }
    for pack in spec.domain_packs:
        prohibited |= pack.hard_deny_capabilities
    for pack in spec.domain_packs:
        for name in pack.unresolved(registry):
            yield Finding("UNKNOWN-NAME", name, "it is not registered", "Correct the name.")
        for rule in pack.rules:
            where = f"rules[{rule.id}]"
            met = [c for c in registry.all() if reaches(rule, c)]
            if not met:
                yield Finding(
                    "NEVER-MATCHES",
                    where,
                    "no action of any registered capability can meet its conditions",
                    "Compare its amount, labels and tier with what the capabilities declare.",
                )
            elif rule.effect is RuleEffect.ALLOW and {c.id for c in met} <= prohibited:
                yield Finding(
                    "NEVER-MATCHES", where, "it allows only what is prohibited", "Remove the rule."
                )
            shown = {output.name for c in met for output in c.outputs}
            for name in sorted((rule.permitted_fields or frozenset()) - shown):
                yield Finding(
                    "UNKNOWN-NAME", where, f"no output is called {name!r}", "Correct the field."
                )


def facts(spec: AppSpec, registry: CapabilityRegistry) -> Iterator[Finding]:
    """Facts a rule needs and nobody supplies, and the other way round."""
    supplied = {name for provider in spec.fact_providers for name in provider.names}
    packs = (spec.profile.guardrails, *spec.domain_packs)
    wanted, missing = reachable_facts(
        registry.all(), packs, spec.profile.labels, spec.profile.purposes.extended(spec.purposes),
        frozenset(supplied),
    )
    for rule, problem in missing.items():
        yield Finding("NO-SUPPLIER", f"rules[{rule}]", problem, "Connect the named records.")
    references = {a.resolves for cap in registry.all() for a in cap.arguments if a.resolves}
    for name in sorted(references - supplied):
        yield Finding(
            "NO-SUPPLIER",
            name,
            "an argument needs this fact and no provider answers it",
            "Connect the system that knows, or the platform will not start.",
        )
    for name in sorted(supplied - wanted - references):
        yield Finding(
            "UNUSED-FACT",
            name,
            "a provider answers it and no reachable rule or argument asks",
            "If something depends on it, the check is missing. Else remove it.",
            blocks=False,
        )


def bare_rules(spec: AppSpec) -> Iterator[Finding]:
    """Ask the platform's own test about the combined rules, including general facts."""
    directory = FactDirectory(spec.fact_providers)
    for problem in ungrounded(
        spec.capabilities, (spec.profile.guardrails, *spec.domain_packs), spec.profile.labels,
        general=directory.general_facts(spec.profile.general_facts),
        covers_amount=directory.covers_amount(),
        purposes=spec.profile.purposes.extended(spec.purposes),
    ):
        yield Finding("UNGROUNDED", spec.name, problem, "Add the named fact or ask a person.")


def breadth(spec: AppSpec, registry: CapabilityRegistry) -> Iterator[Finding]:
    """Permissions without a purpose or without a role."""
    by_id = {capability.id: capability for capability in registry.all()}
    for pack in spec.domain_packs:
        for rule in pack.rules:
            if rule.effect is not RuleEffect.ALLOW:
                continue
            touched = [by_id[name] for name in rule.capabilities if name in by_id]
            serious = any(possible_labels(c) or c.risk_tier.has_side_effect for c in touched)
            for name in ("purposes", "principal_roles"):
                if not getattr(rule, name):
                    yield Finding(
                        "TOO-BROAD",
                        f"rules[{rule.id}].{name}",
                        "left out, so it means any",
                        f"Name the {name.replace('_', ' ')} that need this.",
                        blocks=serious,
                    )


# -- the table of cases --------------------------------------------------------


def cases(platform: Platform, before: AppSpec | None, table: Any) -> Iterator[Finding]:
    """Ask the real engine about every case, under the new pack and the old one."""
    if not isinstance(table, list) or not table:
        raise CannotCheck("the table of cases is empty")
    spec = platform.spec
    # The cases are independent simulations by the same invented person.
    def room(app: AppSpec) -> Platform:
        daily = replace(app.daily, runs=max(app.daily.runs, len(table)))
        return Platform.build(replace(app, daily=daily))

    if spec.daily.runs < len(table):
        platform = room(spec)
    earlier = room(before) if before else None
    outcomes: dict[str, set[str]] = {}
    missing_action: set[str] = set()
    known_facts = platform.facts.names() | platform.policy.pack.fact_names()
    if earlier is not None:
        known_facts |= earlier.facts.names() | earlier.policy.pack.fact_names()
    for index, case in enumerate(table):
        unknown = set(case) - CASE_FIELDS
        where = f"case {case.get('name', index)!r}"
        if unknown or case.get("expect") not in ("allow", "review", "deny"):
            raise CannotCheck(f"{where}: unknown fields {sorted(unknown)} or no valid expect")
        if case["expect"] == "deny" and "reason" not in case:
            raise CannotCheck(f"{where}: no reason: write the exact reason for the refusal")
        for field in ("name", "reason", "tenant", "auth", "purpose", "capability"):
            if field in case and not written(case[field]):
                raise CannotCheck(f"{where}: invalid {field}: write non-empty text")
        roles = case.get("roles", [])
        if not isinstance(roles, list) or not all(map(written, roles)):
            raise CannotCheck(f"{where}: invalid roles: write a list of role names")
        assumed = set(case.get("facts", {})) - known_facts
        assumed |= set(case.get("signals", {})) - set(SIGNAL_RANGES)
        if assumed:
            raise CannotCheck(f"{where}: no provider or rule knows {sorted(assumed)}")
        effect, reason, shown = ask(platform, case)
        outcomes.setdefault(case["capability"], set()).add(effect)
        if reason == "no_such_action":
            missing_action.add(case["capability"])
        if effect != case["expect"]:
            yield Finding(
                "CASE-FAILED",
                where,
                f"expected {case['expect']}, got {effect} ({reason})",
                "Decide which is right: the rule or the expectation. Never edit both at once.",
            )
        elif "reason" in case and case["reason"] != reason:
            yield Finding(
                "CASE-FAILED",
                where,
                f"refused for {reason}, not for {case['reason']}",
                "The case passes for another reason, so it does not test what it says.",
            )
        elif "fields" in case and shown != set(case["fields"]):
            yield Finding(
                "CASE-FAILED",
                where,
                f"it returns {sorted(shown)}, not {sorted(case['fields'])}",
                "Policy trims an answer without refusing it. Decide what this person needs.",
            )
        if earlier is not None:
            was, _, before_shown = ask(earlier, case)
            if was == effect and before_shown != shown:
                yield Finding(
                    "CASE-MOVED",
                    where,
                    f"it returned {sorted(before_shown)} under the live pack, now {sorted(shown)}",
                    "Say this change out loud to the policy owner.",
                    blocks=False,
                )
            if was != effect:
                yield Finding(
                    "CASE-MOVED",
                    where,
                    f"it was {was} under the live pack and is {effect} now",
                    "Say this change out loud to the policy owner.",
                    blocks=False,
                )
    recorded = {f"say.{s.id}" for s in spec.statements if s.about}
    for capability in review_capabilities(spec, platform.registry):
        seen = outcomes.get(capability.id, set())
        prohibited = capability.risk_tier is RiskTier.R5_PROHIBITED
        # Simulation has no receipts. Only an app test can show a verified confirmation.
        if capability.id in recorded:
            if capability.id not in missing_action:
                yield Finding(
                    "CASE-MISSING", capability.id, "no case reaches no_such_action",
                    "Cite a well-formed action id that is absent from the record.",
                )
            continue
        if "deny" not in seen or not (prohibited or seen & {"allow", "review"}):
            missing = "a refusal" if "deny" not in seen else "a permitted use"
            yield Finding(
                "CASE-MISSING",
                capability.id,
                f"the table has no case that ends in {missing}",
                "Each capability needs one case on each side of the line.",
            )


def ask(platform: Platform, case: Mapping[str, Any]) -> tuple[str, str, set[str]]:
    """One case: the effect, the exact reason, and the fields that would come back."""
    now = datetime.now(UTC)
    tenant = case.get("tenant")
    if tenant is None:
        tenants = platform.spec.tenants
        if tenants is MANY or len(tenants) != 1:
            raise CannotCheck("this app serves several tenants: give the case a tenant")
        (tenant,) = tenants
    person = Principal(
        id="case.person",
        kind=PrincipalKind.HUMAN,
        tenant=tenant,
        roles=frozenset(case.get("roles", ())),
        auth_strength=AuthStrength[case.get("auth", "multi_factor").upper()],
        authenticated_at=now,
    )
    workload = WorkloadIdentity("policy-cases", "1", "review", attested=case.get("attested", True))
    resources = case.get("resources")
    if resources is not None and (
        not isinstance(resources, list) or not all(map(written, resources))
    ):
        raise CannotCheck("case resources: invalid ids: give a list of resource names")
    bounds = Constraints(resources=frozenset(resources)) if resources is not None else None
    try:
        run_ = platform.begin(
            principal=person,
            workload=workload,
            purpose=case["purpose"],
            capabilities=frozenset({case["capability"]}),
            subject=NOBODY if case.get("subject") is None else case["subject"],
            constraints=bounds,
        )
        decision = platform.guard.simulate(
            capability_id=case["capability"],
            arguments=numbers(case.get("arguments", {})),
            delegation=run_.delegation,
            facts=case.get("facts", {}),
            signals=CLEAR | case.get("signals", {}),
        )
    except CausewayError as exc:
        return "deny", exc.reason_code, set()
    if decision.effect.value == "deny":
        return "deny", decision.reason_code, set()
    capability = platform.registry.get(case["capability"])
    shown = {output.name for output in capability.outputs}
    asked = case.get("arguments", {}).get(capability.bindings.fields or "")
    for limit in (asked, decision.permitted_fields):
        shown &= shown if limit is None else set(limit)
    return decision.effect.value, decision.reason_code, shown


def numbers(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """JSON has no decimals, so a float becomes the number a person typed."""
    return {k: Decimal(str(v)) if isinstance(v, float) else v for k, v in arguments.items()}


if __name__ == "__main__":
    run(main)

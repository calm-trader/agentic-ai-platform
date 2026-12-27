"""Two promises checked against thousands of generated packs and requests.

1. Composition only tightens. What any guardrail pack refuses, the composed pack
   refuses, and what any guardrail pack demands, it demands.
2. For a policy that can start, ``diff`` can be trusted when it reports no widening.

Seeds are fixed, so a failure repeats. Each test also counts how often the
interesting case came up, because a property that is never exercised proves nothing.
"""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Iterable
from dataclasses import fields, replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from causeway.contracts.facts import FactCondition
from causeway.contracts.identity import AuthStrength
from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.policy import Effect, Obligation, PolicyDecision
from causeway.contracts.risk import RiskTier, Touches
from causeway.policy.diff import ChangeKind, diff, widens
from causeway.policy.grounds import ungrounded
from causeway.policy.pack import PolicyPack, Rule, RuleEffect, Thresholds, TierPosture
from causeway.registry.capability import ArgumentBindings, ArgumentSpec, ArgumentType
from policy_kit import (
    CLEAN,
    LABELS,
    NOW,
    PURPOSES,
    RECORD,
    Case,
    allow,
    capability,
    domain,
    engine,
    guardrail,
)

CAPABILITIES = ("act", "send")
ROLES = ("nurse", "clerk")
LINES = {"care": {"care"}, "care_followup": {"care", "care_followup"}, "billing": {"billing"}}
LABEL_IDS = ("contact", "health", "notes")
FACTS = ("consent", "on_ward")
FIELDS = ("a", "b", "c")
AGES = (None, timedelta(minutes=1), timedelta(hours=1))
DUTIES = tuple(
    duty
    for duty in Obligation
    # These two need something else in the capability or the rule; see the engine tests.
    if duty not in (Obligation.REQUIRE_SEPARATION_OF_DUTIES, Obligation.RETAIN_AS_RECORD)
)
RANK = {Effect.DENY: 0, Effect.REVIEW: 1, Effect.ALLOW: 2}
MONEY = {
    "touches": Touches.MONEY, "reconciler": lambda *_: None,
    "limits": (Limit(LimitScope.SUBJECT, timedelta(days=365), max_amount=Decimal(2000)),),
    "arguments": (
        ArgumentSpec("amount", ArgumentType.DECIMAL, "How much"),
        ArgumentSpec("subject", ArgumentType.STRING, "Patient", pattern="pt-[0-9]+"),
    ),
    "bindings": ArgumentBindings(amount="amount", fixed_currency="USD", subject="subject"),
}


def can_start(case: Case, *packs: PolicyPack) -> bool:
    """Only compare permissions when the older policy passes ungrounded for this capability."""
    return not ungrounded(
        [case.capability], packs, LABELS, general=frozenset(), purposes=PURPOSES
    )


def some(rng: random.Random, items: Iterable[Any], chance: float) -> frozenset[Any]:
    """Nothing, or a non-empty random subset."""
    pool = sorted(items)
    if rng.random() > chance:
        return frozenset()
    return frozenset(rng.sample(pool, rng.randint(1, len(pool))))


def random_rule(rng: random.Random, rule_id: str, effect: RuleEffect) -> Rule:
    """A valid rule of ``effect``."""
    values: dict[str, Any] = {
        "id": rule_id,
        "effect": effect,
        "capabilities": some(rng, CAPABILITIES, 0.3),
        "principal_roles": some(rng, ROLES, 0.3),
        "purposes": some(rng, LINES, 0.3),
        "domains": some(rng, ("clinic",), 0.2),
        "labels": some(rng, LABEL_IDS, 0.3),
    }
    if effect is RuleEffect.ALLOW:
        values["capabilities"] = values["capabilities"] or frozenset(CAPABILITIES)
    elif rng.random() < 0.3:
        values["amount_over"] = Decimal(rng.choice((10, 100)))
    if effect is not RuleEffect.ALLOW and rng.random() < 0.3:
        values["risk_tier_at_least"] = RiskTier(rng.randint(1, 4))
    if effect is not RuleEffect.DENY:
        names = sorted(some(rng, FACTS, 0.3))
        values["facts"] = tuple(FactCondition(name, rng.choice(AGES)) for name in names)
        values["waivable_facts"] = some(rng, names, 0.4) if names else frozenset()
        values["obligations"] = some(rng, DUTIES, 0.3) if rng.random() < 0.5 else frozenset()
        if rng.random() < 0.2:
            values["min_auth_strength"] = AuthStrength(rng.randint(1, 3))
        if rng.random() < 0.2:
            values["permitted_fields"] = some(rng, FIELDS, 0.9)
        if effect is RuleEffect.REQUIRE and not values["facts"]:
            values["obligations"] = values["obligations"] or frozenset({rng.choice(DUTIES)})
    return Rule(**values)


def random_thresholds(rng: random.Random) -> Thresholds:
    values = {
        item.name: rng.choice((0.2, 0.5, 0.8))
        for item in fields(Thresholds)
        if item.name != "step_up_max_age_seconds"
    }
    return Thresholds(**values, step_up_max_age_seconds=rng.choice((30, 300)))


def random_guardrail(rng: random.Random, name: str) -> PolicyPack:
    rules = []
    for index in range(rng.randint(0, 3)):
        effect = RuleEffect.DENY if rng.random() < 0.3 else RuleEffect.REQUIRE
        rules.append(random_rule(rng, f"{name}-{index}", effect))
    tiers = {
        RiskTier(tier): TierPosture(
            obligations=some(rng, DUTIES[:6], 0.3),
            min_auth_strength=AuthStrength(rng.randint(1, 2)),
            requires_attested_workload=rng.random() < 0.1,
        )
        for tier in rng.sample(range(5), rng.randint(0, 2))
    }
    return guardrail(
        *rules,
        name=name,
        tier_posture=tiers,
        thresholds=random_thresholds(rng) if rng.random() < 0.5 else None,
        hard_deny_capabilities=some(rng, CAPABILITIES, 0.08),
    )


def random_domain(rng: random.Random) -> PolicyPack:
    rules = [random_rule(rng, "clinic-allow", RuleEffect.ALLOW)]
    for index in range(rng.randint(0, 3)):
        effect = rng.choice(tuple(RuleEffect))
        if effect is RuleEffect.DENY and rng.random() < 0.6:
            effect = RuleEffect.ALLOW
        rules.append(random_rule(rng, f"clinic-{index}", effect))
    return domain(*rules, hard_deny_capabilities=some(rng, CAPABILITIES, 0.05))


def random_case(rng: random.Random) -> tuple[Case, tuple[Any, ...]]:
    """A request and the facts on file. Leans towards requests that can succeed."""
    capability_id = rng.choice(CAPABILITIES)
    pays = rng.random() < 0.5
    tier = RiskTier(rng.randint(0, 4))
    irreversible = rng.random() < 0.2 and tier >= RiskTier.R3_CUSTOMER_IMPACT
    pays = pays and tier >= RiskTier.R3_CUSTOMER_IMPACT
    built = capability(
        tier,
        id=capability_id,
        irreversible=irreversible,
        **(MONEY if pays else {}),
    )
    intent: dict[str, Any] = {"labels": some(rng, LABEL_IDS, 0.5), "subject": "pt-1"}
    if pays:
        intent |= {"amount": Decimal(rng.choice((5, 10, 50, 500))), "currency": "USD"}
    signals = {**CLEAN}
    for name in ("injection_probability", "board_concern", "groundedness", "anomaly"):
        if rng.random() < 0.15:
            signals[name] = rng.choice((0.1, 0.3, 0.6, 0.9))
    if "board_concern" in signals:
        signals["board_confidence"] = rng.choice((0.3, 0.9))
    case = Case(
        capability=built,
        roles=some(rng, ROLES, 0.9),
        auth=AuthStrength(rng.choice((1, 2, 2, 3, 3, 3))),
        authenticated_at=NOW - timedelta(seconds=rng.choice((0, 0, 60, 600))),
        attested=rng.random() < 0.9,
        purpose=rng.choice(tuple(LINES)),
        emergency=rng.random() < 0.2,
        intent=intent,
        signals=signals,
    )
    on_file = tuple(
        case.fact(name, observed_at=NOW - rng.choice((timedelta(0), timedelta(minutes=30))))
        for name in FACTS
        if rng.random() < 0.8
    )
    return case, on_file


# -- an independent reading of the rules ---------------------------------------------
# Written from the documentation, not from the engine, so both would have to be wrong
# in the same way for a mistake to pass.


def applies(rule: Rule, case: Case) -> bool:
    intent, cap = case.action(), case.capability
    return all(
        (
            not rule.capabilities or cap.id in rule.capabilities,
            not rule.principal_roles or bool(rule.principal_roles & case.roles),
            not rule.purposes or bool(rule.purposes & LINES[case.purpose]),
            not rule.domains or cap.domain in rule.domains,
            not rule.labels or bool(rule.labels & intent.labels),
            rule.amount_over is None
            or (intent.amount is not None and intent.amount > rule.amount_over),
            rule.risk_tier_at_least is None or cap.risk_tier >= rule.risk_tier_at_least,
        )
    )


def guardrail_refuses(pack: PolicyPack, case: Case, on_file: tuple[Any, ...]) -> bool:
    """Whether this guardrail pack, read alone, forbids the action."""
    if case.capability.id in pack.hard_deny_capabilities:
        return True
    age = {fact.name: NOW - fact.observed_at for fact in on_file}
    held = case.auth
    window = timedelta(seconds=(pack.thresholds or Thresholds()).step_up_max_age_seconds)
    assert case.authenticated_at is not None
    if held is AuthStrength.STEP_UP and NOW - case.authenticated_at > window:
        held = AuthStrength.MULTI_FACTOR
    for rule in pack.rules:
        if not applies(rule, case):
            continue
        if rule.effect is RuleEffect.DENY:
            return True
        if rule.min_auth_strength is not None and held < rule.min_auth_strength:
            return True
        for condition in rule.facts:
            if case.emergency and condition.name in rule.waivable_facts:
                continue
            if condition.name not in age:
                return True
            if condition.max_age is not None and age[condition.name] > condition.max_age:
                return True
    for tier, posture in pack.tier_posture.items():
        if tier <= case.capability.risk_tier and (
            held < posture.min_auth_strength
            or (posture.requires_attested_workload and not case.attested)
        ):
            return True
    assert pack.thresholds is not None and case.signals is not None
    return case.signals["injection_probability"] >= pack.thresholds.injection_deny


def guardrail_demands(pack: PolicyPack, case: Case) -> frozenset[Obligation]:
    duties: set[Obligation] = set()
    for rule in pack.rules:
        if applies(rule, case):
            duties |= rule.obligations
    for tier, posture in pack.tier_posture.items():
        if tier <= case.capability.risk_tier:
            duties |= posture.obligations
    return frozenset(duties)


@pytest.mark.parametrize("seed", range(10))
def test_composition_only_tightens(seed: int) -> None:
    rng = random.Random(seed)
    seen: Counter[str] = Counter()
    for _ in range(40):
        rails = [random_guardrail(rng, name) for name in ("base", "extra")]
        business = random_domain(rng)
        packs = [*rails, business]
        rng.shuffle(packs)
        together = engine(*packs)
        alone_with = [(rail, engine(rail, business)) for rail in rails]
        for _ in range(15):
            case, on_file = random_case(rng)
            decision = case.decide(together, *on_file)
            seen[decision.effect] += 1
            for rail, single in alone_with:
                alone = case.decide(single, *on_file)
                if can_start(case, rail, business):
                    assert RANK[decision.effect] <= RANK[alone.effect]
                if guardrail_refuses(rail, case, on_file):
                    seen["refused by a guardrail"] += 1
                    assert decision.effect is Effect.DENY
                elif decision.effect is not Effect.DENY:
                    assert guardrail_demands(rail, case) <= decision.obligations
                    assert alone.obligations <= decision.obligations
    assert min(seen[key] for key in (*Effect, "refused by a guardrail")) >= 5, seen


def mutate(rng: random.Random, pack: PolicyPack) -> PolicyPack:
    """One or two edits of the kind a person makes."""
    rules = list(pack.rules)
    for _ in range(rng.randint(1, 2)):
        move = rng.random()
        if move < 0.2 or not rules:
            kinds = [RuleEffect.DENY, RuleEffect.REQUIRE]
            if pack.owns_domains:
                kinds.append(RuleEffect.ALLOW)
            rules.append(random_rule(rng, f"new-{rng.random()}", rng.choice(kinds)))
        elif move < 0.35:
            rules.pop(rng.randrange(len(rules)))
        else:
            spot = rng.randrange(len(rules))
            old = rules[spot]
            effect = old.effect
            if rng.random() < 0.1:
                effect = RuleEffect.DENY
            other = random_rule(rng, old.id, effect)
            if other.effect is old.effect:
                rules[spot] = graft(rng, old, other)
            else:
                rules[spot] = other
    changed = replace(pack, rules=tuple(rules))
    if not pack.owns_domains and rng.random() < 0.5:
        donor = random_guardrail(rng, pack.name)
        part = rng.choice(("tier_posture", "thresholds", "hard_deny_capabilities"))
        changed = replace(changed, **{part: getattr(donor, part)})
    return changed


def graft(rng: random.Random, old: Rule, other: Rule) -> Rule:
    """``old`` with one field taken from ``other``, when that is a valid rule."""
    name = rng.choice([f.name for f in fields(Rule) if f.name not in ("id", "effect")])
    values: dict[str, Any] = {name: getattr(other, name)}
    if name == "facts":
        values["waivable_facts"] = other.waivable_facts
    try:
        return replace(old, **values)
    except Exception:
        return old


def loosened(before: PolicyDecision, after: PolicyDecision) -> bool:
    return RANK[after.effect] > RANK[before.effect]


@pytest.mark.parametrize("seed", range(10))
def test_no_widening_means_no_request_gets_more(seed: int) -> None:
    """Stronger than "nothing becomes allowed": a denial does not become a review either."""
    rng = random.Random(1000 + seed)
    seen: Counter[str] = Counter()
    for _ in range(120):
        rail, business = random_guardrail(rng, "base"), random_domain(rng)
        if rng.random() < 0.5:
            new_rail, new_business = mutate(rng, rail), business
            changes = diff(rail, new_rail)
        else:
            new_rail, new_business = rail, mutate(rng, business)
            changes = diff(business, new_business)
        before = engine(rail, business)
        after = engine(new_rail, new_business)
        quiet = not widens(changes)
        for _ in range(12):
            case, on_file = random_case(rng)
            if not can_start(case, rail, business):
                continue
            old, new = case.decide(before, *on_file), case.decide(after, *on_file)
            if quiet:
                seen["quiet"] += 1
                seen["tightened"] += loosened(new, old)
                assert not loosened(old, new), changes
                if new.effect is not Effect.DENY:
                    assert old.obligations <= new.obligations, changes
            else:
                seen["widened for real"] += loosened(old, new)
    assert min(seen[key] for key in ("quiet", "tightened", "widened for real")) >= 5, seen


def test_a_new_requirement_can_ground_a_bare_allow() -> None:
    case = Case()
    business = domain(allow(facts=()))
    old = guardrail()
    new = guardrail(Rule("known", RuleEffect.REQUIRE, facts=(RECORD,)))
    assert not can_start(case, old, business)
    assert case.decide(engine(old, business)).reason_code == "ungrounded_effect"
    assert can_start(case, new, business)
    assert case.decide(engine(new, business)).effect is Effect.ALLOW
    assert [change.kind for change in diff(old, new)] == [ChangeKind.TIGHTENING]


def test_the_kit_starts_from_an_allowed_action() -> None:
    assert Case().decide(engine(guardrail(), domain(allow()))).effect is Effect.ALLOW


def test_no_effect_without_fact_or_person() -> None:
    rng = random.Random(73)
    seen: Counter[str] = Counter()
    for _ in range(120):
        built = engine(random_guardrail(rng, "base"), random_domain(rng),
                       general_facts=frozenset({"on_ward"}))
        for _ in range(20):
            case, facts = random_case(rng)
            decision = case.decide(built, *facts)
            if not case.capability.risk_tier.has_side_effect or case.emergency:
                continue
            seen[decision.reason_code] += 1
            if decision.effect is Effect.ALLOW:
                assert "consent" in {fact.name for fact in decision.facts}
    assert min(seen[key] for key in ("ungrounded_effect", "allowed", "approval_required")) > 0

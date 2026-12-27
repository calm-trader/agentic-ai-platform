"""Says why a person has to agree. The engine decides; this only explains it.

A rule like "ask a person above 500" does nothing for an action that always waits for a
person anyway, and its author cannot see that from the rule.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from ..contracts.risk import RiskTier
from .pack import ASKS, PolicyPack, Rule, RuleEffect

if TYPE_CHECKING:  # pragma: no cover
    from ..contracts.labels import LabelScheme
    from ..registry.capability import Capability


def needs_person(capability: Capability) -> bool:
    """Whether the declaration alone asks for a person, before a waiver."""
    return not capability.compiled and capability.asks_a_person


def built_in_reasons(
    capability: Capability, labels: LabelScheme, packs: Iterable[PolicyPack],
    *, now: datetime | None = None,
) -> list[str]:
    """Why a person is asked every time, whatever the rules, the caller or the amount."""
    moment = now or datetime.now(UTC)
    tier = capability.risk_tier
    found = []
    packs = tuple(packs)
    if needs_person(capability) and not any(
        waiver and moment < waiver.ends_at
        for waiver in (pack.waiver_for(capability) for pack in packs)
    ):
        if capability.unresolved_items:
            found.append(f"{capability.bindings.items} has no resolves fact for each item")
        elif capability.irreversible:
            found.append(f"it cannot be undone and is {tier.label}")
        elif capability.unchecked_resource:
            found.append(f"{capability.bindings.resource} is unchecked: name a fact with resolves=")
        else:
            found.append(f"it touches {_list(capability.touches)}")
    if capability.compiled and capability.asks_a_person:
        found.append("the statement asks for it")
    if tier >= RiskTier.R4_HIGH_CONSEQUENCE:
        found.append(f"{tier.label} always needs two people")
    if capability.writes_facts:
        found.append(f"it writes facts that policy relies on: {_list(capability.writes_facts)}")
    found += [
        f"pack {pack.name} asks for it at {tier.label}"
        for pack in packs
        if not capability.compiled and pack.posture_for(tier).obligations & ASKS
    ]
    found += [
        f"the label {label} asks for it"
        for label in sorted(capability.labels)
        if labels.obligations([label]) & ASKS
    ]
    return found


def rule_reasons(rules: Iterable[Rule]) -> list[str]:
    """The rules among ``rules`` that ask for a person."""
    return [
        f"rule {rule.id} asks for it"
        + (f" above {rule.amount_over:,}" if rule.amount_over is not None else "")
        for rule in rules
        if rule.obligations & ASKS
    ]


def always_asked(
    capability: Capability,
    labels: LabelScheme,
    packs: Iterable[PolicyPack],
    *,
    without: Rule | None = None,
) -> list[str]:
    """Why no call of this capability gets past a person, or nothing if one may.

    ``without`` leaves one rule out, to ask whether that rule makes a difference.
    """
    packs = tuple(packs)
    found = built_in_reasons(capability, labels, packs)
    rules = [rule for rule in _reaching(capability, packs) if rule is not without]
    found += rule_reasons(r for r in rules if not _narrow(r) and any_amount(r, capability))
    allows = [rule for rule in rules if rule.effect is RuleEffect.ALLOW]
    if allows and all(rule.obligations & ASKS for rule in allows):
        found += rule_reasons(allows)
    return found


def reaches(rule: Rule, capability: Capability, *, about: Capability | None = None) -> bool:
    """Whether the rule can match some call of this capability."""
    if rule.capabilities and capability.id not in rule.capabilities:
        return False
    if rule.domains and capability.domain not in rule.domains:
        return False
    if not rule.matches_effects(capability.touches, capability.risk_tier):
        return False
    if rule.amount_over is None:
        return True
    if capability.compiled and about is None:
        # A caller without the registry cannot rule out an amount on a cited action.
        return any(a.name == "action" for a in capability.arguments)
    source = about or capability
    if source.max_amount is not None and source.max_amount <= rule.amount_over:
        return False
    return any(
        a.name == source.bindings.amount and (a.maximum is None or a.maximum > rule.amount_over)
        for a in source.arguments
    )


def _reaching(capability: Capability, packs: tuple[PolicyPack, ...]) -> Iterator[Rule]:
    return (rule for pack in packs for rule in pack.rules if reaches(rule, capability))


def _narrow(rule: Rule) -> bool:
    """Whether a require rule leaves out some callers, purposes or data."""
    some = rule.principal_roles or rule.purposes or rule.labels
    return rule.effect is not RuleEffect.REQUIRE or bool(some)


def minimum_amount(capability: Capability) -> Decimal | None:
    for arg in capability.arguments:
        if arg.name == capability.bindings.amount:
            return max(Decimal(0), Decimal(arg.minimum or 0))
    return None


def any_amount(rule: Rule, capability: Capability) -> bool:
    """Whether the rule covers even the smallest amount the guard can accept."""
    low = minimum_amount(capability)
    return rule.amount_over is None or (low is not None and low > rule.amount_over)


def _list(names: Iterable[str]) -> str:
    return ", ".join(sorted(names))

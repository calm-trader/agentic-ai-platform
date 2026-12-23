"""Says why a person has to agree. The engine decides; this only explains it.

A rule like "ask a person above 500" does nothing for an action that always waits for a
person anyway, and its author cannot see that from the rule.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING

from ..contracts.policy import Obligation
from ..contracts.risk import RiskTier
from .pack import PolicyPack, Rule, RuleEffect

if TYPE_CHECKING:  # pragma: no cover
    from ..contracts.labels import LabelScheme
    from ..registry.capability import Capability

ASKS = frozenset({Obligation.REQUIRE_HUMAN_APPROVAL, Obligation.REQUIRE_DUAL_CONTROL})
"""Obligations that put a person in between."""


def built_in_reasons(
    capability: Capability, labels: LabelScheme, packs: Iterable[PolicyPack]
) -> list[str]:
    """Why a person is asked every time, whatever the rules, the caller or the amount."""
    tier = capability.risk_tier
    found = []
    if capability.irreversible and tier >= RiskTier.R3_CUSTOMER_IMPACT:
        found.append(f"it cannot be undone and is {tier.label}")
    if tier >= RiskTier.R4_HIGH_CONSEQUENCE:
        found.append(f"{tier.label} always needs two people")
    if capability.writes_facts:
        found.append(f"it writes facts that policy relies on: {_list(capability.writes_facts)}")
    found += [
        f"pack {pack.name} asks for it at {tier.label}"
        for pack in packs
        if pack.posture_for(tier).obligations & ASKS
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
        + (f" above {rule.amount_over}" if rule.amount_over is not None else "")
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
    found += rule_reasons(r for r in rules if not _narrow(r) and _any_amount(r, capability))
    allows = [rule for rule in rules if rule.effect is RuleEffect.ALLOW]
    if allows and all(rule.obligations & ASKS for rule in allows):
        found += rule_reasons(allows)
    return found


def asked_above(capability: Capability, packs: Iterable[PolicyPack]) -> list[Rule]:
    """The rules that ask for a person above an amount, whoever the caller is."""
    return [
        rule
        for rule in _reaching(capability, tuple(packs))
        if rule.amount_over is not None and rule.obligations & ASKS and not _narrow(rule)
    ]


def reaches(rule: Rule, capability: Capability) -> bool:
    """Whether the rule can match some call of this capability."""
    if rule.capabilities and capability.id not in rule.capabilities:
        return False
    if rule.domains and capability.domain not in rule.domains:
        return False
    return rule.risk_tier_at_least is None or capability.risk_tier >= rule.risk_tier_at_least


def _reaching(capability: Capability, packs: tuple[PolicyPack, ...]) -> Iterator[Rule]:
    return (rule for pack in packs for rule in pack.rules if reaches(rule, capability))


def _narrow(rule: Rule) -> bool:
    """Whether a require rule leaves out some callers, purposes or data."""
    some = rule.principal_roles or rule.purposes or rule.labels
    return rule.effect is not RuleEffect.REQUIRE or bool(some)


def _any_amount(rule: Rule, capability: Capability) -> bool:
    return rule.amount_over is None or (
        rule.amount_over <= 0 and capability.bindings.amount is not None
    )


def _list(names: Iterable[str]) -> str:
    return ", ".join(sorted(names))

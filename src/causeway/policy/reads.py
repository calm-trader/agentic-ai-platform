"""Reads that policy asks for an idempotency key, which a read never has.

The guard gives a read no key. Answering a repeated read from memory would return what
consent no longer allows. So a read under this duty is refused every time, and that is
better found before the app starts than by its first user.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence

from ..contracts.labels import LabelScheme
from ..contracts.policy import Obligation
from ..registry.capability import Capability
from .pack import PolicyPack, Rule, RuleEffect

_KEY = Obligation.REQUIRE_IDEMPOTENCY_KEY


def _reaches(rule: Rule, capability: Capability, labels: frozenset[str]) -> bool:
    """Whether some call to ``capability`` could meet this rule."""
    if rule.effect is RuleEffect.DENY or _KEY not in rule.obligations:
        return False
    if rule.capabilities and capability.id not in rule.capabilities:
        return False
    if rule.domains and capability.domain not in rule.domains:
        return False
    if rule.labels and not rule.labels & labels:
        return False
    if rule.amount_over is not None and capability.bindings.amount is None:
        return False
    least = rule.risk_tier_at_least
    return least is None or capability.risk_tier >= least


def reads_asked_for_a_key(
    capabilities: Iterable[Capability], packs: Sequence[PolicyPack], scheme: LabelScheme
) -> Iterator[tuple[str, str]]:
    """Each read that can never pass, with what to change."""
    for capability in capabilities:
        tier = capability.risk_tier
        if tier.has_side_effect:
            continue
        labels = capability.labels.union(*(a.accepts_labels for a in capability.arguments))
        for pack in packs:
            if _KEY in pack.posture_for(tier).obligations:
                yield capability.id, f"take it out of the {tier.label} tier in pack {pack.name!r}"
            for rule in pack.rules:
                if _reaches(rule, capability, labels):
                    yield (
                        capability.id,
                        f"limit rule {rule.id!r} in pack {pack.name!r} to writes, "
                        "with risk_tier_at_least 2 or by naming capabilities",
                    )
        for label in sorted(labels & scheme.ids()):
            if _KEY in scheme.obligations(frozenset({label})):
                yield capability.id, f"take it off label {label!r}"

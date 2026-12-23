"""Emergencies whose review nobody could answer.

Whoever skips a check in a declared emergency owes a review. While that is overdue they
cannot declare another one. So a review that goes to a role nobody holds would lock people
out, and that is better found before the app starts than in the next emergency.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence

from ..contracts.human import ApprovalRequirement
from ..contracts.labels import LabelScheme
from ..contracts.purpose import PurposeRegistry
from ..contracts.risk import RiskTier
from ..protect import is_prose
from ..registry.capability import Capability
from .pack import PolicyPack, Rule, RuleEffect
from .reads import reaches


def _labels(capability: Capability, scheme: LabelScheme) -> frozenset[str]:
    """Every label a call can bring: its own, and with a text of its own any the run has read."""
    if capability.risk_tier.has_side_effect and any(map(is_prose, capability.arguments)):
        return scheme.ids()
    return capability.labels.union(
        (output.label for output in capability.outputs if output.label),
        *(argument.accepts_labels for argument in capability.arguments),
    )


def _lines(rules: Iterable[Rule], purposes: PurposeRegistry) -> list[frozenset[str]]:
    """For each purpose that the allow rules among ``rules`` permit, it and all above it."""
    known = [purpose.id for purpose in purposes.all()]
    allowed: set[str] = set()
    for rule in rules:
        if rule.effect is RuleEffect.ALLOW:
            allowed |= rule.purposes or set(known)
    return [
        frozenset(above for above in known if purposes.may_narrow(above, purpose))
        for purpose in allowed
    ]


def reviews_for_nobody(
    capabilities: Iterable[Capability],
    packs: Sequence[PolicyPack],
    scheme: LabelScheme,
    purposes: PurposeRegistry,
    *,
    roles: frozenset[str],
    fallback: ApprovalRequirement,
) -> Iterator[str]:
    """What to change, for each capability an emergency can reach and nobody could review.

    ``roles`` is every role of the app. An app that lists none is believed about the role a
    capability names, and has to name one.
    """
    for capability in capabilities:
        if capability.risk_tier is RiskTier.R5_PROHIBITED:
            continue
        labels = _labels(capability, scheme)
        near = [
            rule for pack in packs for rule in pack.rules if reaches(rule, capability, labels)
        ]
        lines = _lines(near, purposes)
        skips = sorted(
            rule.id
            for rule in near
            if rule.waivable_facts
            and any(not rule.purposes or rule.purposes & line for line in lines)
        )
        asked = capability.approval or fallback
        if not skips or asked.authority & roles or (capability.approval and not roles):
            continue
        yield (
            f"{capability.id}: an emergency can skip a check of rule {skips[0]!r}, and the review "
            f"after it goes to {sorted(asked.authority)}, "
            + (
                "which AppSpec.roles does not list; correct the role or list it"
                if capability.approval
                else "because the capability has no approval=ApprovalRequirement(...); name there "
                "who reviews it, or list that role in AppSpec.roles"
            )
        )

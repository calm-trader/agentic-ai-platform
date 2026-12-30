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
from ..registry.capability import Capability
from .grounds import purpose_lines
from .pack import PolicyPack
from .people import reaches
from .reads import reachable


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
    lines = purpose_lines(purposes)
    for capability in capabilities:
        if capability.risk_tier is RiskTier.R5_PROHIBITED or any(
            capability.id in pack.hard_deny_capabilities for pack in packs
        ):
            continue
        near = [r for pack in packs for r in pack.rules if reaches(r, capability)]
        skips = sorted({
            rule.id for rule, _ in reachable(capability, near, scheme, lines, None)
            if rule.waivable_facts
        })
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

"""Action risk tiers.

Risk changes the execution path. Read, reversible write, customer-impacting
and privileged actions must not share one control path, so every registered
capability declares a tier and the platform derives its control posture from
it. Tiers are an ``IntEnum`` so policy can express floors and ceilings with
comparisons, and so a judgment plane's *proposed* tier can be clamped against
the registry's declared tier without a mapping table.

The scale is the one in the north-star architecture; institutions extend the
posture attached to a tier in a policy pack rather than renumbering the tiers.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import IntEnum, StrEnum
from types import MappingProxyType


class RiskTier(IntEnum):
    """How much a capability can cost if it goes wrong."""

    R0_INFORMATIONAL = 0
    """Public knowledge, non-sensitive drafting. No side effect."""

    R1_INTERNAL_READ = 1
    """Entitled reads: policy search, case summarisation. No side effect."""

    R2_REVERSIBLE_WRITE = 2
    """Create a ticket, draft a communication, update low-risk metadata."""

    R3_CUSTOMER_IMPACT = 3
    """Customer- or money-facing: notices, bounded refunds, account workflow."""

    R4_HIGH_CONSEQUENCE = 4
    """Large monetary action, access change, destructive admin, filings."""

    R5_PROHIBITED = 5
    """Actions an agent may never autonomously perform. Hard deny."""

    @property
    def has_side_effect(self) -> bool:
        """Whether reaching this tier can change the world outside the run."""
        return self >= RiskTier.R2_REVERSIBLE_WRITE

    @property
    def label(self) -> str:
        """Short human label for dashboards, CLI output and evidence."""
        return self.name.split("_", 1)[0]


def proposed_tier(score: float) -> RiskTier:
    """A tie between tiers goes to the higher one."""
    whole = int(score)
    return RiskTier(whole + (score - whole >= 0.5))


class Touches(StrEnum):
    """What changes when a capability runs. A read touches NOTHING."""

    NOTHING = "nothing"
    RECORD = "record"
    MESSAGE = "message"
    MONEY = "money"
    RIGHT = "right"
    CARE = "care"
    SYSTEM = "system"


FLOOR: Mapping[Touches, RiskTier] = MappingProxyType({
    Touches.NOTHING: RiskTier.R1_INTERNAL_READ,
    Touches.RECORD: RiskTier.R2_REVERSIBLE_WRITE,
    Touches.MESSAGE: RiskTier.R3_CUSTOMER_IMPACT,
    Touches.MONEY: RiskTier.R3_CUSTOMER_IMPACT,
    Touches.RIGHT: RiskTier.R3_CUSTOMER_IMPACT,
    Touches.CARE: RiskTier.R3_CUSTOMER_IMPACT,
    Touches.SYSTEM: RiskTier.R3_CUSTOMER_IMPACT,
})

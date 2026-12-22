"""A pack has to fit the capabilities that are really registered."""

from __future__ import annotations

import pytest

from causeway.contracts.risk import RiskTier
from causeway.errors import ConfigurationError
from causeway.policy.pack import Rule, RuleEffect, compose
from causeway.registry.capability import CapabilityRegistry
from policy_kit import allow, capability, domain, guardrail

REGISTRY = CapabilityRegistry(
    [
        capability(),
        capability(id="undo"),
        capability(RiskTier.R1_INTERNAL_READ, id="pay", domain="bank"),
    ]
)
BANK = domain(name="bank", owns_domains=frozenset({"bank"}))


def test_a_pack_that_fits_is_accepted() -> None:
    compose(guardrail(), domain(allow()), BANK).validate_against(REGISTRY)


def test_a_pack_cannot_allow_another_domains_capability() -> None:
    greedy = domain(allow(capabilities=frozenset({"act", "pay"})))
    for pack in (greedy, compose(guardrail(), greedy, BANK)):
        with pytest.raises(ConfigurationError, match="allows pay, which belongs to domain bank"):
            pack.validate_against(REGISTRY)


def test_a_misspelt_name_in_a_deny_rule_is_refused() -> None:
    """It would otherwise deny nothing, and nobody would notice."""
    typo = Rule(id="stop", effect=RuleEffect.DENY, capabilities=frozenset({"pya"}))
    with pytest.raises(ConfigurationError, match="rule stop: capability pya"):
        domain(allow(), typo).validate_against(REGISTRY)
    with pytest.raises(ConfigurationError, match="hard_deny_capabilities: pya"):
        domain(hard_deny_capabilities=frozenset({"pya"})).validate_against(REGISTRY)
    place = Rule(id="stop", effect=RuleEffect.DENY, domains=frozenset({"bnak"}))
    with pytest.raises(ConfigurationError, match="domain bnak"):
        domain(place).validate_against(REGISTRY)


def test_a_guardrail_may_name_what_this_application_lacks_but_it_is_listed() -> None:
    rail = guardrail(hard_deny_capabilities=frozenset({"erase"}))
    compose(rail, domain(), BANK).validate_against(REGISTRY)
    assert rail.unresolved(REGISTRY) == ("base@1 hard_deny_capabilities: erase",)


def test_a_capability_in_a_domain_nobody_owns_is_refused() -> None:
    with pytest.raises(ConfigurationError, match="no pack owns domain bank of capability pay"):
        compose(guardrail(), domain(allow())).validate_against(REGISTRY)

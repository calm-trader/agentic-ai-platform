"""Which kind of data goes with which purpose, for every pair in the three industry profiles.

Each table names every label. A purpose is open when no guardrail rule refuses the pair
outright. Open does not mean allowed: a domain pack still has to allow the action, and other
rules may ask for a fact or a person. A new label or purpose makes a test here fail until
somebody has decided about it.
"""

from __future__ import annotations

import pytest

from causeway.contracts.risk import RiskTier, Touches
from causeway.policy.pack import RuleEffect, RuleQuery
from causeway.profiles import Profile, load_profile


def refused_for_all_data(profile: Profile) -> set[str]:
    """Purposes a rule denies whatever the data is."""
    return {
        purpose
        for rule in profile.guardrails.rules
        if rule.effect is RuleEffect.DENY and rule.purposes and not rule.labels
        for purpose in rule.purposes
    }


def open_purposes(profile: Profile, label: str, tier: RiskTier, touches: Touches) -> set[str]:
    """The purposes for which no rule refuses data with this label."""
    purposes = [purpose.id for purpose in profile.purposes.all()]
    found = set()
    for purpose in purposes:
        line = frozenset(p for p in purposes if profile.purposes.may_narrow(p, purpose))
        query = RuleQuery(
            capability="any.thing",
            domain="anything",
            roles=frozenset(),
            purpose=purpose,
            purpose_line=line,
            labels=frozenset({label}),
            amount=None,
            risk_tier=tier,
            touches=frozenset({touches}),
        )
        denied = any(
            rule.effect is RuleEffect.DENY and rule.matches(query)
            for rule in profile.guardrails.rules
        )
        if not denied:
            found.add(purpose)
    return found


SERVICING = {"customer_servicing", "dispute_resolution", "client_communication"}
PAYMENTS = {"payment_operations", "payee_maintenance", "payment_release"}
CONTROL = {"fraud_prevention", "financial_crime", "audit_and_exam"}
DESK = SERVICING | PAYMENTS | CONTROL | {"credit_decision", "deal_execution"}
"""Everything but marketing and research."""

FINANCIAL = {
    "npi": DESK,
    "ssn": DESK,
    "account_number": DESK,
    "pan": DESK,
    # Published research names analysts and how to reach them, and a pattern cannot tell
    # them from customers.
    "aba_routing": DESK | {"investment_research"},
    "email": DESK | {"investment_research"},
    "us_phone": DESK | {"investment_research"},
    "consumer_report": {"credit_decision"},
    "card_security_code": set(),
    "credential": set(),
    "mnpi": PAYMENTS | CONTROL | {"credit_decision", "deal_execution"},
    "restricted_record": set(),
}

DISCLOSURES = {
    "outside_disclosure",
    "disclosure_with_consent",
    "disclosure_routine_use",
    "disclosure_law_enforcement",
    "disclosure_health_or_safety",
    "disclosure_court_order",
}
NOT_CASEWORK = DISCLOSURES | {"individual_access", "foia_processing", "security_monitoring"}
DECISIONS = {"eligibility_determination", "continuing_review", "appeal_review"}
CHECKS = {"computer_matching", "program_integrity"}
CASEWORK = DECISIONS | {"benefits_administration", "claimant_service"}
EVERYTHING = NOT_CASEWORK | CHECKS | CASEWORK

GOVERNMENT = {
    "credential": set(),
    "cui_basic": EVERYTHING,
    "privacy_act_record": EVERYTHING,
    "ssn": EVERYTHING,
    "federal_tax_information": EVERYTHING,  # and always an authority on file
    "health_information": EVERYTHING,
    "law_enforcement": EVERYTHING - {"claimant_service", "individual_access"},
    "unverified_match": EVERYTHING - DECISIONS,
    "prohibited_factor": NOT_CASEWORK,
    "classified": set(),
}


@pytest.mark.parametrize("label", [item.id for item in load_profile("financial").labels.all()])
def test_banking_data_goes_only_with_the_purposes_listed(label: str) -> None:
    profile = load_profile("financial")
    allowed = open_purposes(profile, label, RiskTier.R1_INTERNAL_READ, Touches.NOTHING)
    assert allowed == FINANCIAL[label]


@pytest.mark.parametrize("label", [item.id for item in load_profile("government").labels.all()])
def test_agency_data_goes_only_with_the_purposes_listed(label: str) -> None:
    """For a write. An unverified match may be read as a lead."""
    profile = load_profile("government")
    allowed = open_purposes(profile, label, RiskTier.R2_REVERSIBLE_WRITE, Touches.RECORD)
    assert allowed == GOVERNMENT[label]


@pytest.mark.parametrize("label", [item.id for item in load_profile("healthcare").labels.all()])
def test_patient_data_goes_only_with_the_purposes_listed(label: str) -> None:
    profile = load_profile("healthcare")
    usable = {purpose.id for purpose in profile.purposes.all()} - refused_for_all_data(profile)
    closed = {
        "credential": usable,
        "phi.part2": {"legal_process"},
        "phi.part2.counseling_notes": {"legal_process"},
        "phi.self_pay_restricted": {
            purpose for purpose in usable if purpose.startswith(("payment", "operations"))
        },
        "phi": set(),
        "phi.psychotherapy_notes": set(),
    }
    allowed = open_purposes(profile, label, RiskTier.R1_INTERNAL_READ, Touches.NOTHING)
    assert allowed == usable - closed[label]


def test_healthcare_refuses_three_purposes_for_all_data() -> None:
    profile = load_profile("healthcare")
    assert refused_for_all_data(profile) == {"marketing", "sale_of_phi", "model_training"}


def test_unknown_purpose_lists_the_choices() -> None:
    from causeway.errors import ConfigurationError

    registry = load_profile("financial").purposes
    with pytest.raises(ConfigurationError, match="unknown purpose 'service': choose") as error:
        registry.require("service")
    assert all(p.id in str(error.value) for p in registry.all())

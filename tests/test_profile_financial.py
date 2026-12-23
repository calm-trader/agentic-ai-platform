"""The banking and investments profile: what it says, and what it refuses."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

import causeway.profiles
from causeway.contracts.labels import Fallback
from causeway.contracts.risk import RiskTier
from causeway.policy.pack import load_pack
from causeway.profiles import load_profile

HERE = Path(causeway.profiles.__file__).parent / "financial"
FILES = ("profile.json", "guardrails.json", "controls.json")


def raw(name: str) -> Any:
    return json.loads((HERE / name).read_text(encoding="utf-8"))


CONTROLS: dict[str, dict[str, Any]] = {c["id"]: c for c in raw("controls.json")["controls"]}


def test_the_profile_loads_and_its_guardrails_grant_nothing() -> None:
    profile = load_profile("financial")
    assert profile.id == "financial"
    assert not any(rule.effect.value == "allow" for rule in profile.guardrails.rules)


def test_every_reference_resolves() -> None:
    profile, pack = raw("profile.json"), raw("guardrails.json")
    for item in (*profile["labels"], *profile["retention"], *pack["rules"]):
        assert item["source"] in CONTROLS, item["id"]


@pytest.mark.parametrize("name", FILES)
def test_no_file_claims_more_than_software_can_do(name: str) -> None:
    text = (HERE / name).read_text(encoding="utf-8")
    assert not re.search(r"\bcompliant\b|tamper.?proof|de-?identif|certified", text, re.I)
    assert "\\u2014" not in text and "\u2014" not in text


def test_controls_are_complete_and_name_real_check_ids() -> None:
    assert 15 <= len(CONTROLS) <= 25
    for control in CONTROLS.values():
        assert control["url"].startswith("https://") and control["you_must"], control["id"]
        assert control["coverage"] in ("enforced", "supported", "organisation")
        assert all(re.fullmatch(r"CW-[A-Z]+-\d\d", check) for check in control["checks"])
        # A claim of enforcement without a check, or a check without a claim, misleads.
        assert bool(control["checks"]) == (control["coverage"] != "organisation"), control["id"]


def test_dual_control_alone_does_not_enforce_the_security_guidelines() -> None:
    control = CONTROLS["bank-security-guidelines"]
    assert control["coverage"] == "supported"
    assert "does not cover encryption" in control["mechanism"]


def test_the_cap_on_provisional_credit_is_named_as_a_gap() -> None:
    assert "full amount of the alleged error" in CONTROLS["reg-e-disputes"]["you_must"]


def test_model_risk_guidance_is_not_presented_as_a_mandate() -> None:
    control = CONTROLS["model-risk-sr-26-2"]
    assert (control["status"], control["coverage"]) == ("guidance", "organisation")
    assert "not within its scope" in control["requirement"]
    assert "no enforceable standards" in control["requirement"]


def test_a_proposed_rule_claims_no_enforcement() -> None:
    proposed = [c for c in CONTROLS.values() if c["status"] == "proposed"]
    assert proposed
    assert all(not c["checks"] and c["coverage"] == "organisation" for c in proposed)


def test_the_record_rule_says_what_a_hash_chain_does_not_do() -> None:
    assert "meets neither option" in CONTROLS["sec-17a-4"]["mechanism"]


def test_no_label_name_gives_away_a_report() -> None:
    """A placeholder shows the label's name to a model, so the name must say nothing."""
    for label in raw("profile.json")["labels"]:
        assert not re.search(r"\bsar\b|suspicious|aml", f"{label['id']} {label['title']}", re.I)


def test_card_codes_and_credentials_can_never_be_stored() -> None:
    labels = load_profile("financial").labels
    for name in ("card_security_code", "credential"):
        assert not labels.get(name).storable
        assert labels.get(name).fallback is Fallback.WITHHOLD


def test_servicing_never_narrows_to_marketing_or_across_the_barrier() -> None:
    purposes = load_profile("financial").purposes
    assert purposes.may_narrow("customer_servicing", "dispute_resolution")
    for held, wanted in (
        ("customer_servicing", "marketing"),
        ("deal_execution", "investment_research"),
        ("investment_research", "deal_execution"),
        ("fraud_prevention", "financial_crime"),
        ("payee_maintenance", "payment_release"),
    ):
        assert not purposes.may_narrow(held, wanted)


def test_the_top_tier_asks_for_two_people_and_a_fresh_sign_in() -> None:
    posture = load_pack(HERE / "guardrails.json").posture_for(RiskTier.R4_HIGH_CONSEQUENCE)
    names = {item.value for item in posture.obligations}
    assert {"require_dual_control", "require_human_approval", "require_step_up_auth"} <= names

"""Only the record can lift a rule's own fact checks."""

from dataclasses import replace
from datetime import timedelta

import pytest

from causeway.contracts.facts import Fact, FactCondition, FactRequest
from causeway.contracts.policy import Effect, Obligation
from causeway.errors import ConfigurationError
from causeway.gateway.facts import FactDirectory, answer
from causeway.policy import Rule, RuleEffect, compose, load_pack, ungrounded
from policy_kit import LABELS, NOW, Case, allow, capability, domain, engine, guardrail

SIGNED = FactCondition("signed")
EXEMPT = FactCondition("exempt", timedelta(seconds=20))


def check() -> Rule:
    return Rule("form", RuleEffect.REQUIRE, facts=(SIGNED,), unless=EXEMPT)


def test_round_trip() -> None:
    pack = guardrail(check())
    doc = pack.to_document()
    assert doc["rules"][0]["unless"] == {"name": "exempt", "max_age_seconds": 20}
    assert load_pack(doc) == pack
    assert pack.fact_names() == {"signed", "exempt"}
    assert pack.artifact_digest != guardrail(replace(check(), unless=None)).artifact_digest
    with pytest.raises(ConfigurationError, match="in both"):
        compose(pack, domain(check()))


@pytest.mark.parametrize(("effect", "facts", "asks", "fix"), [
    ("allow", True, "", "put unless on a require rule"),
    ("deny", True, "", "put unless on a require rule"),
    ("require", False, "", "add facts"),
    ("require", True, "require_human_approval", "ask for a person in a separate rule"),
    ("require", True, "require_dual_control", "ask for a person in a separate rule"),
])
def test_bad_rule(effect: str, facts: bool, asks: str, fix: str) -> None:
    with pytest.raises(ConfigurationError, match=fix):
        load_pack({"name": "rules", "version": "1", "kind": "guardrail", "rules": [{
            "id": "form", "effect": effect, "unless": {"name": "exempt"},
            **({"facts": [{"name": "signed"}]} if facts else {}),
            **({"obligations": [asks]} if asks else {}),
        }]})


def test_record_first() -> None:
    asked = []

    class Forms:
        names = frozenset({"signed", "exempt", "record.exists"})

        def fetch(self, request: FactRequest) -> Fact:
            asked.append(request.name)
            return answer(request, holds=True, source="office", ref="form-1")

    rule = replace(check(), purposes=frozenset({"care"}),
                   obligations=frozenset({Obligation.RECORD_DISCLOSURE}))
    built = engine(guardrail(), domain(allow(), rule))
    for purpose in ("care", "billing"):
        case = Case(purpose=purpose, intent={"subject": "p1"}, run_subject="p1")
        needed = built.required_facts(
            intent=case.action(), delegation=case.signed(), capability=case.capability
        )
        asked.clear()
        found = FactDirectory([Forms()]).gather(needed, case.action(), fields=frozenset(), now=NOW)
        assert asked == (["exempt", "record.exists"] if purpose == "care" else ["record.exists"])
        decision = case.decide(built, *found.values())
        assert decision.effect is Effect.ALLOW
        assert {f.name for f in decision.facts} == set(asked)
        assert (Obligation.RECORD_DISCLOSURE in decision.obligations) == (purpose == "care")


def test_fallback() -> None:
    case = Case()
    built = engine(guardrail(check()), domain(allow()))
    yes = case.fact("exempt")
    for facts in ((), (replace(yes, holds=False),), (replace(yes, request_digest="wrong"),),
                  (replace(yes, observed_at=NOW - timedelta(seconds=21)),)):
        denied = case.decide(built, *facts)
        assert denied.reason_code == "fact_missing:signed"
        assert "or have the record confirm exempt" in denied.explanation
        assert case.decide(built, *facts, case.fact("signed")).effect is Effect.ALLOW


def test_shared_fact() -> None:
    strict = replace(check(), facts=(FactCondition("signed", timedelta(seconds=1)),))
    other = Rule("other", RuleEffect.REQUIRE, facts=(SIGNED,), unless=FactCondition("excused"))
    built = engine(guardrail(strict), domain(allow(), other))
    case = Case()
    old = case.fact("signed", observed_at=NOW - timedelta(seconds=5))
    assert case.decide(built, old, case.fact("exempt")).effect is Effect.ALLOW
    assert case.decide(built, old, case.fact("excused")).reason_code == "fact_missing:signed"
    profile = Rule("profile", RuleEffect.REQUIRE, facts=(SIGNED,))
    built = engine(guardrail(profile), domain(allow(), other))
    denied = case.decide(built, case.fact("excused"))
    assert denied.reason_code == "fact_missing:signed"
    assert "excused" not in denied.explanation


def test_both_paths_need_ground() -> None:
    packs = guardrail(check()), domain(allow(facts=()))
    for name in ("exempt", "signed"):
        general = frozenset({name})
        assert ungrounded([capability()], packs, LABELS, general=general)
        assert Case().decide(engine(*packs, general_facts=general)).reason_code == (
            "ungrounded_effect"
        )


def test_empty_facts() -> None:
    with pytest.raises(ConfigurationError, match="add facts or remove unless"):
        load_pack({"name": "rules", "version": "1", "kind": "guardrail", "rules": [{
            "id": "form", "effect": "require", "unless": {"name": "exempt"}, "facts": [],
        }]})


def test_only_the_stricter_rule_still_needs_an_answer() -> None:
    rule = replace(check(), facts=(FactCondition("signed", timedelta(seconds=1)),))
    built = engine(guardrail(rule), domain(allow(facts=(SIGNED,))))
    case = Case()
    old = case.fact("signed", observed_at=NOW - timedelta(seconds=2))
    assert "or have the record confirm exempt" in case.decide(built, old).explanation
    assert case.decide(built, old, case.fact("exempt")).effect is Effect.ALLOW

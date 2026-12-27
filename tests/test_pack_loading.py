"""Strict loading: a typing mistake in a policy never widens access."""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from causeway.contracts.facts import FactCondition
from causeway.contracts.identity import AuthStrength
from causeway.contracts.policy import Obligation
from causeway.contracts.risk import RiskTier
from causeway.errors import ConfigurationError
from causeway.policy.pack import (
    PackKind,
    PolicyPack,
    Rule,
    RuleEffect,
    Thresholds,
    TierPosture,
    compose,
    load_pack,
)

GUARDRAIL: dict[str, Any] = {
    "name": "base",
    "version": "2030.01.01",
    "kind": "guardrail",
    "description": "Baseline",
    "hard_deny_capabilities": ["erase"],
    "rules": [
        {
            "id": "big-amounts",
            "effect": "require",
            "domains": ["clinic"],
            "principal_roles": ["nurse"],
            "labels": ["health"],
            "amount_over": "100.50",
            "risk_tier_at_least": 2,
            "min_auth_strength": "multi_factor",
            "obligations": ["require_human_approval"],
            "facts": [{"name": "consent", "max_age_seconds": 60}, {"name": "on_ward"}],
            "waivable_facts": ["consent"],
            "permitted_fields": [],
            "retention_class": "six_years",
            "disclose_reason": True,
            "description": "Large amounts",
            "source": "C-1",
        },
        {"id": "no-ads", "effect": "deny", "purposes": ["ads"], "reason_code": "no_ads"},
    ],
    "tier_posture": {
        "3": {
            "obligations": ["emit_enhanced_evidence"],
            "min_auth_strength": "step_up",
            "requires_attested_workload": True,
            "review_queue": "reviews",
        }
    },
    "thresholds": {"injection_deny": 0.5, "step_up_max_age_seconds": 120},
}
DOMAIN: dict[str, Any] = {
    "name": "clinic",
    "version": "1",
    "kind": "domain",
    "owns_domains": ["clinic"],
    "rules": [{"id": "read", "effect": "allow", "capabilities": ["read_chart"]}],
}


def edited(source: dict[str, Any], *path: Any, value: Any) -> dict[str, Any]:
    """A copy of ``source`` with one place set."""
    result = copy.deepcopy(source)
    spot: Any = result
    for step in path[:-1]:
        spot = spot[step]
    spot[path[-1]] = value
    return result


def refuses(document: Any, *parts: str) -> None:
    with pytest.raises(ConfigurationError) as caught:
        load_pack(document)
    for part in parts:
        assert part in str(caught.value)


def test_every_field_arrives() -> None:
    pack = load_pack(GUARDRAIL)
    assert pack.rules[0] == Rule(
        id="big-amounts",
        effect=RuleEffect.REQUIRE,
        domains=frozenset({"clinic"}),
        principal_roles=frozenset({"nurse"}),
        labels=frozenset({"health"}),
        amount_over=Decimal("100.50"),
        risk_tier_at_least=RiskTier.R2_REVERSIBLE_WRITE,
        min_auth_strength=AuthStrength.MULTI_FACTOR,
        obligations=frozenset({Obligation.REQUIRE_HUMAN_APPROVAL}),
        facts=(FactCondition("consent", timedelta(seconds=60)), FactCondition("on_ward")),
        waivable_facts=frozenset({"consent"}),
        permitted_fields=frozenset(),
        retention_class="six_years",
        disclose_reason=True,
        description="Large amounts",
        source="C-1",
    )
    assert pack.thresholds == Thresholds(injection_deny=0.5, step_up_max_age_seconds=120)
    assert pack.posture_for(RiskTier.R3_CUSTOMER_IMPACT).review_queue == "reviews"
    assert pack.fact_names() == {"consent", "on_ward"}


@pytest.mark.parametrize("source", [GUARDRAIL, DOMAIN])
def test_writing_and_reading_a_pack_gives_the_same_pack(source: dict[str, Any]) -> None:
    pack = load_pack(source)
    again = load_pack(json.loads(json.dumps(pack.to_document())))
    assert again == pack
    assert again.artifact_digest == pack.artifact_digest


def test_the_digest_covers_every_field() -> None:
    base = load_pack(GUARDRAIL).artifact_digest
    changes: list[tuple[tuple[Any, ...], Any]] = [
        (("rules", 0, "disclose_reason"), False),
        (("rules", 0, "facts", 0, "max_age_seconds"), 61),
        (("rules", 0, "amount_over"), "100.51"),
        (("thresholds", "injection_deny"), 0.51),
        (("tier_posture", "3", "min_auth_strength"), "multi_factor"),
        (("hard_deny_capabilities",), []),
    ]
    for path, value in changes:
        assert load_pack(edited(GUARDRAIL, *path, value=value)).artifact_digest != base


def _places(value: Any, path: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    """The path of every object inside ``value``."""
    if isinstance(value, dict):
        inner = [place for key, item in value.items() for place in _places(item, (*path, key))]
        return [path, *inner]
    if isinstance(value, list):
        return [place for i, item in enumerate(value) for place in _places(item, (*path, i))]
    return []


def _keys(place: tuple[Any, ...]) -> list[tuple[Any, ...]]:
    spot: Any = GUARDRAIL
    for step in place:
        spot = spot[step]
    return [(*place, key) for key in spot]


@pytest.mark.parametrize("place", _places(GUARDRAIL), ids=str)
def test_an_unknown_key_is_refused_at_every_depth(place: tuple[Any, ...]) -> None:
    where = "$" + "".join(f"[{s}]" if isinstance(s, int) else f".{s}" for s in place)
    refuses(edited(GUARDRAIL, *place, "extra", value=1), f"{where}.extra", "unknown key")


@pytest.mark.parametrize(
    "place", [key for place in _places(GUARDRAIL) for key in _keys(place)], ids=str
)
def test_misspelling_any_key_is_refused(place: tuple[Any, ...]) -> None:
    """0.1 loaded a misspelt condition as "matches everything"."""
    document = copy.deepcopy(GUARDRAIL)
    spot: Any = document
    for step in place[:-1]:
        spot = spot[step]
    spot[f"{place[-1]}z"] = spot.pop(place[-1])
    refuses(document, f"{place[-1]}")


def test_the_message_suggests_the_right_spelling() -> None:
    refuses(
        edited(GUARDRAIL, "rules", 1, "purposez", value=["ads"]),
        "$.rules[1].purposez",
        "did you mean 'purposes'",
    )


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("name",), ""),
        (("name",), 3),
        (("version",), None),
        (("kind",), "composed"),
        (("kind",), "guard"),
        (("rules",), {}),
        (("rules", 0, "capabilities"), "read_chart"),
        (("rules", 0, "capabilities"), ["*"]),
        (("rules", 0, "capabilities"), ["read chart"]),
        (("rules", 0, "capabilities"), [" read_chart"]),
        (("rules", 0, "capabilities"), []),
        (("rules", 0, "purposes"), []),
        (("rules", 0, "purposes"), None),
        (("rules", 0, "purposes"), ["care", "care"]),
        (("rules", 0, "labels"), [1]),
        (("rules", 0, "amount_over"), 100.5),
        (("rules", 0, "amount_over"), "lots"),
        (("rules", 0, "amount_over"), "-1"),
        (("rules", 0, "amount_over"), "Infinity"),
        (("rules", 0, "amount_over"), True),
        (("rules", 0, "risk_tier_at_least"), 6),
        (("rules", 0, "risk_tier_at_least"), "2"),
        (("rules", 0, "risk_tier_at_least"), True),
        (("rules", 0, "min_auth_strength"), 2),
        (("rules", 0, "min_auth_strength"), "strong"),
        (("rules", 0, "obligations"), ["require_human_aproval"]),
        (("rules", 0, "facts"), ["consent"]),
        (("rules", 0, "facts", 0, "max_age_seconds"), 0),
        (("rules", 0, "facts", 0, "max_age_seconds"), 1.5),
        (("rules", 0, "waivable_facts"), ["other"]),
        (("rules", 0, "disclose_reason"), "false"),
        (("rules", 0, "effect"), "Allow"),
        (("tier_posture",), {"6": {}}),
        (("tier_posture",), {"03": {}}),
        (("tier_posture", "3", "requires_attested_workload"), "false"),
        (("tier_posture", "3", "obligations"), ["retain_as_record"]),
        (("thresholds", "injection_deny"), 1.01),
        (("thresholds", "injection_deny"), 0),
        (("thresholds", "injection_deny"), float("nan")),
        (("thresholds", "injection_deny"), "0.5"),
        (("thresholds", "injection_deny"), True),
        (("thresholds", "step_up_max_age_seconds"), 0),
    ],
)
def test_wrong_values_are_refused_with_their_place(path: tuple[Any, ...], value: Any) -> None:
    refuses(edited(GUARDRAIL, *path, value=value), "$")


@pytest.mark.parametrize("junk", [None, [], "x", 1, {1: 2}])
def test_something_that_is_not_a_pack_is_refused(junk: Any) -> None:
    with pytest.raises(ConfigurationError):
        load_pack(junk)


def test_json_that_says_two_things_is_refused(tmp_path: Path) -> None:
    """The standard parser would keep the last ``effect`` and say nothing."""
    path = tmp_path / "pack.json"
    rule = '{"id": "a", "effect": "deny", "effect": "allow", "capabilities": ["x"]}'
    path.write_text(json.dumps(DOMAIN).replace(json.dumps(DOMAIN["rules"][0]), rule))
    refuses(path, "appears twice")
    path.write_text(json.dumps(GUARDRAIL).replace("0.5", "NaN"))
    refuses(path, "NaN")
    path.write_text("{")
    refuses(path, "not valid JSON")
    refuses(tmp_path / "absent.json", "cannot be read")


def test_a_file_and_a_mapping_load_the_same(tmp_path: Path) -> None:
    path = tmp_path / "pack.json"
    path.write_text(json.dumps(GUARDRAIL))
    assert load_pack(path) == load_pack(str(path)) == load_pack(GUARDRAIL)


# -- what each kind of pack may say ------------------------------------------------


def test_a_guardrail_pack_cannot_allow_or_own() -> None:
    refuses(edited(GUARDRAIL, "rules", value=DOMAIN["rules"]), "a guardrail pack cannot allow")
    refuses(edited(GUARDRAIL, "owns_domains", value=["clinic"]), "owns no domain")


@pytest.mark.parametrize("key", ["tier_posture", "thresholds"])
def test_only_a_guardrail_pack_sets_tiers_and_thresholds(key: str) -> None:
    refuses(edited(DOMAIN, key, value={}), f"$.{key}", "guardrail pack")


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"capabilities": None}, "must name its capabilities"),
        ({"amount_over": "5"}, "cannot use amount_over"),
        ({"risk_tier_at_least": 1}, "cannot use amount_over or risk_tier_at_least"),
        ({"reason_code": "x"}, "belongs on a deny rule"),
        ({"disclose_reason": True}, "can refuse"),
        ({"effect": "require"}, "demands nothing"),
        ({"effect": "deny", "obligations": ["emit_enhanced_evidence"]}, "conditions only"),
        ({"effect": "deny", "min_auth_strength": "step_up"}, "conditions only"),
        ({"obligations": ["retain_as_record"]}, "needs a retention_class"),
        ({"facts": [{"name": "a"}, {"name": "a"}]}, "demanded twice"),
    ],
)
def test_rules_that_contradict_themselves_are_refused(
    changes: dict[str, Any], message: str
) -> None:
    merged = {**DOMAIN["rules"][0], **changes}
    rule = {key: value for key, value in merged.items() if value is not None}
    refuses(edited(DOMAIN, "rules", value=[rule]), "$.rules[0]", message)


def test_a_domain_pack_cannot_allow_in_a_domain_it_does_not_own() -> None:
    refuses(edited(DOMAIN, "rules", 0, "domains", value=["billing"]), "does not own")


def test_a_pack_built_in_python_meets_the_same_rules() -> None:
    with pytest.raises(ConfigurationError, match="cannot allow"):
        PolicyPack("p", "1", PackKind.GUARDRAIL, load_pack(DOMAIN).rules)
    with pytest.raises(ConfigurationError, match="wrong type"):
        Rule(id="r", effect="deny")  # type: ignore[arg-type]
    with pytest.raises(ConfigurationError, match="wrong type"):
        Rule(id="r", effect=RuleEffect.DENY, capabilities="act")  # type: ignore[arg-type]
    with pytest.raises(ConfigurationError, match="only compose"):
        PolicyPack("p", "1", PackKind.COMPOSED)
    with pytest.raises(ConfigurationError, match="retain_as_record"):
        TierPosture(obligations=frozenset({Obligation.RETAIN_AS_RECORD}))


def test_a_loaded_pack_cannot_be_changed() -> None:
    pack = load_pack(GUARDRAIL)
    with pytest.raises(TypeError):
        pack.tier_posture[RiskTier.R3_CUSTOMER_IMPACT] = TierPosture()  # type: ignore[index]
    mine = {RiskTier.R2_REVERSIBLE_WRITE: TierPosture(requires_attested_workload=True)}
    built = PolicyPack("p", "1", PackKind.GUARDRAIL, tier_posture=mine)
    mine.clear()
    assert built.posture_for(RiskTier.R2_REVERSIBLE_WRITE).requires_attested_workload


# -- compose --------------------------------------------------------------------------


def _tier(name: str, tier: RiskTier, duty: Obligation) -> PolicyPack:
    posture = {tier: TierPosture(frozenset({duty}))}
    return PolicyPack(name, "1", PackKind.GUARDRAIL, tier_posture=posture)


def test_a_control_declared_at_a_low_tier_survives_at_a_higher_one() -> None:
    """The 0.1 bug: R2 approval vanished at R3 because only the other pack named R3."""
    low = _tier("low", RiskTier.R2_REVERSIBLE_WRITE, Obligation.REQUIRE_HUMAN_APPROVAL)
    high = _tier("high", RiskTier.R3_CUSTOMER_IMPACT, Obligation.EMIT_ENHANCED_EVIDENCE)
    posture = compose(low, high).posture_for(RiskTier.R3_CUSTOMER_IMPACT)
    assert posture.obligations == {
        Obligation.REQUIRE_HUMAN_APPROVAL,
        Obligation.EMIT_ENHANCED_EVIDENCE,
    }


def test_a_higher_tier_inherits_within_one_pack() -> None:
    pack = load_pack(GUARDRAIL)
    assert pack.posture_for(RiskTier.R4_HIGH_CONSEQUENCE).min_auth_strength is AuthStrength.STEP_UP
    assert pack.posture_for(RiskTier.R2_REVERSIBLE_WRITE) == TierPosture()


def test_compose_takes_the_strictest_threshold() -> None:
    one = Thresholds(injection_deny=0.2, groundedness_floor=0.1)
    two = Thresholds(injection_deny=0.9, groundedness_floor=0.9)
    joined = compose(
        PolicyPack("a", "1", PackKind.GUARDRAIL, thresholds=one),
        PolicyPack("b", "1", PackKind.GUARDRAIL, thresholds=two),
    ).thresholds
    assert joined is not None
    assert (joined.injection_deny, joined.groundedness_floor) == (0.2, 0.9)


def test_compose_refuses_ambiguous_sets() -> None:
    base, clinic = load_pack(GUARDRAIL), load_pack(DOMAIN)
    rival = load_pack({**DOMAIN, "name": "rival", "rules": []})
    twin = load_pack({**DOMAIN, "name": "twin", "owns_domains": ["other"]})
    with pytest.raises(ConfigurationError, match="owned by both 'clinic' and 'rival'"):
        compose(base, clinic, rival)
    with pytest.raises(ConfigurationError, match="rule id 'read'"):
        compose(base, clinic, twin)
    with pytest.raises(ConfigurationError, match="share a name"):
        compose(base, base)
    with pytest.raises(ConfigurationError, match="guardrail"):
        compose(clinic)
    with pytest.raises(ConfigurationError, match="guardrail"):
        compose()
    with pytest.raises(ConfigurationError, match="original packs"):
        compose(base, compose(base, clinic))
    with pytest.raises(ConfigurationError, match=r"\$\.kind"):
        load_pack(compose(base, clinic).to_document())


def waiver_document() -> dict[str, str]:
    return {
        "id": "W-1", "capability": "read_chart", "owner": "Head of Care",
        "reason": "Checked against the chart", "until": datetime.now(UTC).date().isoformat(),
    }


@pytest.mark.parametrize(
    ("key", "value", "hint"),
    [
        ("owner", " ", "name a role"),
        ("owner", "care-team", "name a role"),
        ("owner", "care@example.org", "name a role"),
        ("reason", " ", "write why"),
        ("capability", "another", "name a capability this pack allows"),
        ("until", "9999-01-01", "at most 366 days"),
        ("until", "wrong", "expected a date"),
    ],
)
def test_no_person_rules(key: str, value: str, hint: str) -> None:
    waiver = {**waiver_document(), key: value}
    refuses({**DOMAIN, "no_person": [waiver]}, hint)


def test_an_empty_waiver_list_means_none() -> None:
    assert load_pack({**DOMAIN, "no_person": []}) == load_pack(DOMAIN)


@pytest.mark.parametrize(
    ("key", "hint"),
    [
        ("id", "invalid id: write a plain name"),
        ("capability", "invalid capability: write a plain name"),
        ("owner", "name a role such as Head of Care"),
        ("reason", "write why this needs no person"),
        ("until", "write until as a date at most 366 days from today"),
    ],
)
def test_a_missing_waiver_word_says_what_to_write(key: str, hint: str) -> None:
    waiver = waiver_document()
    del waiver[key]
    refuses({**DOMAIN, "no_person": [waiver]}, "$.no_person[0]", key, hint)


def test_a_waiver_may_end_in_366_days() -> None:
    latest = datetime.now(UTC).date() + timedelta(days=366)
    waiver = {**waiver_document(), "until": latest.isoformat()}
    assert load_pack({**DOMAIN, "no_person": [waiver]}).no_person[0].until == latest
    waiver["until"] = (latest + timedelta(days=1)).isoformat()
    refuses({**DOMAIN, "no_person": [waiver]}, "write until as a date at most 366 days")


def test_two_waivers_cannot_name_one_capability() -> None:
    one = waiver_document()
    two = {**one, "id": "W-2"}
    refuses({**DOMAIN, "no_person": [one, two]}, "repeated capability: use one waiver")


def test_only_one_waiver_per_capability_and_id() -> None:
    waiver = waiver_document()
    refuses({**GUARDRAIL, "no_person": [waiver]}, "put no_person in the domain pack")
    refuses({**DOMAIN, "no_person": [waiver, waiver]}, "use one waiver")
    document = {**DOMAIN, "no_person": [waiver]}
    pack = load_pack(document)
    assert load_pack(pack.to_document()) == pack
    assert pack.artifact_digest != load_pack(DOMAIN).artifact_digest
    assert compose(load_pack(GUARDRAIL), pack).no_person == pack.no_person


def test_system_text_never_takes_a_waiver() -> None:
    from causeway.contracts.risk import Touches
    from causeway.registry import INSIDE, ArgumentSpec, ArgumentType, CapabilityRegistry, Text
    from policy_kit import capability

    pack = load_pack({**DOMAIN, "no_person": [waiver_document()]})
    def declare(kind: Text) -> Any:
        return capability(
            RiskTier.R3_CUSTOMER_IMPACT, id="read_chart", touches=Touches.SYSTEM,
            destinations=INSIDE,
            arguments=(ArgumentSpec("words", ArgumentType.STRING, "Terms", text=kind,
                                    max_length=100),),
        )

    with pytest.raises(ConfigurationError, match=r"use Text\.FOR_A_PERSON"):
        declare(Text.SEARCH_WORDS)
    with pytest.raises(ConfigurationError, match="a person reads every call"):
        pack.validate_against(CapabilityRegistry([declare(Text.FOR_A_PERSON)]))


def test_a_waiver_must_say_every_word() -> None:
    from causeway.policy.pack import NoPerson

    with pytest.raises(ConfigurationError, match="write why"):
        NoPerson("W-1", "read_chart", "Registrar")
    with pytest.raises(ConfigurationError, match="write until"):
        NoPerson("W-1", "read_chart", "Registrar", "Staff checked the record")


def test_touch_conditions_are_typed_even_in_python() -> None:
    with pytest.raises(ConfigurationError, match="write touches=frozenset"):
        Rule("stop", RuleEffect.DENY, touches=frozenset({"right"}))  # type: ignore[arg-type]


def test_a_waiver_for_another_domain_fails_even_without_registry_validation() -> None:
    from causeway.contracts.risk import Touches
    from causeway.policy.pack import NoPerson
    from policy_kit import NOW, Case, allow, capability, domain, engine, guardrail

    waiver = NoPerson("w1", "act", "Director", "Staff checked the record", NOW.date())
    other = domain(allow(id="foreign"), name="other", owns_domains=frozenset({"lab"}),
                   no_person=(waiver,))
    built = engine(guardrail(), domain(allow()), other)

    with pytest.raises(ConfigurationError, match="put no_person in the pack that owns clinic"):
        Case(capability=capability(RiskTier(3), touches=Touches.RIGHT)).decide(built)


@pytest.mark.parametrize("reason", ["OK", "Checked by staff", "ok . . ."])
def test_waiver_words(reason: str) -> None:
    waiver = {**waiver_document(), "reason": reason}
    refuses({**DOMAIN, "no_person": [waiver]}, "write why", "at least four words")


def test_local_reason() -> None:
    from causeway.policy import NoPerson

    reason = "システムは担当者が確認済みの受領証だけを発行します。"
    waiver = NoPerson("W-7", "receipt.issue", "Head of Records", reason,
                      datetime.now(UTC).date() + timedelta(days=30))
    assert waiver.reason == reason
    assert replace(waiver, reason="確認済みの受領証だけ")
    for short in ("確認済みの受領証。", "Alreadyauthorized"):
        with pytest.raises(ConfigurationError, match=r"four words.*10 letters"):
            replace(waiver, reason=short)

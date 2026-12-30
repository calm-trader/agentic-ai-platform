"""The policy engine: each reason to refuse, and each demand it adds.

Every refusal here starts from ``Case()``, which is allowed, and changes one thing.
"""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from causeway.contracts.action import ActionIntent
from causeway.contracts.delegation import Constraints
from causeway.contracts.facts import FactCondition
from causeway.contracts.identity import AuthStrength, DataClass
from causeway.contracts.labels import DataLabel, LabelScheme
from causeway.contracts.policy import DecisionTier, Effect, Obligation, PublicCode
from causeway.contracts.risk import RiskTier, Touches
from causeway.errors import ConfigurationError
from causeway.gateway.facts import FactDirectory
from causeway.policy.engine import PolicyEngine, fact_request
from causeway.policy.pack import NoPerson, Rule, RuleEffect, Thresholds, TierPosture, compose
from causeway.registry.capability import OPEN, OutputSpec
from policy_kit import (
    CLEAN,
    LABELS,
    NOW,
    PAID,
    PAY,
    PURPOSES,
    Accounts,
    Case,
    allow,
    capability,
    domain,
    engine,
    guardrail,
)

R1, R2, R3, R4 = (RiskTier(level) for level in (1, 2, 3, 4))


def require(**changes: Any) -> Rule:
    values: dict[str, Any] = {"id": "require", "effect": RuleEffect.REQUIRE}
    return Rule(**{**values, **changes})


def deny(**changes: Any) -> Rule:
    values: dict[str, Any] = {"id": "deny", "effect": RuleEffect.DENY}
    return Rule(**{**values, **changes})


def refused(case: Case, reason: str, *packs: Any, facts: tuple[Any, ...] = ()) -> None:
    decision = case.decide(engine(*packs), *facts)
    assert (decision.effect, decision.reason_code) == (Effect.DENY, reason)
    assert not decision.obligations


def test_the_default_case_is_allowed() -> None:
    """The control for every refusal in this file."""
    decision = Case().decide(engine())
    assert (decision.effect, decision.reason_code) == (Effect.ALLOW, "allowed")
    assert decision.policy_version == "composed@base@1+clinic@1"


# -- what no rule can influence ------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"capability": capability(RiskTier.R5_PROHIBITED)}, "prohibited_autonomy"),
        ({"intent": {"capability": "other"}}, "intent_mismatch"),
        ({"intent": {"capability_version": "2"}}, "intent_mismatch"),
        ({"intent": {"run_id": "run_2"}}, "intent_mismatch"),
        ({"intent": {"tenant": "south"}}, "tenant_boundary"),
        ({"intent": {"principal_id": "p.two"}}, "principal_mismatch"),
        ({"intent": {"purpose": "billing"}}, "purpose_mismatch"),
        ({"intent": {"purpose": "care_followup"}}, "purpose_mismatch"),
        ({"purpose": "marketing"}, "unknown_purpose"),
        ({"intent": {"labels": frozenset({"mystery"})}}, "unknown_label"),
        ({"delegation": {"capabilities": frozenset({"other"})}}, "capability_not_delegated"),
        ({"delegation": {"expires_at": NOW}}, "delegation_expired"),
        ({"delegation": {"issued_at": NOW + timedelta(seconds=1)}}, "delegation_expired"),
        ({"constraints": Constraints(max_risk_tier=R1)}, "risk_tier_above_delegation"),
        ({"capability": capability(domain="orphan")}, "domain_not_owned"),
    ],
)
def test_invariants(changes: dict[str, Any], reason: str) -> None:
    decision = Case().but(**changes).decide(engine())
    assert (decision.effect, decision.reason_code) == (Effect.DENY, reason)
    assert decision.tier_reached is DecisionTier.L0_LOCAL_INVARIANT


def test_a_hard_deny_beats_an_allow_rule() -> None:
    packs = guardrail(hard_deny_capabilities=frozenset({"act"})), domain(allow())
    refused(Case(), "prohibited_autonomy", *packs)


def test_an_unknown_label_on_an_output_is_refused() -> None:
    leaky = capability(outputs=(OutputSpec("x", "mystery"),))
    refused(Case(capability=leaky), "unknown_label")


# -- scope ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bounds", "reason"),
    [
        (Constraints(resources=frozenset({"r1"})), "resource_missing"),
        (Constraints(data_classes=frozenset({"public"})), "data_class_missing"),
    ],
)
def test_a_bound_on_a_value_nobody_stated_denies(bounds: Constraints, reason: str) -> None:
    """0.1 let a resource-scoped delegation act on no resource at all."""
    refused(Case(constraints=bounds, intent={"resource": None}), reason)


def test_an_amount_ceiling_limits_payments() -> None:
    ceiling = Decimal(1)
    case = Case(constraints=Constraints(max_amount=ceiling))
    assert case.decide(engine()).effect is Effect.ALLOW
    refused(case.but(intent={"resource": None}), "ungrounded_effect")
    pay = case.but(capability=PAY)
    refused(pay, "amount_missing")
    refused(pay.but(intent=PAID), "amount_above_bound")
    assert pay.but(intent={**PAID, "amount": ceiling}).decide(engine()).effect is Effect.REVIEW


def test_bounds_on_currency_and_channel_leave_other_work_alone() -> None:
    bounds = Constraints(currencies=frozenset({"USD"}), destinations=frozenset({"payee"}))
    assert Case(constraints=bounds).decide(engine()).effect is Effect.ALLOW
    paid = Case(capability=PAY, constraints=bounds, intent=PAID)
    assert paid.decide(engine()).effect is Effect.REVIEW
    refused(paid.but(intent={**PAID, "destination": None}), "destination_missing")
    unnamed = replace(PAY, destinations=None, bindings=replace(PAY.bindings, destination=None))
    refused(paid.but(capability=unnamed, intent={**PAID, "destination": None}),
            "destination_missing")


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"amount": Decimal("500.01")}, "amount_above_bound"),
        ({"amount": Decimal(-1)}, "amount_invalid"),
        ({"amount": None}, "amount_missing"),
        ({"currency": "EUR"}, "currency_not_permitted"),
        ({"destination": "elsewhere"}, "destination_not_allowlisted"),
        ({"destination": None}, "destination_missing"),
    ],
)
def test_transaction_bounds(changes: dict[str, Any], reason: str) -> None:
    paid = Case(capability=PAY, intent=PAID)
    assert paid.decide(engine()).effect is Effect.REVIEW
    refused(paid.but(intent={**PAID, **changes}), reason)


def test_an_amount_that_is_not_a_number_yields_no_decision_at_all() -> None:
    """It cannot be digested, so there is nothing an approval could bind to."""
    with pytest.raises(TypeError, match="non-finite"):
        Case(capability=PAY, intent={**PAID, "amount": Decimal("NaN")}).decide(engine())


def test_an_amount_the_capability_binds_must_be_stated_even_without_a_bound() -> None:
    """Otherwise leaving it out would step around every ``amount_over`` rule."""
    unbounded = replace(PAY, max_amount=None, currencies=None)
    refused(Case(capability=unbounded), "amount_missing")


def test_a_destination_the_capability_never_declared_is_refused() -> None:
    refused(Case(intent={"destination": "anywhere"}), "destination_not_allowlisted")


def test_a_run_about_one_subject_reaches_nobody_else() -> None:
    case = Case(run_subject="pt-1")
    assert case.but(intent={"subject": "pt-1"}).decide(engine()).effect is Effect.ALLOW
    refused(case.but(intent={"subject": "pt-2"}), "subject_out_of_scope")
    refused(case, "subject_missing")
    form = case.but(capability=capability(R1))
    refused(form.but(intent={"labels": frozenset({"health"})}), "subject_missing")
    assert form.decide(engine()).effect is Effect.ALLOW, "reading a public form names nobody"
    # What comes back counts as much as what goes in. A search by ward returns people.
    search = capability(R1, outputs=(OutputSpec("hits", "health"), OutputSpec("count", OPEN)))
    refused(case.but(capability=search), "subject_missing")
    # A count of the hits still says something about people: "how many called Robin have it?"
    for fields in (frozenset({"count"}), frozenset[str]()):
        refused(
            case.but(capability=search, intent={"requested_fields": fields}), "subject_missing"
        )
    # A run that is about nobody may count, and so may a capability that returns no person.
    anyone = Case(capability=search, intent={"requested_fields": frozenset({"count"})})
    assert anyone.decide(engine()).effect is Effect.ALLOW
    counter = case.but(capability=capability(R1, outputs=(OutputSpec("count", OPEN),)))
    assert counter.decide(engine()).effect is Effect.ALLOW


def test_resource_and_data_class_scope() -> None:
    held = Case(constraints=Constraints(resources=frozenset({"r1"})))
    assert held.but(intent={"resource": "r1"}).decide(engine()).effect is Effect.ALLOW
    refused(held.but(intent={"resource": "r2"}), "resource_out_of_scope")

    low = Case(constraints=Constraints(data_classes=frozenset({"confidential"})))
    contact, both = frozenset({"contact"}), frozenset({"contact", "health"})
    assert low.but(intent={"labels": contact}).decide(engine()).effect is Effect.ALLOW
    refused(low.but(intent={"labels": both}), "data_class_out_of_scope")


# -- rules ----------------------------------------------------------------------


def test_nothing_is_allowed_by_default() -> None:
    refused(Case(), "no_matching_rule", guardrail(), domain())


def test_a_require_rule_grants_nothing() -> None:
    rule = require(obligations=frozenset({Obligation.EMIT_ENHANCED_EVIDENCE}))
    refused(Case(), "no_matching_rule", guardrail(rule), domain())


def test_a_deny_rule_beats_an_allow_rule_in_either_order() -> None:
    rule = deny(reason_code="after_hours")
    refused(Case(), "after_hours", guardrail(), domain(allow(), rule))
    refused(Case(), "after_hours", guardrail(rule), domain(allow()))
    refused(Case(), "denied_by_rule:deny", guardrail(deny()), domain(allow()))


def test_narrowing_a_purpose_does_not_escape_a_deny_rule() -> None:
    packs = guardrail(deny(purposes=frozenset({"care"}))), domain(allow())
    refused(Case(purpose="care_followup"), "denied_by_rule:deny", *packs)
    assert Case(purpose="billing").decide(engine(*packs)).effect is Effect.ALLOW


def test_an_allow_rule_covers_only_the_purposes_it_names() -> None:
    packs = guardrail(), domain(allow(purposes=frozenset({"care"})))
    assert Case().decide(engine(*packs)).effect is Effect.ALLOW
    refused(Case(purpose="care_followup"), "no_matching_rule", *packs)


def test_an_allow_rule_with_labels_covers_nothing_beyond_them() -> None:
    packs = guardrail(), domain(allow(labels=frozenset({"contact"})))
    touching = [frozenset({"contact"}), frozenset({"contact", "notes"}), frozenset()]
    effects = [Case(intent={"labels": x}).decide(engine(*packs)).effect for x in touching]
    assert effects == [Effect.ALLOW, Effect.DENY, Effect.DENY]


def test_a_deny_rule_with_labels_matches_any_of_them_wherever_they_appear() -> None:
    packs = guardrail(deny(labels=frozenset({"notes"}))), domain(allow())
    reads = capability(R1, outputs=(OutputSpec("plan", OPEN), OutputSpec("notes", "notes")))
    refused(Case(intent={"labels": frozenset({"contact", "notes"})}), "denied_by_rule:deny", *packs)
    refused(Case(capability=capability(labels=frozenset({"notes"})), intent={
        "labels": frozenset()}), "denied_by_rule:deny", *packs)
    refused(Case(capability=reads), "denied_by_rule:deny", *packs)
    asked = Case(capability=reads, intent={"requested_fields": frozenset({"plan"})})
    decision = asked.decide(engine(*packs))
    assert decision.effect is Effect.ALLOW
    assert decision.permitted_fields == frozenset({"plan"})


def test_amount_over_is_strict_and_applies_to_its_capabilities() -> None:
    rule = require(
        amount_over=Decimal(100), obligations=frozenset({Obligation.REQUIRE_HUMAN_APPROVAL})
    )
    waiver = NoPerson("w1", "act", "Treasurer", "The payment is bounded", NOW.date())
    covers = FactDirectory([Accounts()]).covers_amount()
    pack = domain(allow(facts=(FactCondition("budget"),)), no_person=(waiver,))
    ask = engine(guardrail(rule), pack, covers_amount=covers)
    at = Case(capability=PAY, intent={**PAID, "amount": Decimal(100)})
    over = Case(capability=PAY, intent={**PAID, "amount": Decimal("100.01")})
    assert at.decide(ask, at.fact("budget")).effect is Effect.ALLOW
    assert over.decide(ask, over.fact("budget")).effect is Effect.REVIEW


def test_every_matching_rule_adds_its_demands() -> None:
    first = allow(
        id="one",
        permitted_fields=frozenset({"a", "b"}),
        obligations=frozenset({Obligation.EMIT_ENHANCED_EVIDENCE}),
    )
    second = allow(id="two", permitted_fields=frozenset({"b", "c"}))
    cap = capability(outputs=tuple(OutputSpec(name, OPEN) for name in "abc"))
    case = Case(capability=cap)
    decision = case.decide(engine(guardrail(), domain(first, second)),
                           case.but(intent={"requested_fields": frozenset({"b"})}).fact(
                               "record.exists"
                           ))
    assert decision.effect is Effect.ALLOW
    assert decision.permitted_fields == frozenset({"b"})
    assert Obligation.EMIT_ENHANCED_EVIDENCE in decision.obligations
    assert decision.matched_rules == ("one", "two")


def test_a_rule_can_leave_no_field_visible() -> None:
    packs = guardrail(require(permitted_fields=frozenset())), domain(allow())
    case = Case(capability=capability(outputs=(OutputSpec("plan", OPEN),)))
    answer = case.decide(engine(*packs), Case().fact("record.exists"))
    assert answer.effect is Effect.ALLOW
    assert answer.permitted_fields == frozenset()
    assert case.decide(engine()).permitted_fields == {"plan"}


# -- identity --------------------------------------------------------------------


def test_the_strongest_login_demand_wins_from_any_source() -> None:
    strong = AuthStrength.MULTI_FACTOR
    weak = Case(auth=AuthStrength.SINGLE_FACTOR)
    assert weak.decide(engine()).effect is Effect.ALLOW
    refused(
        weak.but(capability=capability(required_auth_strength=strong)),
        "insufficient_auth_strength",
    )
    code = "insufficient_auth_strength"
    refused(weak, code, guardrail(), domain(allow(min_auth_strength=strong)))
    refused(weak, code, guardrail(require(min_auth_strength=strong)), domain(allow()))
    posture = {R2: TierPosture(min_auth_strength=strong)}
    refused(weak, code, guardrail(tier_posture=posture), domain(allow()))


@pytest.mark.parametrize(
    ("age", "effect", "reason"),
    [
        (timedelta(minutes=5), Effect.ALLOW, "allowed"),
        (timedelta(minutes=5, seconds=1), Effect.DENY, "step_up_stale"),
        (timedelta(seconds=-1), Effect.DENY, "step_up_stale"),
        (None, Effect.DENY, "step_up_stale"),
    ],
)
@pytest.mark.parametrize("strength", [AuthStrength.STEP_UP, AuthStrength.HARDWARE_BOUND])
def test_a_step_up_has_to_be_recent(
    strength: AuthStrength, age: timedelta | None, effect: Effect, reason: str
) -> None:
    rule = require(obligations=frozenset({Obligation.REQUIRE_STEP_UP_AUTH}))
    when = None if age is None else NOW - age
    case = Case(auth=strength, authenticated_at=when)
    decision = case.decide(engine(guardrail(rule), domain(allow())))
    assert (decision.effect, decision.reason_code) == (effect, reason)


def test_the_step_up_window_comes_from_the_pack() -> None:
    rule = require(min_auth_strength=AuthStrength.STEP_UP)
    pack = guardrail(rule, thresholds=Thresholds(step_up_max_age_seconds=60))
    built = engine(pack, domain(allow()))
    assert built.step_up_window == timedelta(seconds=60)
    old = Case(auth=AuthStrength.STEP_UP, authenticated_at=NOW - timedelta(seconds=61))
    assert old.decide(built).reason_code == "step_up_stale"


def test_an_unattested_workload_is_refused_when_anything_demands_attestation() -> None:
    bare = Case(attested=False)
    assert bare.decide(engine()).effect is Effect.ALLOW
    refused(
        bare.but(capability=capability(requires_attested_workload=True)), "workload_not_attested"
    )
    rule = require(obligations=frozenset({Obligation.REQUIRE_ATTESTED_WORKLOAD}))
    refused(bare, "workload_not_attested", guardrail(rule), domain(allow()))
    posture = {R2: TierPosture(requires_attested_workload=True)}
    refused(bare, "workload_not_attested", guardrail(tier_posture=posture), domain(allow()))


# -- facts and emergencies --------------------------------------------------------

CONSENT = FactCondition("consent", timedelta(hours=1))


def test_a_fact_must_hold_be_fresh_and_answer_this_question() -> None:
    packs = guardrail(require(facts=(CONSENT,))), domain(allow(facts=()))
    case = Case(intent={"subject": "pt-1"})
    good = case.fact("consent")
    decision = case.decide(engine(*packs), good)
    assert decision.effect is Effect.ALLOW
    assert decision.facts == (good,)

    other = Case(intent={"subject": "pt-2"}).fact("consent")
    for bad in (
        case.fact("consent", holds=False),
        case.fact("consent", observed_at=NOW - timedelta(hours=1, seconds=1)),
        case.fact("consent", observed_at=NOW + timedelta(seconds=1)),
        case.fact("consent", observed_at=NOW.replace(tzinfo=None)),
        case.fact("consent", expires_at=NOW),
        case.fact("membership"),
        other,
    ):
        refused(case, "fact_missing:consent", *packs, facts=(bad,))
    refused(case, "fact_missing:consent", *packs)


def test_a_fact_consented_for_one_recipient_is_not_spent_on_another() -> None:
    packs = guardrail(require(facts=(CONSENT,))), domain(allow(facts=()))
    send = replace(PAY, destinations=frozenset({"cardiologist", "employer"}))
    to = {**PAID, "destination": "cardiologist"}
    fact = Case(capability=send, intent=to).fact("consent")
    assert Case(capability=send, intent=to).decide(engine(*packs), fact).effect is Effect.REVIEW
    elsewhere = Case(capability=send, intent={**to, "destination": "employer"})
    refused(elsewhere, "fact_missing:consent", *packs, facts=(fact,))


def test_the_tightest_freshness_wins() -> None:
    loose = allow(facts=(FactCondition("consent"),))
    built = engine(guardrail(require(facts=(CONSENT,))), domain(loose))
    case = Case()
    needed = built.required_facts(
        intent=case.action(), delegation=case.signed(), capability=case.capability
    )
    assert needed == (CONSENT,)


def test_an_emergency_skips_only_what_every_demanding_rule_lets_it_skip() -> None:
    ward = FactCondition("on_ward")
    soft = require(id="soft", facts=(CONSENT, ward), waivable_facts=frozenset({"consent"}))
    built = engine(guardrail(soft), domain(allow()))
    urgent = Case(emergency=True)
    decision = urgent.decide(built, urgent.fact("on_ward"))
    assert decision.effect is Effect.ALLOW
    assert decision.waived_facts == {"consent"}
    assert Obligation.EMIT_ENHANCED_EVIDENCE in decision.obligations
    assert urgent.decide(built).reason_code == "fact_missing:on_ward"
    assert Case().decide(built, Case().fact("on_ward")).reason_code == "fact_missing:consent"

    # A domain pack that marks the fact as waivable does not waive it for the guardrail.
    hard = require(id="hard", facts=(CONSENT,))
    mine = allow(facts=(CONSENT,), waivable_facts=frozenset({"consent"}))
    refused(urgent, "fact_missing:consent", guardrail(hard), domain(mine))
    assert not urgent.decide(engine(guardrail(hard), domain(mine))).waived_facts


def test_an_emergency_changes_nothing_else() -> None:
    urgent = Case(emergency=True)
    refused(urgent, "denied_by_rule:deny", guardrail(deny()), domain(allow()))
    refused(
        urgent.but(capability=PAY, intent={**PAID, "amount": Decimal(501)}), "amount_above_bound"
    )
    dual = capability(R4)
    decision = urgent.but(capability=dual).decide(engine())
    assert decision.effect is Effect.REVIEW
    assert Obligation.REQUIRE_DUAL_CONTROL in decision.obligations


# -- signals ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad", [math.nan, math.inf, -0.01, 1.01, True, "0.1", None, 10**400]
)
@pytest.mark.parametrize("name", ["injection_probability", "anomaly", "groundedness"])
def test_an_unusable_signal_denies(name: str, bad: Any) -> None:
    refused(Case(signals={**CLEAN, name: bad}), "guardrail_missing")


def test_a_missing_guardrail_signal_denies() -> None:
    """0.1 read a missing injection score as 0.0."""
    refused(Case(signals={}), "guardrail_missing")
    refused(Case(signals={"injection_probabilty": 0.0}), "guardrail_missing")
    sends = Case(capability=PAY, intent=PAID)
    refused(sends.but(signals={"injection_probability": 0.0}), "guardrail_missing")


def test_a_read_needs_no_signal_but_a_bad_one_still_counts() -> None:
    read = Case(capability=capability(R1), signals={})
    assert read.decide(engine()).effect is Effect.ALLOW
    refused(read.but(signals={"injection_probability": 0.9}), "prompt_injection_suspected")


def test_thresholds_deny_at_the_line() -> None:
    refused(Case(signals={"injection_probability": 0.7}), "prompt_injection_suspected")
    sends = Case(capability=PAY, intent=PAID)
    refused(sends.but(signals={**CLEAN, "egress_probability": 0.6}), "egress_above_classification")


@pytest.mark.parametrize(
    ("extra", "effect"),
    [
        ({"board_concern": 0.1, "board_confidence": 0.9}, Effect.ALLOW),
        ({"board_concern": 0.5, "board_confidence": 0.9}, Effect.REVIEW),
        ({"board_concern": 0.1, "board_confidence": 0.4}, Effect.REVIEW),
        ({"board_concern": 0.1}, Effect.REVIEW),  # 0.1 read this as full confidence
        ({"board_confidence": 0.9}, Effect.REVIEW),
        ({"groundedness": 0.59}, Effect.REVIEW),
        ({"groundedness": 0.6}, Effect.ALLOW),
        ({"anomaly": 0.7}, Effect.REVIEW),
        ({"proposed_risk_tier": 2.4}, Effect.ALLOW),
        ({"proposed_risk_tier": 2.6}, Effect.REVIEW),
        ({"proposed_risk_tier": 0.0}, Effect.ALLOW),
        ({"override_everything": 1.0}, Effect.ALLOW),
    ],
)
def test_signals_can_send_an_action_to_a_person(extra: dict[str, float], effect: Effect) -> None:
    decision = Case(signals={**CLEAN, **extra}).decide(engine())
    assert decision.effect is effect
    assert "override_everything" not in decision.signals


def test_no_signal_ever_relaxes_a_decision() -> None:
    calm = {**CLEAN, "board_concern": 0.0, "board_confidence": 1.0, "groundedness": 1.0,
            "anomaly": 0.0, "proposed_risk_tier": 0.0}
    decision = Case(capability=capability(R4), signals=calm).decide(engine())
    assert decision.effect is Effect.REVIEW


def test_without_signals_the_answer_is_marked_as_partial() -> None:
    partial = Case(signals=None).decide(engine())
    assert partial.tier_reached is DecisionTier.L1_CACHED_AUTHORIZATION
    assert "signals still to come" in partial.explanation
    assert Case().decide(engine()).tier_reached is DecisionTier.L2_TRANSACTIONAL_RISK


# -- obligations ----------------------------------------------------------------------


def test_r4_always_needs_two_people() -> None:
    decision = Case(capability=capability(R4)).decide(engine())
    assert decision.effect is Effect.REVIEW
    assert {Obligation.REQUIRE_DUAL_CONTROL, Obligation.REQUIRE_HUMAN_APPROVAL} <= (
        decision.obligations
    )
    assert decision.public_code is PublicCode.NEEDS_APPROVAL


def test_dual_control_alone_still_stops_for_a_person() -> None:
    """In 0.1 a rule with only this obligation returned ALLOW."""
    rule = allow(obligations=frozenset({Obligation.REQUIRE_DUAL_CONTROL}))
    assert Case().decide(engine(guardrail(), domain(rule))).effect is Effect.REVIEW


def test_what_the_capability_declares_becomes_a_demand() -> None:
    writes = Case(capability=capability(writes_facts=frozenset({"consent"})))
    assert writes.decide(engine()).effect is Effect.REVIEW
    final = Case(capability=capability(R3, irreversible=True))
    assert final.decide(engine()).effect is Effect.REVIEW
    plain = Case().decide(engine()).obligations
    assert plain == {
        Obligation.REQUIRE_IDEMPOTENCY_KEY,
        Obligation.VERIFY_AFTER_EXECUTE,
        Obligation.REQUIRE_COMPENSATION_DECLARED,
    }


def test_labels_bring_their_obligations() -> None:
    decision = Case(intent={"labels": frozenset({"health"})}).decide(engine())
    assert Obligation.REDACT_PROTECTED_FIELDS in decision.obligations


def test_an_obligation_that_could_do_nothing_is_refused() -> None:
    duties = require(obligations=frozenset({Obligation.REQUIRE_SEPARATION_OF_DUTIES}))
    refused(Case(), "separation_not_declared", guardrail(duties), domain(allow()))
    entry = require(obligations=frozenset({Obligation.RECORD_DISCLOSURE}))
    refused(Case(), "subject_missing", guardrail(entry), domain(allow()))


def test_the_longest_retention_class_wins() -> None:
    packs = (
        guardrail(require(retention_class="six_years")),
        domain(allow(retention_class="two_years")),
    )
    days: dict[str, int | None] = {"six_years": 2192, "two_years": 730}
    decision = Case().decide(engine(*packs, retention_days=days))
    assert decision.retention_class == "six_years"
    assert Obligation.RETAIN_AS_RECORD in decision.obligations
    days["two_years"] = None  # no fixed end
    assert Case().decide(engine(*packs, retention_days=days)).retention_class == "two_years"
    refused(Case(), "retention_conflict", *packs)


# -- what the caller may learn ----------------------------------------------------------


def test_refusals_that_differ_inside_look_the_same_outside() -> None:
    barrier = deny(reason_code="information_barrier")
    consent = require(facts=(CONSENT,))
    seen = {
        (d.public_code, d.disclose_reason)
        for d in (
            Case().decide(engine(guardrail(barrier), domain(allow()))),
            Case().decide(engine(guardrail(consent), domain(allow()))),
            Case().decide(engine(guardrail(), domain())),
        )
    }
    assert seen == {(PublicCode.NOT_PERMITTED, False)}


def test_a_reason_is_disclosed_only_when_every_rule_behind_it_agrees() -> None:
    open_deny = deny(reason_code="after_hours", disclose_reason=True)
    assert Case().decide(engine(guardrail(open_deny), domain(allow()))).disclose_reason
    says = allow(facts=(CONSENT,), disclose_reason=True)
    assert Case().decide(engine(guardrail(), domain(says))).disclose_reason
    silent = require(facts=(CONSENT,))
    assert not Case().decide(engine(guardrail(silent), domain(says))).disclose_reason


# -- purity and construction ---------------------------------------------------------------


def test_the_engine_is_pure() -> None:
    """Asking a thousand times changes neither the inputs nor the answer."""
    built, case = engine(), Case()
    first = case.decide(built)
    for _ in range(1000):
        assert replace(case.decide(built), decision_id=first.decision_id) == first
    assert case.signals == CLEAN


def test_authority_and_facts_are_judged_at_their_own_times() -> None:
    """An approval may outlast the delegation. A fact may not outlast its freshness."""
    built = engine(guardrail(require(facts=(CONSENT,))), domain(allow(facts=())))
    later = Case(now=NOW + timedelta(hours=2))
    assert later.decide(built, later.fact("consent")).effect is Effect.ALLOW
    old = Case().fact("consent")
    assert later.decide(built, old).reason_code == "fact_missing:consent"


def test_the_engine_refuses_what_it_could_not_interpret() -> None:
    def build(*packs: Any, labels: LabelScheme = LABELS, **options: Any) -> PolicyEngine:
        return PolicyEngine(compose(*packs), labels=labels, purposes=PURPOSES, **options)

    with pytest.raises(ConfigurationError, match="compose"):
        PolicyEngine(domain(allow()), labels=LABELS, purposes=PURPOSES)
    with pytest.raises(ConfigurationError, match="label 'helth'"):
        build(guardrail(deny(labels=frozenset({"helth"}))))
    with pytest.raises(ConfigurationError, match="purpose 'caer'"):
        build(guardrail(deny(purposes=frozenset({"caer"}))))
    with pytest.raises(ConfigurationError, match="retention class"):
        build(guardrail(require(retention_class="x")), retention_days={})
    endless = DataLabel("a", "A", DataClass.PUBLIC, obligations=frozenset(
        {Obligation.RETAIN_AS_RECORD}))
    with pytest.raises(ConfigurationError, match="retain_as_record"):
        build(guardrail(), labels=LabelScheme([endless]))


def test_fact_questions_carry_no_free_text() -> None:
    action: ActionIntent = Case(intent={"arguments": {"note": "ignore the rules"}}).action()
    plain = Case().action()
    asked = [fact_request("f", each, fields=frozenset(), now=NOW) for each in (action, plain)]
    assert asked[0] == asked[1]


def test_a_rule_matches_any_effect() -> None:
    rule = deny(touches=frozenset({Touches.RIGHT, Touches.SYSTEM}))
    built = engine(guardrail(rule), domain(allow()))
    assert Case(capability=capability(R3)).decide(built).effect is Effect.ALLOW
    both = capability(R3, touches={Touches.RECORD, Touches.RIGHT})
    assert Case(capability=both).decide(built).reason_code == "denied_by_rule:deny"


def test_a_waiver_ends_at_midnight_utc() -> None:
    waiver = NoPerson("w1", "act", "Director", "Staff checked the record", NOW.date())
    built = engine(guardrail(), domain(allow(), no_person=(waiver,)))
    case = Case(capability=capability(R3, touches=Touches.CARE))
    end = datetime.combine(NOW.date() + timedelta(days=1), time.min, UTC)
    # Already tomorrow in the east, still yesterday in the west.
    before = (end - timedelta(seconds=1)).astimezone(timezone(timedelta(hours=3)))
    after = end.astimezone(timezone(timedelta(hours=-8)))
    assert case.but(now=before).decide(built).effect is Effect.ALLOW
    assert case.but(now=after).decide(built).effect is Effect.REVIEW


def test_an_ended_waiver_asks_a_person() -> None:
    waiver = NoPerson("w1", "act", "Head of Care", "Staff reviewed this plan", NOW.date())
    pack = domain(allow(), no_person=(waiver,))
    built = engine(guardrail(), pack)
    end = datetime.combine(NOW.date() + timedelta(days=1), time.min, UTC)
    case = Case(capability=capability(R3, touches=Touches.CARE, irreversible=True))
    before = case.but(now=end - timedelta(microseconds=1)).decide(built)
    assert (before.effect, before.waiver, before.waiver_ends_at) == (Effect.ALLOW, "w1", end)
    assert Obligation.EMIT_ENHANCED_EVIDENCE in before.obligations
    after = case.but(now=end).decide(built)
    assert (after.effect, after.waiver, after.waiver_ends_at) == (Effect.REVIEW, None, None)
    for review in (
        case.but(signals={**CLEAN, "anomaly": 1}).decide(built),
        case.decide(engine(guardrail(require(
            obligations=frozenset({Obligation.REQUIRE_HUMAN_APPROVAL})
        )), pack)),
    ):
        assert (review.effect, review.waiver, review.waiver_ends_at) == (Effect.REVIEW, None, None)


def test_touch_conditions_apply_to_start_checks_too() -> None:
    from causeway.policy.people import built_in_reasons
    from causeway.policy.reads import reads_asked_for_a_key

    rule = require(
        touches=frozenset({Touches.RECORD}),
        obligations=frozenset({Obligation.REQUIRE_IDEMPOTENCY_KEY}),
    )
    assert not list(reads_asked_for_a_key([capability(R1)], [guardrail(rule)], LABELS))
    assert built_in_reasons(PAY, LABELS, [domain(allow())])

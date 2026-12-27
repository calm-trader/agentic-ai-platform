"""Only a decision with a person or evidence specific to the action may change things."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from causeway.contracts.facts import FactCondition
from causeway.contracts.policy import Effect, Obligation, PublicCode
from causeway.contracts.risk import RiskTier, Touches
from causeway.errors import ConfigurationError
from causeway.gateway.facts import FactDirectory
from causeway.policy import NoPerson, Rule, RuleEffect, TierPosture, ungrounded
from causeway.registry.capability import ArgumentBindings
from policy_kit import (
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

BARE = allow(facts=())
KNOWN = FactCondition("record.exists")
CHECK = Rule("check", RuleEffect.REQUIRE, facts=(KNOWN,))


def test_a_bare_allow_does_not_start() -> None:
    packs = (guardrail(), domain(BARE))
    problems = ungrounded([capability()], packs, LABELS, general=frozenset())
    assert problems == [
        "act can change something on the agent's word alone under rule 'allow-act': "
        'name a fact your records can answer ("facts": [{"name": ...}]) or ask a person '
        '("obligations": ["require_human_approval"])'
    ]
    case = Case()
    decision = case.decide(engine(*packs), case.fact("not_requested"))
    assert decision.reason_code == "ungrounded_effect"
    assert decision.public_code is PublicCode.NOT_PERMITTED
    assert decision.explanation == problems[0]
    assert Case(emergency=True).decide(engine(*packs)).effect is Effect.ALLOW


def test_a_fact_from_a_separate_require_rule_counts() -> None:
    packs = (guardrail(CHECK), domain(BARE))
    assert not ungrounded([capability()], packs, LABELS, general=frozenset())
    assert Case().decide(engine(*packs)).effect is Effect.ALLOW
    assert ungrounded([capability()], packs, LABELS, general=frozenset({KNOWN.name}))
    built = engine(*packs, general_facts=frozenset({KNOWN.name}))
    assert Case().decide(built).reason_code == "ungrounded_effect"


def test_a_parent_purpose_can_require_the_fact() -> None:
    care = replace(CHECK, purposes=frozenset({"care"}))
    followup = replace(BARE, purposes=frozenset({"care_followup"}))
    packs = guardrail(care), domain(followup)
    assert Case(purpose="care_followup").decide(engine(*packs)).effect is Effect.ALLOW
    assert ungrounded([capability()], packs, LABELS, general=frozenset())
    assert not ungrounded([capability()], packs, LABELS, general=frozenset(), purposes=PURPOSES)
    # Another allowed purpose still needs its own fact.
    both = replace(followup, purposes=followup.purposes | {"billing"})
    packs = guardrail(care), domain(both)
    assert ungrounded([capability()], packs, LABELS, general=frozenset(), purposes=PURPOSES)


def test_an_open_allow_checks_every_purpose() -> None:
    care = replace(CHECK, purposes=frozenset({"care"}))
    all_purposes = replace(CHECK, purposes=frozenset({"care", "billing"}))
    for rule in (care, all_purposes):
        packs = guardrail(rule), domain(BARE)
        assert ungrounded([capability()], packs, LABELS, general=frozenset())
        gaps = ungrounded([capability()], packs, LABELS, general=frozenset(), purposes=PURPOSES)
        assert bool(gaps) == (rule is care)


def test_the_person_can_come_from_the_tier_or_another_allow() -> None:
    asks = frozenset({Obligation.REQUIRE_DUAL_CONTROL})
    for packs in (
        (guardrail(tier_posture={RiskTier(1): TierPosture(asks)}), domain(BARE)),
        (guardrail(), domain(BARE, allow(id="also", facts=(), obligations=asks))),
    ):
        assert not ungrounded([capability()], packs, LABELS, general=frozenset())
        assert Case().decide(engine(*packs)).effect is Effect.REVIEW


def test_an_unmatched_demand_counts_for_nothing() -> None:
    for condition in (
        {"amount_over": Decimal(0)}, {"principal_roles": frozenset({"lead"})},
        {"purposes": frozenset({"billing"})}, {"labels": frozenset({"health"})},
        {"touches": frozenset({Touches.RIGHT})},
    ):
        packs = (guardrail(replace(CHECK, **condition)), domain(BARE))
        assert ungrounded([capability()], packs, LABELS, general=frozenset())
        assert Case().decide(engine(*packs)).reason_code == "ungrounded_effect"
    billing = frozenset({"billing"})
    packs = (guardrail(replace(CHECK, purposes=billing)), domain(replace(BARE, purposes=billing)))
    assert not ungrounded([capability()], packs, LABELS, general=frozenset())


def test_a_compiled_statement_is_grounded_but_a_name_is_not() -> None:
    statement = capability(
        RiskTier(3), id="ready", irreversible=True, arguments=(), bindings=ArgumentBindings()
    )
    packs = (guardrail(), domain(replace(BARE, capabilities=frozenset({statement.id}))))
    assert Case(capability=statement).decide(engine(*packs)).effect is Effect.REVIEW
    object.__setattr__(statement, "compiled", True)
    assert Case(capability=statement).decide(engine(*packs)).effect is Effect.ALLOW
    assert not ungrounded([statement], packs, LABELS, general=frozenset())


BIND = (
    "act: no subject or resource: bind the argument that names the record: "
    "bindings=ArgumentBindings(resource='case_id'), or ask a person"
)


def test_a_fact_needs_a_binding() -> None:
    cap = capability(arguments=(), bindings=ArgumentBindings())
    packs = guardrail(), domain(allow())
    assert ungrounded([cap], packs, LABELS, general=frozenset()) == [BIND]
    asks = guardrail(Rule("review", RuleEffect.REQUIRE,
                          obligations=frozenset({Obligation.REQUIRE_HUMAN_APPROVAL})))
    assert not ungrounded([cap], (asks, packs[1]), LABELS, general=frozenset())
    assert Case(capability=cap).decide(engine(asks, packs[1])).effect is Effect.REVIEW


@pytest.mark.parametrize("missing", ["binding", "record", "payment record"])
def test_a_fact_needs_a_record(missing: str) -> None:
    if missing == "payment record":
        waiver = NoPerson("w1", "act", "Treasurer", "Staff checked the record", NOW.date())
        pack = domain(allow(facts=(FactCondition("budget"),)), no_person=(waiver,))
        built = engine(guardrail(), pack, covers_amount=frozenset({"budget"}))
        case = Case(capability=PAY, intent={**PAID, "resource": None})
        decision = case.decide(built, case.fact("budget"))
    elif missing == "binding":
        cap = capability(arguments=(), bindings=ArgumentBindings())
        decision = Case(capability=cap, intent={"resource": "r1"}).decide(engine())
    else:
        decision = Case(intent={"resource": None, "subject": None}).decide(engine())
    assert decision.reason_code == "ungrounded_effect"
    assert decision.explanation == BIND
    assert decision.waiver is None


def test_the_answer_is_for_this_amount_and_currency() -> None:
    provider = Accounts()
    directory = FactDirectory([provider])
    case = Case(capability=PAY, intent=PAID)
    action = case.action()
    facts = directory.gather([KNOWN], action, fields=frozenset(), now=NOW)
    assert (provider.last.amount, provider.last.currency) == (Decimal(500), "USD")
    for change in ({"amount": Decimal(25)}, {"currency": "EUR"}):
        assert replace(provider.last, **change).digest != facts[KNOWN.name].request_digest
    less = case.but(intent={**PAID, "amount": Decimal(25)})
    assert less.decide(engine(), facts[KNOWN.name]).reason_code == "fact_missing:record.exists"


def test_money_without_a_person_needs_the_amount() -> None:
    waiver = NoPerson("w1", "act", "Treasurer", "Accounts checks the amount", NOW.date())
    case = Case(capability=PAY, intent=PAID)
    known = FactDirectory([Accounts()])
    general, covers = known.general_facts(frozenset({"other"})), known.covers_amount()
    assert general == {"open", "other"}
    for name in ("record.exists", "open", "budget"):
        rule = allow(facts=(FactCondition(name),))
        packs = (guardrail(), domain(rule, no_person=(waiver,)))
        built = engine(*packs, general_facts=general, covers_amount=covers)
        decision = case.decide(built, case.fact(name))
        problems = ungrounded([PAY], packs, LABELS, general=general, covers_amount=covers)
        if name == "budget":
            assert not problems
            assert (decision.effect, decision.waiver) == (Effect.ALLOW, "w1")
            assert ungrounded([PAY], packs, LABELS, general=frozenset())
        else:
            assert problems == [
                "act pays without a person, so name a fact whose provider lists it in covers_amount"
            ]
            assert decision.reason_code == "ungrounded_effect"
            assert decision.waiver is None


def test_an_ended_waiver_does_not_block_start() -> None:
    old = NoPerson("w1", "act", "Treasurer", "Staff checked the record",
                   NOW.date() - timedelta(days=1))
    packs = (guardrail(), domain(BARE, no_person=(old,)))
    assert not ungrounded([PAY], packs, LABELS, general=frozenset())
    assert Case(capability=PAY, intent=PAID).decide(engine(*packs)).effect is Effect.REVIEW


def test_a_provider_cannot_vouch_for_someone_elses_fact() -> None:
    provider = Accounts()
    provider.covers_amount = frozenset({"outside"})
    with pytest.raises(ConfigurationError, match="list only facts this provider answers"):
        FactDirectory([provider])


def test_precheck_uses_the_proposal_time_and_evaluate_uses_now() -> None:
    waiver = NoPerson("w1", "act", "Director", "Staff verified this record", NOW.date())
    built = engine(guardrail(), domain(BARE, no_person=(waiver,)))
    end = waiver.ends_at
    case = Case(
        capability=capability(RiskTier(3), touches=Touches.CARE),
        delegation={"expires_at": end + timedelta(hours=1)},
    )
    asked = dict(intent=case.action(), delegation=case.signed(), capability=case.capability)
    before = built.precheck(**asked, authority_at=NOW)
    assert before and before.reason_code == "ungrounded_effect"
    assert built.precheck(**asked, authority_at=end) is None
    later = built.evaluate(**asked, authority_at=NOW, now=end, signals=case.signals, facts={})
    assert later.effect is Effect.REVIEW and later.waiver is None


def test_a_general_fact_cannot_vouch_for_an_amount() -> None:
    waiver = NoPerson("w1", "act", "Director", "The amount is limited", NOW.date())
    packs = (guardrail(), domain(allow(facts=(FactCondition("budget"),)), no_person=(waiver,)))
    known = FactDirectory([Accounts()])
    general, covers = known.general_facts(frozenset({"budget"})), known.covers_amount()
    case = Case(capability=PAY, intent=PAID)
    built = engine(*packs, general_facts=general, covers_amount=covers)
    decision = case.decide(built, case.fact("budget"))
    assert decision.reason_code == "ungrounded_effect"
    assert ungrounded([PAY], packs, LABELS, general=general, covers_amount=covers)

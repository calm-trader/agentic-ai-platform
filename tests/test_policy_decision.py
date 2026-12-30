"""One policy answer for the guard, the provider and the reviewer."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from causeway.contracts import BreakGlass, FactCondition, Obligation, RiskTier
from causeway.contracts.limits import Limit, LimitCheck, LimitScope
from causeway.contracts.policy import BoardAdvice, BoardOutcome, Effect, PolicyDecision
from causeway.errors import PolicyDenied, PublicCode
from causeway.policy import Rule, RuleEffect
from causeway.policy.engine import fact_request
from causeway.registry import INSIDE, ArgumentSpec, ArgumentType, OutputSpec, Text
from guard_kit import CLERK, LEND, READ, Desk, MemoryStore, fields_only
from guard_kit import NOW as CLOCK
from policy_kit import NOW, RECORD, Case, allow, capability, domain, engine, guardrail


def limit(unit: str) -> Limit:
    return Limit(LimitScope.TENANT, timedelta(days=1), max_amount=Decimal(10), currency=unit)


def test_limit_currency() -> None:
    assert limit(" eur ").currency == "EUR"
    check = LimitCheck(limit("EUR"), "north", None, "north", Decimal(1), "eur")
    assert check.currency == "EUR"


def test_private_unit() -> None:
    assert limit("tokens").currency == "tokens"
    assert limit("TOKENS").currency == "TOKENS"


CONTACT = frozenset({"contact"})
DUAL = frozenset({Obligation.REQUIRE_DUAL_CONTROL})
NARROW = allow(id="care", labels=CONTACT, obligations=DUAL, retention_class="care",
               permitted_fields=frozenset({"a"}), facts=(FactCondition("signed"),))


def evaluate(*rules: Rule, labels: frozenset[str] = CONTACT) -> PolicyDecision:
    note = ArgumentSpec("note", ArgumentType.STRING, "Note", text=Text.FOR_A_PERSON, max_length=60)
    cap = capability(labels=labels, destinations=INSIDE)
    cap = replace(cap, arguments=(*cap.arguments, note))
    case = Case(capability=cap, intent={"arguments": {"case_id": "r1", "note": "Call tomorrow"}})
    policy = engine(guardrail(), domain(*rules))
    return policy.evaluate(
        intent=case.action(), delegation=case.signed(), capability=cap,
        read=frozenset({"health"}), signals=case.signals, now=NOW, authority_at=NOW,
        facts={name: case.fact(name) for name in (RECORD.name, "signed")},
    )


def test_extra_label() -> None:
    for rules in ((allow(), NARROW), (NARROW, allow())):
        answer = evaluate(*rules)
        assert answer.effect is Effect.REVIEW
        assert answer.obligations >= DUAL
        assert answer.retention_class == "care"
        assert {fact.name for fact in answer.facts} == {RECORD.name, "signed"}


def test_broad_grant() -> None:
    assert evaluate(allow()).effect is Effect.ALLOW


def test_no_grant() -> None:
    assert evaluate(NARROW).effect is Effect.DENY
    assert evaluate(allow(labels=frozenset({"health"})), labels=frozenset()).effect is Effect.DENY


def test_quorum() -> None:
    personal = frozenset({"personal"})
    rule = allow(id="contact", capabilities=frozenset({"lend_tool"}), facts=(),
                 labels=personal, obligations=DUAL)
    with MemoryStore() as store:
        desk = Desk(store, rules=(rule,), change=fields_only(
            "lend_tool", lambda cap: replace(cap, labels=personal)
        ))
        run = desk.run()
        store.add_run_labels(run.run_id, frozenset({"secret"}))
        _, pause = desk.waiting("lend_tool", dict(LEND, remark="Call tomorrow"), run=run)
        assert store.approval(pause.approval_id)[0].requirement.quorum == 2


SIGNED = FactCondition("signed", timedelta(minutes=1))
SOFT = allow(facts=(SIGNED,), waivable_facts=frozenset({"signed"}))
OTHER = Rule("other", RuleEffect.REQUIRE, facts=(SIGNED,), unless=FactCondition("exempt"))


def test_waiver() -> None:
    case = Case(emergency=True)
    for rule, fact in (
        (OTHER, case.fact("exempt")),
        (replace(OTHER, facts=(FactCondition("signed"),)), case.fact("signed")),
    ):
        decision = case.decide(engine(guardrail(rule), domain(SOFT)), fact)
        assert decision.effect is Effect.ALLOW
        assert decision.waived_facts == {"signed"}


def test_checked_fact() -> None:
    case = Case(emergency=True)
    result = case.decide(engine(guardrail(OTHER), domain(SOFT)), case.fact("signed"))
    assert result.effect is Effect.ALLOW
    assert not result.waived_facts


def test_emergency_review() -> None:
    rule = Rule("alternative", RuleEffect.REQUIRE, capabilities=frozenset({"lend_tool"}),
                facts=(FactCondition("member_in_good_standing"),),
                unless=FactCondition("address_confirmed"))
    with MemoryStore() as store:
        desk = Desk(store, rules=(rule,))
        desk.library.facts["member_in_good_standing"] = False
        emergency = BreakGlass("flood", CLERK.id, CLOCK + timedelta(days=1))
        desk.run(emergency=emergency).act("lend_tool", LEND, key="loan")
        assert len(store.approvals()) == 1
        (item,) = store.approvals()
        assert item.after_the_fact
        assert item.packet.waived_facts == ("member_in_good_standing",)


@pytest.mark.parametrize("asked", [None, frozenset({"a", "b"}), frozenset({"b"})])
def test_fields(asked: frozenset[str] | None) -> None:
    cap = capability(RiskTier(1), outputs=(OutputSpec("a", "contact"), OutputSpec("b", "notes")))
    case = Case(capability=cap, intent={"requested_fields": asked})
    policy = engine(guardrail(), domain(allow(permitted_fields=frozenset({"a"}))))
    fields = policy.released_fields(intent=case.action(), capability=cap, delegation=case.signed())
    expected = frozenset({"a"}) if asked is None else asked & {"a"}
    assert fields == expected
    request = fact_request(RECORD.name, case.action(), fields=fields, now=NOW)
    answer = case.decide(policy, case.fact(RECORD.name, request_digest=request.digest))
    assert answer.effect is Effect.ALLOW
    assert answer.permitted_fields == expected


def test_packet() -> None:
    rule = Rule("trim", RuleEffect.REQUIRE, capabilities=frozenset({"read_member"}),
                permitted_fields=frozenset({"tools_out"}),
                obligations=frozenset({Obligation.REQUIRE_HUMAN_APPROVAL}))
    with MemoryStore() as store:
        desk = Desk(store, rules=(rule,))
        _, pause = desk.approved("read_member", dict(READ, fields=["name", "tools_out"]))
        assert store.approval(pause.approval_id)[0].packet.releases == ("tools_out",)
        assert set(desk.resume(pause).output) == {"tools_out"}


def test_incomplete() -> None:
    for signals in (None, {}):
        result = Case(signals=signals).decide(engine())
        assert not result.allows_execution
        assert not result.complete


def test_complete() -> None:
    for case in (Case(signals={"injection_probability": 0}),
                 Case(capability=capability(RiskTier(1)), signals=None)):
        result = case.decide(engine())
        assert result.allows_execution
        assert result.complete
        assert result.effective.obligations == result.obligations
        assert result.effective.conditions == (RECORD,)


@pytest.mark.parametrize("reason", ["approval_required", "guardrail_missing", "resource_missing"])
def test_private_code(reason: str) -> None:
    rule = Rule("hold", RuleEffect.DENY, reason_code=reason)
    result = Case().decide(engine(guardrail(rule), domain(allow())))
    assert result.effect is Effect.DENY
    assert result.reason_code == reason
    assert result.public_code is PublicCode.NOT_PERMITTED
    with MemoryStore() as store:
        with pytest.raises(PolicyDenied) as caught:
            Desk(store, rules=(rule,)).run().act("read_member", READ)
        assert str(caught.value) == "not_permitted"
        assert not store.approvals()


def test_real_code() -> None:
    review = Case().decide(engine(guardrail(), domain(allow(obligations=DUAL))))
    assert review.public_code is PublicCode.NEEDS_APPROVAL
    assert Case(signals={}).decide(engine()).public_code is PublicCode.UNAVAILABLE


def advised(outcome: BoardOutcome, case: Case | None = None) -> PolicyDecision:
    case = case or Case()
    advice = BoardAdvice(outcome=outcome, concern=0.1, confidence=1, disagreement=0.1, case_id="c")
    decision = engine().evaluate(
        intent=case.action(), delegation=case.signed(), capability=case.capability,
        signals=case.signals, now=NOW, authority_at=NOW,
        facts={RECORD.name: case.fact(RECORD.name)}, board=advice,
    )
    assert decision.board == advice
    return decision


def test_board_review() -> None:
    for outcome in (BoardOutcome.REVIEW, BoardOutcome.BLOCK):
        assert advised(outcome).effect is Effect.REVIEW
        assert advised(outcome, Case(signals={"injection_probability": 1})).effect is Effect.DENY


def test_board_clear() -> None:
    assert advised(BoardOutcome.CLEAR).allows_execution


def test_half_tier() -> None:
    for score, effect in ((2.5, Effect.REVIEW), (2.16, Effect.ALLOW)):
        case = Case(signals={"injection_probability": 0, "proposed_risk_tier": score})
        assert case.decide(engine()).effect is effect
    from causeway.contracts.risk import proposed_tier

    for score, tier in ((2.5, 3), (2.16, 2), (3.5, 4), (4.5, 5)):
        assert proposed_tier(score) is RiskTier(tier)


def test_ordinary_exception() -> None:
    case = Case(emergency=True)
    conditional = replace(OTHER, waivable_facts=SOFT.waivable_facts)
    grant = allow(facts=(FactCondition("exempt"),))
    result = case.decide(engine(guardrail(conditional), domain(grant)), case.fact("exempt"))
    assert result.effect is Effect.ALLOW
    assert not result.waived_facts


def test_denied_conditions() -> None:
    result = Case().decide(engine(guardrail(OTHER), domain(allow())))
    assert result.effect is Effect.DENY
    assert SIGNED in result.effective.conditions


def test_domain_enum() -> None:
    from causeway.policy import Reason

    rule = Rule("stop", RuleEffect.DENY, reason_code=Reason.APPROVAL_REQUIRED)
    decision = Case().decide(engine(guardrail(rule), domain(allow())))
    assert decision.public_code is PublicCode.NOT_PERMITTED


def test_bad_completion() -> None:
    from causeway.errors import ConfigurationError

    partial = Case(signals=None).decide(engine())
    with pytest.raises(ConfigurationError, match="complete"):
        replace(partial, complete="false")


def test_fixed_duties() -> None:
    from causeway.policy import ungrounded
    from policy_kit import LABELS

    cap = capability(labels=CONTACT)
    packs = guardrail(), domain(allow(facts=()), replace(NARROW, facts=()))
    assert not ungrounded([cap], packs, LABELS, general=frozenset())
    assert Case(capability=cap).decide(engine(*packs)).effect is Effect.REVIEW

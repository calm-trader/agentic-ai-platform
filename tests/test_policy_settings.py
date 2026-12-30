"""Settings and clocks at the policy boundary."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from causeway.contracts.facts import FactCondition
from causeway.contracts.human import ApprovalRequirement, DecisionOutcome
from causeway.contracts.identity import AuthStrength, DataClass
from causeway.contracts.labels import DataLabel, LabelScheme
from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.policy import Effect, Obligation
from causeway.contracts.risk import RiskTier
from causeway.errors import ConfigurationError, ContractViolation, ProfileViolation
from causeway.policy import Rule, RuleEffect, Thresholds, TierPosture, load_pack
from causeway.policy.engine import current_auth_strength, fact_request
from causeway.policy.grounds import reachable_facts
from causeway.policy.reads import reads_asked_for_a_key
from causeway.registry import OPEN, ArgumentBindings, ArgumentSpec, ArgumentType, OutputSpec
from guard_kit import Desk, MemoryStore, fields_only
from policy_kit import LABELS, PURPOSES, Case, allow, capability, domain, engine, guardrail
from store_helpers import approval_for, record, vote_on

BAD = {
    "disclose_reason": "false", "risk_tier_at_least": 6, "min_auth_strength": True,
    "waivable_facts": frozenset({True}), "facts": (FactCondition(" "),),
    "permitted_fields": "name", "labels": frozenset({None}),
    "obligations": frozenset({"require_human_approval"}), "retention_class": "",
    "amount_over": 1.5,
}


@pytest.mark.parametrize("field", BAD)
def test_bad_rule(field: str) -> None:
    rule = Rule("r", RuleEffect.DENY) if field in {
        "disclose_reason", "risk_tier_at_least", "amount_over"
    } else allow()
    with pytest.raises(ConfigurationError, match=field):
        replace(rule, **{field: BAD[field]})


def test_bad_posture() -> None:
    with pytest.raises(ConfigurationError, match="requires_attested_workload"):
        TierPosture(requires_attested_workload="false")
    with pytest.raises(ConfigurationError, match="tier_posture"):
        guardrail(tier_posture={6: TierPosture()})
    with pytest.raises(ConfigurationError, match="rules"):
        replace(guardrail(), rules=[])


def test_long_duration() -> None:
    with pytest.raises(ConfigurationError, match="step_up_max_age_seconds"):
        Thresholds(step_up_max_age_seconds=10**18)


def test_bad_vote_setting() -> None:
    with pytest.raises(ContractViolation, match="named_may_decide"):
        replace(ApprovalRequirement("review"), named_may_decide="false")
    for settings in ({"quorum": True}, {"authority": "lead"}, {"authority": frozenset({""})}):
        with pytest.raises(ContractViolation):
            ApprovalRequirement("review", **settings)


def test_exact_values() -> None:
    rule = Rule("hold", RuleEffect.DENY, risk_tier_at_least=RiskTier(2), disclose_reason=True)
    pack = guardrail(rule)
    assert load_pack(pack.to_document()) == pack
    assert Case().decide(engine(pack, domain(allow()))).disclose_reason
    assert ApprovalRequirement("review", named_may_decide=True).named_may_decide
    assert Limit(LimitScope.SUBJECT, timedelta(1), max_count=1).max_count == 1


def test_bad_limit() -> None:
    for settings in ({"max_count": True}, {"max_count": 1.5}, {"max_amount": 1}):
        with pytest.raises(ConfigurationError):
            Limit(LimitScope.SUBJECT, timedelta(1), **settings)
    with pytest.raises(ConfigurationError, match="scope"):
        Limit("tenant", timedelta(1), max_amount=Decimal(10))


def test_protected_read() -> None:
    with MemoryStore() as store, pytest.raises(ConfigurationError, match=r"read_member.*R0"):
        Desk(store, change=fields_only(
            "read_member", lambda cap: replace(cap, risk_tier=RiskTier(0))
        ))


def test_protected_output() -> None:
    cap = capability(RiskTier(0), outputs=(OutputSpec("notes", "health"),))
    assert Case(capability=cap).decide(engine()).effect is Effect.DENY


def test_public_read() -> None:
    cap = capability(RiskTier(0), outputs=(OutputSpec("count", OPEN),))
    assert Case(capability=cap, signals=None).decide(engine()).allows_execution
    scheme = LabelScheme([DataLabel("notice", "Notice", DataClass.PUBLIC)])
    marked = replace(cap, labels=frozenset({"notice"}))
    assert not reachable_facts([marked], [domain(allow(facts=()))], scheme, PURPOSES,
                               frozenset())[1]


KEY = frozenset({Obligation.REQUIRE_IDEMPOTENCY_KEY})


def test_read_key() -> None:
    rule = Rule("read-key", RuleEffect.REQUIRE, capabilities=frozenset({"read_member"}),
                labels=frozenset({"personal"}), obligations=KEY)
    with MemoryStore() as store, pytest.raises(ProfileViolation, match=r"read_member.*read-key"):
        Desk(store, rules=(rule,))


def test_unreachable_key() -> None:
    choices = ArgumentSpec("fields", ArgumentType.STRING_LIST, "Fields", required=False,
                           choices=("a", "b"))
    cap = capability(RiskTier(1), outputs=(OutputSpec("a", "contact"), OutputSpec("b", "notes")),
                     arguments=(choices,), bindings=ArgumentBindings(fields="fields"))
    permit = allow(labels=frozenset({"contact"}))
    duty = Rule("key", RuleEffect.REQUIRE, labels=frozenset({"notes"}), obligations=KEY)
    assert not list(reads_asked_for_a_key([cap], [domain(permit, duty)], LABELS))


FIRST = datetime(2024, 11, 3, 1, 30, tzinfo=ZoneInfo("America/Los_Angeles"))
SECOND = FIRST.replace(fold=1)
SHORT = FactCondition("open", timedelta(minutes=5))


def fresh(at: datetime, observed: datetime, expires: datetime | None = None) -> bool:
    case = Case(now=at)
    request = fact_request("open", case.action(), fields=frozenset(), now=at)
    return SHORT.met_by(case.fact("open", observed_at=observed, expires_at=expires), request)


def test_fold() -> None:
    assert not fresh(SECOND, FIRST)
    assert not fresh(FIRST, SECOND)
    assert not fresh(SECOND, SECOND, FIRST.replace(minute=45))


def test_same_instant() -> None:
    assert fresh(FIRST, FIRST.astimezone(UTC), SECOND)
    assert fresh(SECOND, SECOND.astimezone(UTC) - SHORT.max_age)
    assert not fresh(SECOND, SECOND, SECOND)


def test_login_fold() -> None:
    principal = Case(auth=AuthStrength.STEP_UP, authenticated_at=FIRST).signed().body.principal
    window = timedelta(minutes=5)
    assert current_auth_strength(principal, at=SECOND, window=window) is AuthStrength.MULTI_FACTOR
    assert current_auth_strength(principal, at=FIRST, window=window) is AuthStrength.STEP_UP


def test_vote_fold() -> None:
    item = approval_for(record())
    vote = vote_on(item, decided_at=FIRST, expires_at=FIRST.replace(minute=45))
    assert not vote.stands(item, SECOND)


def test_real_vote() -> None:
    item = approval_for(record(), after_the_fact=True)
    for choice in (DecisionOutcome.APPROVED, DecisionOutcome.DENIED):
        vote = vote_on(item, outcome=choice)
        assert vote.stands(item, vote.expires_at)


def test_expiry_is_no_vote() -> None:
    item = approval_for(record(), after_the_fact=True)
    with pytest.raises(ContractViolation, match="outcome"):
        vote_on(item, outcome=DecisionOutcome.EXPIRED)


def test_denied_field() -> None:
    choices = ArgumentSpec("fields", ArgumentType.STRING_LIST, "Fields", required=False,
                           choices=("a", "b"))
    cap = capability(RiskTier(1), outputs=(OutputSpec("a", "contact"), OutputSpec("b", "notes")),
                     arguments=(choices,), bindings=ArgumentBindings(fields="fields"))
    notes = frozenset({"notes"})
    deny = Rule("no-notes", RuleEffect.DENY, labels=notes)
    duty = Rule("key", RuleEffect.REQUIRE, labels=notes, obligations=KEY)
    assert not list(reads_asked_for_a_key([cap], [domain(allow(), deny, duty)], LABELS))


def test_label_switch() -> None:
    label = LABELS.get("health")
    for field, wrong in (("storable", "false"), ("fallback", "withhold"),
                         ("min_class", "public"), ("obligations", "require_dual_control")):
        with pytest.raises(ConfigurationError, match=field):
            replace(label, **{field: wrong})


def test_direct_schedule() -> None:
    with pytest.raises(ConfigurationError, match="retention_days"):
        engine(retention_days={"release": False})
    with pytest.raises(ConfigurationError, match="covers_amount"):
        engine(covers_amount="pay")


def test_conditional_input() -> None:
    from causeway.policy.grounds import Conditional

    wrapped = Conditional("signed", unless=FactCondition("other"))
    with pytest.raises(ConfigurationError, match="facts"):
        allow(facts=(wrapped,))
    with pytest.raises(ConfigurationError, match="unless"):
        Rule("conditional", RuleEffect.REQUIRE, facts=(FactCondition("open"),), unless=wrapped)


def test_denied_read() -> None:
    cap = capability(RiskTier(1), outputs=(OutputSpec("b", "notes"),))
    deny = Rule("no-notes", RuleEffect.DENY, labels=frozenset({"notes"}))
    duty = Rule("key", RuleEffect.REQUIRE, obligations=KEY)
    assert not list(reads_asked_for_a_key([cap], [domain(allow(), deny, duty)], LABELS))

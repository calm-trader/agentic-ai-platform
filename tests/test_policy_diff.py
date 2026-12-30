"""``diff``: each kind of edit, and the cases where "tighter" is a trap."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from causeway.contracts.facts import FactCondition
from causeway.contracts.identity import AuthStrength
from causeway.contracts.policy import Effect, Obligation
from causeway.contracts.risk import RiskTier
from causeway.errors import ConfigurationError
from causeway.policy.diff import ChangeKind, diff, widens
from causeway.policy.pack import Rule, RuleEffect, Thresholds, TierPosture
from policy_kit import Case, domain, engine, guardrail
from policy_kit import allow as grounded


def allow(**changes: Any) -> Rule:
    """Use bare permissions too, so the diff covers removal with and without demands."""
    return grounded(facts=(), **changes)


WIDER, TIGHTER, NEUTRAL = ChangeKind.WIDENING, ChangeKind.TIGHTENING, ChangeKind.NEUTRAL
APPROVE = frozenset({Obligation.REQUIRE_HUMAN_APPROVAL})
BASE = Rule(
    id="r",
    effect=RuleEffect.REQUIRE,
    capabilities=frozenset({"act", "send"}),
    amount_over=Decimal(100),
    risk_tier_at_least=RiskTier.R2_REVERSIBLE_WRITE,
    min_auth_strength=AuthStrength.MULTI_FACTOR,
    obligations=APPROVE,
    facts=(FactCondition("consent", timedelta(hours=1)),),
    permitted_fields=frozenset({"a", "b"}),
    retention_class="six_years",
)
DENY = Rule(id="r", effect=RuleEffect.DENY, capabilities=frozenset({"act"}))


@pytest.mark.parametrize(
    ("field", "value", "kind"),
    [
        ("capabilities", frozenset({"act"}), WIDER),
        ("capabilities", frozenset({"act", "send", "pay"}), TIGHTER),
        ("capabilities", frozenset(), TIGHTER),
        ("capabilities", frozenset({"pay"}), WIDER),
        ("purposes", frozenset({"care"}), WIDER),
        ("amount_over", Decimal(50), TIGHTER),
        ("amount_over", Decimal(500), WIDER),
        ("amount_over", None, TIGHTER),
        ("risk_tier_at_least", RiskTier.R3_CUSTOMER_IMPACT, WIDER),
        ("risk_tier_at_least", None, TIGHTER),
        ("min_auth_strength", AuthStrength.STEP_UP, TIGHTER),
        ("min_auth_strength", None, WIDER),
        ("obligations", APPROVE | {Obligation.RECORD_DISCLOSURE}, TIGHTER),
        ("obligations", frozenset(), WIDER),
        ("facts", (FactCondition("consent", timedelta(minutes=1)),), TIGHTER),
        ("facts", (FactCondition("consent"),), WIDER),
        ("facts", (), WIDER),
        ("facts", (*BASE.facts, FactCondition("on_ward")), TIGHTER),
        ("waivable_facts", frozenset({"consent"}), WIDER),
        ("permitted_fields", frozenset({"a"}), TIGHTER),
        ("permitted_fields", frozenset({"a", "c"}), WIDER),
        ("permitted_fields", None, WIDER),
        ("retention_class", "two_years", WIDER),
        ("retention_class", None, WIDER),
        ("disclose_reason", True, WIDER),
        ("description", "new words", NEUTRAL),
        ("source", "C-9", NEUTRAL),
    ],
)
def test_one_edit_to_a_require_rule(field: str, value: Any, kind: ChangeKind) -> None:
    changed = replace(BASE, **{field: value})
    changes = diff(guardrail(BASE), guardrail(changed))
    if (field == "capabilities" and not value <= BASE.capabilities) or (
        kind is TIGHTER and field in {"capabilities", "risk_tier_at_least", "amount_over"}
    ):
        (warning,) = [c for c in changes if c.path.endswith(".retention_class")]
        assert warning.kind is WIDER and warning.path == "rules[r].retention_class"
        (change,) = [c for c in changes if c != warning]
    else:
        (change,) = changes
    assert change.kind is kind
    assert change.path.startswith(f"rules[r].{field}")


def test_a_pack_does_not_differ_from_itself() -> None:
    assert diff(guardrail(BASE), guardrail(BASE)) == ()


@pytest.mark.parametrize(
    ("old", "new", "kind"),
    [
        (guardrail(), guardrail(DENY), TIGHTER),
        (guardrail(DENY), guardrail(), WIDER),
        (guardrail(BASE), guardrail(), WIDER),
        (domain(), domain(allow()), WIDER),
        (domain(allow()), domain(), TIGHTER),
        (domain(allow()), domain(allow(principal_roles=frozenset({"nurse"}))), TIGHTER),
        (domain(allow(purposes=frozenset({"care"}))), domain(allow()), WIDER),
        (guardrail(), guardrail(hard_deny_capabilities=frozenset({"act"})), TIGHTER),
        (guardrail(hard_deny_capabilities=frozenset({"act"})), guardrail(), WIDER),
        (domain(), domain(owns_domains=frozenset({"clinic", "lab"})), WIDER),
        (guardrail(), guardrail(thresholds=Thresholds(injection_deny=0.9)), WIDER),
        (guardrail(), guardrail(thresholds=Thresholds(injection_deny=0.1)), TIGHTER),
        (guardrail(), guardrail(thresholds=Thresholds(groundedness_floor=0.1)), WIDER),
        (guardrail(), guardrail(thresholds=Thresholds(step_up_max_age_seconds=900)), WIDER),
        (guardrail(BASE, replace(BASE, id="s")), guardrail(replace(BASE, id="s"), BASE), NEUTRAL),
    ],
)
def test_edits_to_a_pack(old: Any, new: Any, kind: ChangeKind) -> None:
    assert {change.kind for change in diff(old, new)} == {kind}


OPEN = Rule(id="open", effect=RuleEffect.DENY, disclose_reason=True)
PRIVATE = Rule(id="private", effect=RuleEffect.DENY)
OPEN_FACT = replace(BASE, id="open", disclose_reason=True)
PRIVATE_FACT = replace(BASE, id="private", facts=(FactCondition("on_ward"),))


@pytest.mark.parametrize(
    ("old", "new", "kinds"),
    [
        ((PRIVATE, OPEN), (OPEN, PRIVATE), {WIDER, NEUTRAL}),
        # The engine asks for facts in the order of their names, not of the rules.
        ((PRIVATE_FACT, OPEN_FACT), (OPEN_FACT, PRIVATE_FACT), {NEUTRAL}),
        ((OPEN, PRIVATE), (PRIVATE, OPEN), {NEUTRAL}),
        ((PRIVATE,), (OPEN, PRIVATE), {WIDER, TIGHTER}),
        ((PRIVATE,), (PRIVATE, OPEN), {TIGHTER}),
        # The open rule was ahead already, and now it answers for more requests.
        (
            (replace(OPEN, capabilities=frozenset({"act"})), PRIVATE),
            (OPEN, PRIVATE),
            {WIDER, TIGHTER},
        ),
        ((PRIVATE, replace(PRIVATE, id="p2")), (replace(PRIVATE, id="p2"), PRIVATE), {NEUTRAL}),
    ],
)
def test_a_public_reason_that_moves_ahead_of_a_private_one_is_a_widening(
    old: Any, new: Any, kinds: set[ChangeKind]
) -> None:
    """The first rule that refuses decides what the caller hears."""
    assert {change.kind for change in diff(guardrail(*old), guardrail(*new))} == kinds


def test_the_engine_tells_what_the_first_rule_allows() -> None:
    """Why the order matters."""
    heard = [
        Case().decide(engine(guardrail(*order), domain(allow()))).disclose_reason
        for order in ((PRIVATE, OPEN), (OPEN, PRIVATE))
    ]
    assert heard == [False, True]


def test_removing_an_allow_rule_can_widen() -> None:
    """The trap: its demands go with it, and a second rule still allows the action."""
    careful = allow(id="careful", obligations=APPROVE)
    old, new = domain(grounded(), careful), domain(grounded())
    assert Case().decide(engine(guardrail(), old)).effect is Effect.REVIEW
    assert Case().decide(engine(guardrail(), new)).effect is Effect.ALLOW
    assert widens(diff(old, new))
    # Narrowing the rule has the same effect as removing it.
    narrowed = domain(grounded(), replace(careful, purposes=frozenset({"billing"})))
    assert widens(diff(old, narrowed))


def test_turning_a_rule_into_a_denial_is_tightening_only_with_the_same_reach() -> None:
    denied = Rule(
        id="r",
        effect=RuleEffect.DENY,
        capabilities=BASE.capabilities,
        amount_over=BASE.amount_over,
        risk_tier_at_least=BASE.risk_tier_at_least,
    )
    warning, denial = diff(guardrail(BASE), guardrail(denied))
    assert warning.kind is WIDER and warning.path == "rules[r].retention_class"
    assert denial.kind is TIGHTER and denial.path == "rules[r].effect"
    plain = replace(BASE, retention_class=None)
    assert not widens(diff(guardrail(plain), guardrail(denied)))
    assert widens(diff(guardrail(BASE), guardrail(replace(denied, amount_over=Decimal(500)))))


def test_a_tier_change_shows_at_every_tier_that_inherits_it() -> None:
    old = guardrail(tier_posture={RiskTier.R2_REVERSIBLE_WRITE: TierPosture(APPROVE)})
    changes = diff(old, guardrail())
    assert [change.path for change in changes] == [
        f"tier_posture[{tier}].obligations" for tier in (2, 3, 4, 5)
    ]
    assert widens(changes)


def test_widening_changes_come_first() -> None:
    new = guardrail(Rule(id="x", effect=RuleEffect.DENY), name="renamed")
    kinds = [change.kind for change in diff(guardrail(DENY), new)]
    assert kinds == [WIDER, TIGHTER, NEUTRAL]


def test_packs_of_different_kinds_are_never_called_safe() -> None:
    assert widens(diff(domain(), guardrail()))


@pytest.mark.parametrize(
    ("rule", "more", "fewer"),
    [
        (DENY, TIGHTER, WIDER),
        (BASE, TIGHTER, WIDER),
        (allow(), WIDER, TIGHTER),
        (allow(obligations=APPROVE), WIDER, WIDER),
    ],
)
def test_touch_reach(rule: Rule, more: ChangeKind, fewer: ChangeKind) -> None:
    from causeway.contracts.risk import Touches

    if rule.effect is RuleEffect.ALLOW:
        with pytest.raises(ConfigurationError, match="use touches on a deny or require rule"):
            replace(rule, touches=frozenset({Touches.RIGHT}))
        return
    one = replace(rule, touches=frozenset({Touches.RIGHT}))
    two = replace(one, touches=one.touches | {Touches.MESSAGE})
    other = replace(rule, touches=frozenset({Touches.MESSAGE}))
    for old, new, kind in (
        (one, two, more), (two, rule, more), (rule, one, fewer), (two, one, fewer),
        (one, other, WIDER),
    ):
        changes = diff(domain(old), domain(new))
        if rule.retention_class and old.touches and (not new.touches or new.touches - old.touches):
            (warning,) = [c for c in changes if c.path.endswith(".retention_class")]
            assert warning.kind is WIDER
            (change,) = [c for c in changes if c != warning]
        else:
            (change,) = changes
        assert change.path == f"rules[{rule.id}].touches"
        assert change.kind is kind


def test_diff_fields() -> None:
    from dataclasses import fields

    from causeway.contracts.risk import Touches
    from causeway.policy.pack import NoPerson, PolicyPack, compose
    from policy_kit import NOW

    edits = {
        "id": "s", "effect": RuleEffect.ALLOW, "capabilities": frozenset({"other"}),
        "principal_roles": frozenset({"staff"}), "purposes": frozenset({"care"}),
        "domains": frozenset({"clinic"}), "labels": frozenset({"mrn"}),
        "amount_over": Decimal(1), "risk_tier_at_least": RiskTier(3),
        "min_auth_strength": None, "obligations": frozenset(), "facts": (),
        "waivable_facts": frozenset({"consent"}), "permitted_fields": None,
        "unless": FactCondition("exception"),
        "retention_class": None, "reason_code": "closed", "disclose_reason": True,
        "description": "changed", "source": "control", "touches": frozenset({Touches.RIGHT}),
    }
    assert edits.keys() == {f.name for f in fields(Rule)}
    for key, value in edits.items():
        rule = DENY if key in {"effect", "reason_code"} else BASE
        if key == "unless":
            rule = replace(rule, obligations=frozenset())
        assert diff(domain(rule), domain(replace(rule, **{key: value}))), key

    base = guardrail()
    composed = compose(base)
    waiver = NoPerson("one", "act", "Director", "Staff reviewed the record", NOW.date())
    waived = domain(allow(), no_person=(waiver,))
    packs = {
        "name": (base, guardrail(name="other")),
        "version": (base, replace(base, version="2")),
        "kind": (base, domain()),
        "rules": (base, guardrail(DENY)),
        "owns_domains": (domain(), domain(owns_domains=frozenset({"lab"}))),
        "tier_posture": (base, guardrail(tier_posture={RiskTier(2): TierPosture(APPROVE)})),
        "thresholds": (base, guardrail(thresholds=Thresholds(injection_deny=0.1))),
        "hard_deny_capabilities": (base, guardrail(hard_deny_capabilities=frozenset({"act"}))),
        "description": (base, guardrail(description="changed")),
        "parts": (composed, compose(guardrail(description="changed"))),
        "no_person": (domain(allow()), waived),
    }
    assert packs.keys() == {f.name for f in fields(PolicyPack)}
    for key, (old, new) in packs.items():
        assert any(c.path.startswith(key) for c in diff(old, new)), key
    assert widens(diff(base, waived))


def test_a_waiver_is_widening() -> None:
    from causeway.policy.pack import NoPerson
    from policy_kit import NOW

    one = NoPerson("w1", "act", "Director", "Staff checked the record", NOW.date())
    plain = domain(allow())
    waived = replace(plain, no_person=(one,))
    later = replace(waived, no_person=(replace(one, until=one.until + timedelta(days=1)),))
    assert widens(diff(plain, waived))
    assert widens(diff(waived, later))
    assert not widens(diff(later, waived))
    assert not widens(diff(waived, plain))


def test_moving_a_waiver_is_widening() -> None:
    from causeway.policy.pack import NoPerson
    from policy_kit import NOW

    one = NoPerson("w1", "act", "Director", "Staff checked the record", NOW.date())
    rule = allow(capabilities=frozenset({"act", "send"}))
    old = domain(rule, no_person=(one,))
    new = domain(rule, no_person=(replace(one, capability="send"),))
    assert [(change.path, change.kind) for change in diff(old, new)] == [("no_person[w1]", WIDER)]


def test_the_gate_sees_a_waiver_in_a_new_pack() -> None:
    from causeway.cli.packs import _changes
    from causeway.policy import NoPerson
    from policy_kit import NOW

    waiver = NoPerson("w1", "act", "Director", "Staff checked the record", NOW.date())
    changes = _changes(None, domain(allow(), no_person=(waiver,)))
    assert any(item.path == "no_person[w1]" and item.kind is WIDER for item in changes)


def test_unless_widens() -> None:
    plain = replace(BASE, obligations=frozenset())
    short = replace(plain, unless=FactCondition("exception", timedelta(seconds=1)))
    long = replace(plain, unless=FactCondition("exception"))
    for old, new in ((plain, short), (short, long)):
        (change,) = diff(domain(old), domain(new))
        assert change.kind is WIDER and change.path == "rules[r].unless"
        assert not widens(diff(domain(new), domain(old)))


def test_fact_reason_can_become_public() -> None:
    private = grounded(facts=(FactCondition("consent"),))
    tells = Rule("tell", RuleEffect.REQUIRE, disclose_reason=True,
                 facts=(FactCondition("account.frozen"),))
    old = domain(private)
    new = domain(private, tells)
    before, after = (Case().decide(engine(guardrail(), pack)) for pack in (old, new))
    assert (before.reason_code, before.disclose_reason) == ("fact_missing:consent", False)
    assert (after.reason_code, after.disclose_reason) == ("fact_missing:account.frozen", True)
    assert widens(diff(old, new))
    elsewhere = replace(tells, capabilities=frozenset({"send"}))
    assert widens(diff(domain(private, elsewhere), new))
    later = replace(tells, facts=(FactCondition("ward"),))
    assert widens(diff(domain(private, later), domain(private, replace(
        later, facts=(*later.facts, *tells.facts)
    ))))
    assert widens(diff(old, domain(private, OPEN)))


def test_private_fact_stays_private() -> None:
    private = grounded(facts=(FactCondition("consent"),))
    check = Rule("check", RuleEffect.REQUIRE, facts=(FactCondition("account.frozen"),))
    for extra in (
        check,
        replace(check, disclose_reason=True, capabilities=frozenset({"send"})),
        replace(check, disclose_reason=True, facts=private.facts),
    ):
        new = domain(private, extra)
        assert not Case().decide(engine(guardrail(), new)).disclose_reason
        assert not widens(diff(domain(private), new))


def test_unknown_retention() -> None:
    new = grounded(retention_class="short")
    assert widens(diff(domain(grounded()), domain(new)))
    require = Rule("keep", RuleEffect.REQUIRE, retention_class="short")
    assert widens(diff(guardrail(), guardrail(require)))
    assert widens(diff(guardrail(replace(require, labels=frozenset({"health"}))),
                       guardrail(require)))


def test_shorter_retention() -> None:
    from causeway.profiles import load_profile

    profile = load_profile("financial")
    old = domain(grounded())
    new = domain(grounded(retention_class="consumer_dispute_2y"))
    days = profile.retention_days
    decisions = (Case().decide(engine(guardrail(), pack, retention_days=days))
                 for pack in (old, new))
    assert [days[d.retention_class or profile.default_retention] for d in decisions] == [2192, 731]
    assert widens(diff(old, new, profile=profile))
    longer = domain(grounded(retention_class="sanctions_10y"))
    assert widens(diff(longer, new, profile=profile))
    keep = Rule("keep", RuleEffect.REQUIRE, retention_class="consumer_dispute_2y")
    assert widens(diff(old, domain(grounded(), keep), profile=profile))
    held = load_profile("government")
    indefinite = domain(grounded(retention_class="adjudication_record"))
    short = domain(grounded(retention_class="transitory"))
    assert widens(diff(indefinite, short, profile=held))


def test_longer_retention() -> None:
    from causeway.profiles import load_profile

    profile = load_profile("financial")
    new = domain(grounded(retention_class="sanctions_10y"))
    for old in (domain(grounded()), domain(grounded(retention_class="consumer_dispute_2y"))):
        assert not widens(diff(old, new, profile=profile))
    held = load_profile("government")
    indefinite = domain(grounded(retention_class="adjudication_record"))
    short = domain(grounded(retention_class="transitory"))
    assert not widens(diff(short, indefinite, profile=held))


def test_queue_advice_does_not_route_votes() -> None:
    from guard_kit import Desk, MemoryStore

    with MemoryStore() as store:
        desk = Desk(store)
        _, pause = desk.waiting()
        review = store.approval(pause.approval_id)[0]
        tier = review.packet.risk_tier
        pack = desk.profile.guardrails
        updated = replace(pack.tier_posture[tier], review_queue="finance")
        edited = replace(pack, tier_posture={**pack.tier_posture, tier: updated})
        changes = diff(pack, edited)
        assert changes and all(c.kind is NEUTRAL for c in changes)
        with MemoryStore() as other:
            second = Desk(other, profile=replace(desk.profile, guardrails=edited))
            _, pause = second.waiting()
            changed = other.approval(pause.approval_id)[0]
            assert changed.requirement.queue == review.requirement.queue
        assert changes[0].why == "queue advice only. The capability sets the approval queue"

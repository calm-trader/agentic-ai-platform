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
from causeway.policy.diff import ChangeKind, diff, widens
from causeway.policy.pack import Rule, RuleEffect, Thresholds, TierPosture
from policy_kit import Case, allow, domain, engine, guardrail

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
    (change,) = diff(guardrail(BASE), guardrail(changed))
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
    old, new = domain(allow(), careful), domain(allow())
    assert Case().decide(engine(guardrail(), old)).effect is Effect.REVIEW
    assert Case().decide(engine(guardrail(), new)).effect is Effect.ALLOW
    assert widens(diff(old, new))
    # Narrowing the rule has the same effect as removing it.
    narrowed = domain(allow(), replace(careful, purposes=frozenset({"billing"})))
    assert widens(diff(old, narrowed))


def test_turning_a_rule_into_a_denial_is_tightening_only_with_the_same_reach() -> None:
    denied = Rule(
        id="r",
        effect=RuleEffect.DENY,
        capabilities=BASE.capabilities,
        amount_over=BASE.amount_over,
        risk_tier_at_least=BASE.risk_tier_at_least,
    )
    assert not widens(diff(guardrail(BASE), guardrail(denied)))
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

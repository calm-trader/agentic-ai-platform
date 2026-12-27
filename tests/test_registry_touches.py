"""An effect sets the least protection a capability can take."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from causeway.contracts.human import ApprovalRequirement
from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.risk import RiskTier, Touches
from causeway.errors import ConfigurationError, ValidationFailed
from causeway.registry import (
    OPEN,
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityRegistry,
    CapabilityResult,
    OutputSpec,
    Text,
)

ID = ArgumentSpec("order_id", ArgumentType.STRING, "Order", pattern="O-[0-9]+")
AMOUNT = ArgumentSpec("amount", ArgumentType.DECIMAL, "Amount")
TOTAL = Limit(LimitScope.RESOURCE, timedelta(days=30), Decimal(100))
PAY = ArgumentBindings(resource="order_id", amount="amount", fixed_currency="USD")


def write(**changes: Any) -> Capability:
    return Capability(**{
        "id": "change", "version": "1", "owner": "team", "domain": "orders",
        "summary": "Change an order", "arguments": (ID,), "touches": Touches.RECORD,
        "handler": lambda *_: CapabilityResult(), "verifier": lambda *_: True,
        "approval": ApprovalRequirement("orders", frozenset({"manager"})),
        "compensation_capability": "undo", **changes,
    })


def money(**changes: Any) -> Capability:
    return write(**{
        "touches": Touches.MONEY, "reconciler": lambda *_: None,
        "arguments": (ID, AMOUNT), "bindings": PAY,
        "limits": (TOTAL,), **changes,
    })


def test_the_highest_floor_counts() -> None:
    assert write().risk_tier == RiskTier(2)
    assert write(touches={Touches.RECORD, Touches.RIGHT}).risk_tier == RiskTier(3)
    with pytest.raises(ConfigurationError, match="it touches money, so it is at least R3"):
        money(touches={Touches.RECORD, Touches.MONEY}, risk_tier=RiskTier(2))


def test_nothing_stands_alone() -> None:
    for effects, tier in [
        ({Touches.NOTHING, Touches.RECORD}, 2), (Touches.NOTHING, 2), (Touches.CARE, 1)
    ]:
        remedy = "a read touches NOTHING alone and is R0 or R1"
        with pytest.raises(ConfigurationError, match=remedy):
            write(touches=effects, risk_tier=RiskTier(tier))
    assert write(touches=Touches.NOTHING, risk_tier=RiskTier(0)).risk_tier == 0


def test_required_choice() -> None:
    with pytest.raises(ConfigurationError, match=r"say what it touches: touches=Touches.NOTHING"):
        write(touches=set())


def test_irreversible() -> None:
    assert write(irreversible=True, compensation_capability=None).asks_a_person
    with pytest.raises(ConfigurationError, match="it cannot be undone, so it is at least R3"):
        write(irreversible=True, compensation_capability=None, risk_tier=RiskTier(2))


def test_reasons_for_one_tier_share_a_sentence() -> None:
    with pytest.raises(ConfigurationError) as caught:
        write(touches={Touches.RIGHT, Touches.CARE}, risk_tier=RiskTier(2),
              irreversible=True, compensation_capability=None)
    assert str(caught.value) == (
        "capability 'change': it touches care and right and cannot be undone, "
        "so it is at least R3"
    )


def test_undo() -> None:
    with pytest.raises(ConfigurationError, match="name the capability that puts it back"):
        write(compensation_capability="change")
    original = write(bindings=ArgumentBindings(subject="order_id"))
    for undo, remedy in [
        (write(id="undo", touches=Touches.NOTHING, compensation_capability=None), "name a write"),
        (write(id="undo", compensation_capability="change"), "bind a resource or items"),
    ]:
        with pytest.raises(ConfigurationError, match=remedy):
            CapabilityRegistry([original, undo]).freeze()


def test_amount_matches_money() -> None:
    with pytest.raises(ConfigurationError, match="an amount is bound, so it touches MONEY"):
        money(touches=Touches.RECORD)
    with pytest.raises(ConfigurationError, match="bind the amount"):
        write(touches=Touches.MONEY)


def test_money_needs_a_long_total_per_currency() -> None:
    for limits in [(), (replace(TOTAL, window=timedelta(days=29)),),
                   (Limit(TOTAL.scope, TOTAL.window, max_count=1),)]:
        with pytest.raises(ConfigurationError, match="money needs a total for each order_id"):
            money(limits=limits)
    currency = ArgumentSpec("currency", ArgumentType.ENUM, "Currency", choices=("USD", "EUR"))
    with pytest.raises(ConfigurationError, match=r"add Limit.*RESOURCE"):
        money(arguments=(ID, AMOUNT, currency),
              bindings=replace(PAY, currency="currency", fixed_currency=None),
              limits=(replace(TOTAL, currency="USD"),
                      replace(TOTAL, currency="EUR", window=timedelta(days=1))))
    person = ArgumentBindings(subject="order_id", amount="amount", fixed_currency="USD")
    with pytest.raises(ConfigurationError, match=r"add Limit.*SUBJECT"):
        money(bindings=person, limits=())
    assert money(bindings=person, limits=(replace(TOTAL, scope=LimitScope.SUBJECT),))


def test_each_kind_asks_a_person() -> None:
    assert money().asks_a_person
    for effect in Touches.RIGHT, Touches.CARE, Touches.SYSTEM:
        assert write(touches=effect).asks_a_person
    assert not write().asks_a_person
    with pytest.raises(ConfigurationError, match="bind the argument that says who receives it"):
        write(touches=Touches.MESSAGE)
    message = write(touches=Touches.MESSAGE, bindings=ArgumentBindings(destination="order_id"),
                    destinations={"O-1"})
    assert not message.asks_a_person
    note = ArgumentSpec("note", ArgumentType.STRING, "Note", text=Text.FOR_A_PERSON, max_length=10)
    assert replace(message, arguments=(ID, note)).asks_a_person


@pytest.mark.parametrize("name", ["say.notice", "memory.keep"])
def test_only_the_framework_can_use_reserved_names(name: str) -> None:
    with pytest.raises(ConfigurationError, match="reserved: choose another id"):
        write(id=name)


def test_lists() -> None:
    ids = replace(ID, type=ArgumentType.STRING_LIST)
    options = dict(arguments=(ids,), bindings=ArgumentBindings(items="order_id"),
                   max_items=2, reconciler=lambda *_: None)
    for change, remedy in [
        (dict(arguments=(ID,)), "required STRING_LIST with a pattern"),
        (dict(arguments=(replace(ids, required=False),)), "required STRING_LIST with a pattern"),
        (dict(arguments=(replace(ids, pattern=None),)), "required STRING_LIST with a pattern"),
        (dict(max_items=None), "set max_items"),
        (dict(max_items=0), "set max_items"),
        (dict(reconciler=None), "supply a reconciler"),
        (dict(outputs=(OutputSpec("count", OPEN),)), "remove the outputs"),
        (dict(touches=Touches.NOTHING), "bind items on a write"),
        (dict(bindings=replace(PAY, items="order_id")), "pay each one as its own action"),
    ]:
        with pytest.raises(ConfigurationError, match=remedy):
            write(**(options | change))
    cap = write(**options)
    given = {"order_id": ["O-3", "O-1"]}
    assert cap.normalise(given) == cap.as_written(given) == given
    for values, reason in [(["O-1", "O-1"], "duplicate_item"),
                           (["O-1", " O-1"], "validation_failed"),
                           (["O-1", "O-2", "O-3"], "too_many_items")]:
        with pytest.raises(ValidationFailed) as caught:
            cap.normalise({"order_id": values})
        assert caught.value.reason_code == reason


def test_compiled_is_private() -> None:
    from causeway.registry.capability import _FrameworkCapability

    with pytest.raises(TypeError):
        write(compiled=True)
    compiled = _FrameworkCapability(
        id="say.done", version="1", owner="team", domain="orders", summary="Order received",
        touches=Touches.MESSAGE, arguments=(ID,), bindings=ArgumentBindings(destination="order_id"),
        destinations={"O-1"}, irreversible=True, handler=lambda *_: CapabilityResult(),
        verifier=lambda *_: True,
    )
    assert compiled.compiled and not compiled.asks_a_person


def test_unbound_money_in_a_read() -> None:
    number = replace(AMOUNT, name="refund_amount")
    assert write(touches=Touches.NOTHING, arguments=(number,))
    with pytest.raises(ConfigurationError, match="looks like money: bind the amount"):
        write(arguments=(replace(number, minimum=0, maximum=10),))


def test_a_repeat_with_an_extra_item_cannot_match_the_approval() -> None:
    cap = write(
        arguments=(replace(ID, type=ArgumentType.STRING_LIST),),
        bindings=ArgumentBindings(items="order_id"), max_items=2, reconciler=lambda *_: None,
    )
    first = {"order_id": ["O-1", "O-2"]}
    repeated = {"order_id": ["O-2", "O-1", "O-2"]}
    assert cap.as_written(first) != cap.as_written(repeated)
    assert cap.as_written({"order_id": ["[id:b]", "[id:a]"]})["order_id"] == ["[id:b]", "[id:a]"]


@pytest.mark.parametrize("resource", [True, False])
def test_one_limit_for_each_currency(resource: bool) -> None:
    currency = ArgumentSpec("currency", ArgumentType.ENUM, "Currency", choices=("USD", "EUR"))
    scope = LimitScope.RESOURCE if resource else LimitScope.SUBJECT
    bindings = ArgumentBindings(
        resource="order_id" if resource else None, subject=None if resource else "order_id",
        amount="amount", currency="currency",
    )
    args = (ID, AMOUNT, currency)
    with pytest.raises(ConfigurationError) as caught:
        money(arguments=args, bindings=bindings, limits=())
    advice = ", ".join(
        f"Limit(LimitScope.{scope.name}, timedelta(days=365), max_amount=Decimal('1'), "
        f"currency='{code}')" for code in ("EUR", "USD")
    )
    assert f"money needs a total for each order_id: add {advice}" in str(caught.value)
    limits = (
        Limit(scope, timedelta(days=365), max_amount=Decimal('1'), currency='EUR'),
        Limit(scope, timedelta(days=365), max_amount=Decimal('1'), currency='USD'),
    )
    assert money(arguments=args, bindings=bindings, limits=limits)


def test_all_problems_together() -> None:
    with pytest.raises(ConfigurationError) as caught:
        Capability(
            id="broken", version="1", domain="orders", owner="team", summary="Change an order",
            arguments=(replace(ID, pattern=None),), risk_tier=RiskTier(3),
            bindings=ArgumentBindings(resource="absent"), compensation_capability="broken",
            outputs=(OutputSpec("total", False),),
        )
    for problem in (
        "say what it touches: touches=Touches.NOTHING", "give it a pattern if it is an id",
        "say who may read 'total'", "resource is bound to unknown argument 'absent'",
        "a handler is missing", "a side effect needs a verifier", "name who can approve",
        "name the capability that puts it back",
    ):
        assert problem in str(caught.value)
    assert "a read touches NOTHING alone" not in str(caught.value)


def test_one_day_is_too_short() -> None:
    with pytest.raises(ConfigurationError, match=r"add Limit.*timedelta\(days=365\)"):
        money(limits=(replace(TOTAL, window=timedelta(days=1)),))


def test_one_item() -> None:
    cap = write(
        arguments=(replace(ID, type=ArgumentType.STRING_LIST),),
        bindings=ArgumentBindings(items="order_id"), max_items=1, reconciler=lambda *_: None,
    )
    assert cap.normalise({"order_id": ["O-1"]}) == {"order_id": ["O-1"]}


def test_unknown_effect_is_not_a_read() -> None:
    with pytest.raises(ConfigurationError) as caught:
        Capability(
            id="orders", version="1", domain="orders", owner="team", summary="Change orders",
            arguments=(replace(ID, type=ArgumentType.STRING_LIST),),
            bindings=ArgumentBindings(items="order_id"),
        )
    assert "say what it touches" in str(caught.value)
    assert "set max_items" in str(caught.value)
    assert "a read cannot run a list" not in str(caught.value)


@pytest.mark.parametrize("kind", [ArgumentType.INTEGER, ArgumentType.DECIMAL])
def test_effect_bounds(kind: ArgumentType) -> None:
    number = ArgumentSpec("version", kind, "Version")
    with pytest.raises(ConfigurationError, match=r"version.*minimum.*maximum"):
        write(arguments=(number,))
    for low, high in [(1, 0), (False, 5), (0, Decimal("NaN")), (0, None)]:
        with pytest.raises(ConfigurationError, match=r"minimum.*maximum"):
            write(arguments=(replace(number, minimum=low, maximum=high),))
    cap = write(arguments=(replace(number, minimum=-2, maximum=3),))
    for value in (-2, 3):
        assert cap.normalise({"version": value}) == {"version": value}
    for value in (-3, 4):
        with pytest.raises(ValidationFailed, match=r"use .*between -2 and 3"):
            cap.normalise({"version": value})


def test_message_parts() -> None:
    message = write(touches=Touches.MESSAGE, bindings=ArgumentBindings(destination="order_id"),
                    destinations={"O-1"})
    for part in (replace(ID, name="account"), ArgumentSpec("urgent", ArgumentType.BOOLEAN, "Now"),
                 ArgumentSpec("line", ArgumentType.ENUM, "Words", choices=("Pay now",))):
        assert replace(message, arguments=(ID, part)).asks_a_person
    account = replace(ID, name="account", resolves="account.of_customer")
    assert not replace(message, arguments=(ID, account)).asks_a_person


@pytest.mark.parametrize("choices", [("USD",), ("USD", "KWD")])
def test_currency_menu(choices: tuple[str, ...]) -> None:
    code = ArgumentSpec("code", ArgumentType.ENUM, "Currency", choices=choices)
    with pytest.raises(ConfigurationError, match=r"currency.*choices.*currencies"):
        money(arguments=(ID, AMOUNT, code), currencies=frozenset({"KWD"}),
              bindings=replace(PAY, fixed_currency=None, currency="code"))
    with pytest.raises(ConfigurationError, match=r"fixed_currency.*currencies"):
        money(currencies=frozenset({"KWD"}))


def test_only_the_chosen_currency_needs_a_limit() -> None:
    codes = frozenset({"USD", "EUR"})
    assert money(currencies=codes)
    code = ArgumentSpec("code", ArgumentType.ENUM, "Currency", choices=("USD",))
    assert money(arguments=(ID, AMOUNT, code), currencies=codes,
                 bindings=replace(PAY, fixed_currency=None, currency="code"))


def test_no_blank_currency() -> None:
    code = ArgumentSpec("code", ArgumentType.ENUM, "Currency", choices=(" ",))
    with pytest.raises(ConfigurationError, match=r"currency.*nonempty"):
        money(arguments=(ID, AMOUNT, code),
              bindings=replace(PAY, fixed_currency=None, currency="code"))
    with pytest.raises(ConfigurationError, match=r"fixed_currency.*nonempty"):
        money(bindings=replace(PAY, fixed_currency=" "))


def test_no_text_as_message_ids() -> None:
    words = replace(ID, text=Text.FOR_A_PERSON, pattern=".*", max_length=100)
    with pytest.raises(ConfigurationError, match="prose: bind a typed identifier"):
        write(touches=Touches.MESSAGE, arguments=(words,),
              bindings=ArgumentBindings(destination=words.name), destinations={"portal"})


def test_measurement() -> None:
    arg = ArgumentSpec("value", ArgumentType.DECIMAL, "Temperature in Celsius",
                       minimum=Decimal(30), maximum=Decimal(45))
    read = write(touches=Touches.NOTHING, arguments=(arg,))
    assert read.normalise({"value": "37.2"}) == {"value": Decimal("37.2")}


def test_money_needs_a_reconciler() -> None:
    with pytest.raises(ConfigurationError, match=r"MONEY.*reconciler=.*None"):
        money(reconciler=None)
    money(reconciler=lambda *_: None)


def test_message_resource_needs_a_record() -> None:
    channel = ArgumentSpec("channel", ArgumentType.ENUM, "Where", choices=("portal",))
    message = write(touches=Touches.MESSAGE, arguments=(ID, channel),
                    bindings=ArgumentBindings(resource="order_id", destination="channel"))
    assert message.asks_a_person
    checked = replace(ID, resolves="order.exists")
    assert not replace(message, arguments=(checked, channel)).asks_a_person


def test_an_undo_binds_the_person_its_action_binds() -> None:
    original = write(bindings=ArgumentBindings(subject="order_id"))
    undo = write(id="undo", irreversible=True, compensation_capability=None,
                 bindings=ArgumentBindings(resource="order_id"))
    with pytest.raises(ConfigurationError, match="change: undo binds no subject: bind order_id"):
        CapabilityRegistry([original, undo]).freeze()


def test_message_resource_is_the_subject() -> None:
    from causeway.contracts.labels import LabelScheme
    from causeway.policy.people import built_in_reasons

    who = ArgumentSpec("customer", ArgumentType.STRING, "Customer", pattern="C-[0-9]+")
    channel = ArgumentSpec("channel", ArgumentType.ENUM, "Where", choices=("portal",))
    message = write(
        touches=Touches.MESSAGE, arguments=(who, channel),
        bindings=ArgumentBindings(subject="customer", resource="customer", destination="channel"),
        limits=(Limit(LimitScope.RESOURCE, timedelta(days=1), max_count=1),),
    )
    assert not message.unchecked_resource and not message.asks_a_person
    assert not built_in_reasons(message, LabelScheme(), ())
    separate = replace(message, arguments=(who, channel, ID),
                       bindings=replace(message.bindings, resource="order_id"))
    assert separate.asks_a_person
    assert "resolves=" in built_in_reasons(separate, LabelScheme(), ())[0]


def test_resolving_the_resource_cannot_undo_a_message() -> None:
    from causeway.contracts.labels import LabelScheme
    from causeway.policy.people import built_in_reasons

    channel = ArgumentSpec("channel", ArgumentType.ENUM, "Where", choices=("portal",))
    message = write(
        touches=Touches.MESSAGE, arguments=(ID, channel),
        bindings=ArgumentBindings(resource="order_id", destination="channel"),
        irreversible=True, compensation_capability=None,
    )
    assert "cannot be undone" in built_in_reasons(message, LabelScheme(), ())[0]

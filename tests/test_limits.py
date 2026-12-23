"""A cumulative limit has to be able to limit something."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.risk import RiskTier
from causeway.errors import ConfigurationError
from causeway.registry.capability import (
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
)
from causeway.stores import MemoryStore
from guard_kit import LEND, REFUND, Desk


@pytest.mark.parametrize(
    "values",
    [
        {"window": timedelta(0), "max_count": 1},
        {"window": -timedelta(days=1), "max_count": 1},
        {"max_count": 0},
        {"max_count": -1},
        {"max_amount": Decimal("0")},
        {"max_amount": Decimal("-5")},
        {"max_amount": Decimal("NaN")},
        {"max_amount": Decimal("10"), "max_count": 0},
        {"max_count": 2, "currency": "EUR"},
        {"max_amount": Decimal("10"), "max_count": 2, "currency": "EUR"},
    ],
)
def test_a_limit_that_limits_nothing_is_refused(values: dict[str, Any]) -> None:
    with pytest.raises(ConfigurationError):
        Limit(**{"scope": LimitScope.PRINCIPAL, "window": timedelta(days=1), **values})


def pays(currency: ArgumentSpec, **changes: Any) -> Capability:
    values: dict[str, Any] = {
        "id": "pay",
        "version": "1",
        "owner": "Treasurer",
        "domain": "lending",
        "summary": "Pay",
        "risk_tier": RiskTier.R2_REVERSIBLE_WRITE,
        "irreversible": True,
        "arguments": (ArgumentSpec("amount", ArgumentType.DECIMAL, "Amount"), currency),
        "handler": lambda intent, grant: CapabilityResult({}),
        "verifier": lambda intent, result: True,
        "bindings": ArgumentBindings(amount="amount", currency="currency"),
        "limits": (Limit(LimitScope.PRINCIPAL, timedelta(days=1), max_amount=Decimal("100")),),
        **changes,
    }
    return Capability(**values)


def named(kind: ArgumentType, *choices: str, **more: Any) -> ArgumentSpec:
    return ArgumentSpec("currency", kind, "Currency", choices=choices, **more)


@pytest.mark.parametrize(
    "currency",
    [
        named(ArgumentType.STRING),
        named(ArgumentType.STRING, "USD"),  # a string argument does not check its choices
        named(ArgumentType.STRING, pattern="[A-Za-z]{3}"),
        named(ArgumentType.ENUM, "USD", "usd"),
    ],
)
def test_a_currency_comes_from_a_closed_list(currency: ArgumentSpec) -> None:
    """Every spelling has its own total, so an open list has as many limits as spellings."""
    with pytest.raises(ConfigurationError, match="carries the currency"):
        pays(currency)


def test_a_closed_list_of_currencies_is_accepted() -> None:
    each = tuple(per_day("100", currency) for currency in ("USD", "EUR"))
    pays(named(ArgumentType.ENUM, "USD", "EUR"), limits=each)
    with pytest.raises(ConfigurationError, match="carries the currency"):
        pays(named(ArgumentType.STRING), currencies=frozenset({"USD", "Usd"}))
    # Policy compares a stated currency with this list exactly, so it is a closed list too.
    pays(named(ArgumentType.STRING), currencies=frozenset({"USD", "EUR"}), limits=each)


def per_day(amount: str, currency: str | None = None) -> Limit:
    return Limit(
        LimitScope.PRINCIPAL, timedelta(days=1), max_amount=Decimal(amount), currency=currency
    )


@pytest.mark.parametrize(
    ("limits", "why"),
    [
        ((per_day("100"),), "must name its currency"),
        ((per_day("100", "USD"),), "covers \\['EUR'\\]"),
        ((per_day("1", "USD"), per_day("1", "EUR"), per_day("1", "GBP")), "does not use"),
    ],
)
def test_one_amount_limit_is_not_a_limit_in_each_currency(
    limits: tuple[Limit, ...], why: str
) -> None:
    with pytest.raises(ConfigurationError, match=why):
        pays(named(ArgumentType.ENUM, "USD", "EUR"), limits=limits)


def test_each_currency_has_the_limit_that_names_it() -> None:
    def change(item: Capability) -> Capability:
        if item.id != "lend_tool":
            return item
        limits = tuple(
            Limit(LimitScope.SUBJECT, timedelta(days=1), max_amount=Decimal(top), currency=name)
            for name, top in (("EUR", 100), ("USD", 10))
        )
        return replace(
            item,
            arguments=(
                *item.arguments,
                ArgumentSpec("amount", ArgumentType.DECIMAL, "Deposit"),
                named(ArgumentType.ENUM, "EUR", "USD"),
            ),
            bindings=replace(item.bindings, amount="amount", currency="currency"),
            limits=limits,
        )

    desk = Desk(MemoryStore(), change=change)
    run = desk.run()

    def pay(amount: str, currency: str) -> Any:
        given = {**LEND, "amount": amount, "currency": currency}
        return run.act("lend_tool", given, key=f"{amount}-{currency}")

    pay("90", "EUR")
    pay("9", "USD")
    assert desk.refused(lambda: pay("11", "EUR")) == "limit_reached"
    assert desk.refused(lambda: pay("2", "USD")) == "limit_reached"
    pay("10", "EUR")


def test_nobody_is_asked_to_approve_what_the_limit_will_refuse() -> None:
    """The question used to be added up with 28 digits and the start with 60, so an amount
    that long was approved first and refused afterwards."""

    def exact(item: Capability) -> Capability:
        top = Decimal("1") + Decimal("1E-27")
        bound = Limit(LimitScope.SUBJECT, timedelta(days=1), max_amount=top)
        return replace(item, limits=(bound,)) if item.id == "refund_deposit" else item

    desk = Desk(MemoryStore(), change=exact)
    _, pause = desk.approved(arguments={**REFUND, "amount": "1"}, key="k-1")
    desk.resume(pause)
    sliver = {**REFUND, "amount": "0.0000000000000000000000000014"}
    run = desk.run()
    assert desk.refused(lambda: run.act("refund_deposit", sliver, key="k-2")) == "limit_reached"
    assert desk.platform.approvals.pending() == ()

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
from guard_kit import REFUND, Desk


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
    pays(named(ArgumentType.ENUM, "USD", "EUR"))
    with pytest.raises(ConfigurationError, match="carries the currency"):
        pays(named(ArgumentType.STRING), currencies=frozenset({"USD", "Usd"}))
    # Policy compares a stated currency with this list exactly, so it is a closed list too.
    pays(named(ArgumentType.STRING), currencies=frozenset({"USD", "EUR"}))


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

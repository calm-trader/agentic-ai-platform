"""A cumulative limit has to be able to limit something."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from causeway.contracts.human import ApprovalRequirement
from causeway.contracts.limits import Limit, LimitCheck, LimitScope
from causeway.contracts.risk import RiskTier, Touches
from causeway.errors import ApprovalRequired, ConfigurationError, PolicyDenied
from causeway.evidence import events
from causeway.registry.capability import (
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
)
from causeway.stores import MemoryStore
from guard_kit import AUDITOR, LEND, NOTICE, REFUND, Desk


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
        "touches": Touches.MONEY, "reconciler": lambda *_: None,
        "risk_tier": RiskTier.R3_CUSTOMER_IMPACT,
        "approval": ApprovalRequirement("payments", frozenset({"supervisor"})),
        "irreversible": True,
        "arguments": (
            ArgumentSpec("account", ArgumentType.STRING, "Account", pattern=r"A-\d+"),
            ArgumentSpec("amount", ArgumentType.DECIMAL, "Amount"),
            currency,
        ),
        "handler": lambda intent, grant: CapabilityResult({}),
        "verifier": lambda intent, result: True,
        "bindings": ArgumentBindings(resource="account", amount="amount", currency="currency"),
        "limits": (Limit(LimitScope.RESOURCE, timedelta(days=30), max_amount=Decimal("100")),),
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
    each = tuple(per_month("100", currency) for currency in ("USD", "EUR"))
    pays(named(ArgumentType.ENUM, "USD", "EUR"), limits=each)
    with pytest.raises(ConfigurationError, match="carries the currency"):
        pays(named(ArgumentType.STRING, pattern="[A-Z]{3}"), currencies=frozenset({"USD", "Usd"}))
    # Policy compares a stated currency with this list exactly, so it is a closed list too.
    pays(
        named(ArgumentType.STRING, pattern="[A-Z]{3}"),
        currencies=frozenset({"USD", "EUR"}), limits=each,
    )


def per_month(amount: str, currency: str | None = None) -> Limit:
    return Limit(
        LimitScope.RESOURCE, timedelta(days=30), max_amount=Decimal(amount), currency=currency
    )


def test_only_the_record_names_the_count_limit(store: Any) -> None:
    desk = Desk(store)
    run = desk.run()
    for n in range(3):
        run.act("lend_tool", LEND, key=f"k-{n}")
    with pytest.raises(PolicyDenied) as denied:
        run.act("lend_tool", LEND, key="k-3")
    assert str(denied.value) == denied.value.reason_code == "limit_reached"
    event, = desk.events(events.POLICY_DENIED)
    assert event.payload == {"public_code": "limit_reached", "retryable": False}
    detail = store.protected(event.protected_ref, reader=AUDITOR, reason="test")
    assert detail["detail"] == "subject count limit reached: max_count=3 over 1 day"


@pytest.mark.parametrize(
    ("limits", "why"),
    [
        ((per_month("100"),), "must name its currency"),
        ((per_month("100", "USD"),), "covers \\['EUR'\\]"),
        ((per_month("1", "USD"), per_month("1", "EUR"), per_month("1", "GBP")), "does not use"),
    ],
)
def test_one_amount_limit_is_not_a_limit_in_each_currency(
    limits: tuple[Limit, ...], why: str
) -> None:
    with pytest.raises(ConfigurationError, match=why):
        pays(named(ArgumentType.ENUM, "USD", "EUR"), limits=limits)


@pytest.mark.parametrize("scope", [LimitScope.SUBJECT, LimitScope.RESOURCE])
def test_each_currency_has_the_limit_that_names_it(scope: LimitScope) -> None:
    def change(item: Capability) -> Capability:
        if item.id != "lend_tool":
            return item
        amounts = (("EUR", 100), ("USD", 10))
        limits = tuple(per_month(str(top), name) for name, top in amounts)
        if scope is LimitScope.SUBJECT:
            # A payment still needs a resource total. Leave room to hit the daily limit first.
            limits = tuple(per_month("500", name) for name, _ in amounts) + tuple(
                Limit(scope, timedelta(days=1), max_amount=Decimal(top), currency=name)
                for name, top in amounts
            )
        return replace(
            item,
            arguments=(
                *item.arguments,
                ArgumentSpec("amount", ArgumentType.DECIMAL, "Deposit"),
                named(ArgumentType.ENUM, "EUR", "USD"),
            ),
            touches=Touches.MONEY,
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
            bindings=replace(item.bindings, amount="amount", currency="currency"),
            limits=limits,
        )

    desk = Desk(MemoryStore(), change=change)
    run = desk.run()

    def pay(amount: str, currency: str) -> Any:
        given = {**LEND, "amount": amount, "currency": currency}
        key = f"{amount}-{currency}"
        with pytest.raises(ApprovalRequired) as asked:
            run.act("lend_tool", given, key=key)
        desk.vote(asked.value.approval_id)
        return run.act("lend_tool", given, key=key)

    pay("90", "EUR")
    pay("9", "USD")
    assert desk.refused(lambda: pay("11", "EUR")) == "limit_reached"
    assert desk.refused(lambda: pay("2", "USD")) == "limit_reached"
    event = desk.events(events.POLICY_DENIED)[-1]
    detail = desk.store.protected(event.protected_ref or "", reader=AUDITOR, reason="test")
    window = "1 day" if scope is LimitScope.SUBJECT else "30 days"
    assert detail["detail"] == f"{scope} amount limit reached: max_amount=10 USD over {window}"
    pay("10", "EUR")


def test_nobody_is_asked_to_approve_what_the_limit_will_refuse() -> None:
    """The question used to be added up with 28 digits and the start with 60, so an amount
    that long was approved first and refused afterwards."""

    def exact(item: Capability) -> Capability:
        top = Decimal("1") + Decimal("1E-27")
        bound = Limit(LimitScope.SUBJECT, timedelta(days=1), max_amount=top)
        if item.id == "refund_deposit":
            return replace(item, limits=(bound, item.limits[1]),
                           bindings=replace(item.bindings, fixed_currency="TOK"))
        return item

    desk = Desk(MemoryStore(), change=exact)
    _, pause = desk.approved(arguments={**REFUND, "amount": "1"}, key="k-1")
    desk.resume(pause)
    sliver = {**REFUND, "amount": "0.0000000000000000000000000014"}
    run = desk.run()
    assert desk.refused(lambda: run.act("refund_deposit", sliver, key="k-2")) == "limit_reached"
    assert desk.queue() == ()


def test_one_total_per_record(store: Any) -> None:
    def order(cap: Capability) -> Capability:
        if cap.id != "refund_deposit":
            return cap
        return replace(
            cap, bindings=replace(cap.bindings, resource="order"),
            arguments=(*cap.arguments, ArgumentSpec(
                "order", ArgumentType.STRING, "Order", pattern=r"[Oo]-\d+-\d+"
            )),
            limits=(per_month("80", "EUR"),),
        )

    desk = Desk(store, change=order)
    for number in ("O-7-00", "o-07-0"):
        desk.resume(desk.approved(arguments=dict(REFUND, order=number), key=number)[1])
        assert desk.library.grants[-1].resource == number
    assert desk.refused(lambda: desk.run().act(
        "refund_deposit", dict(REFUND, order="O-007-000"), key="more"
    )) == "limit_reached"


@pytest.mark.parametrize("resource", [True, False])
def test_payment_waits_for_an_open_outcome(store: Any, resource: bool) -> None:
    from causeway.errors import OutcomeUnknown
    from guard_kit import OTHER_CLERK, raising

    def change(cap: Capability) -> Capability:
        if resource or cap.id != "refund_deposit":
            return cap
        return replace(cap, bindings=replace(cap.bindings, resource=None),
                       conflicts_with=frozenset(),
                       limits=(Limit(LimitScope.SUBJECT, timedelta(days=365),
                                     max_amount=Decimal(500)),))

    desk = Desk(store, change=change)
    _, first = desk.approved()
    desk.library.after = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown):
        desk.resume(first)
    desk.library.after = lambda: None
    args = dict(REFUND, amount="20" if resource else "40")
    other = desk.run(OTHER_CLERK)
    assert desk.refused(lambda: other.act("refund_deposit", args, key="other")) == "outcome_open"
    assert not desk.queue()
    _, review = desk.waiting("send_notice", NOTICE, key="notice")
    packet = store.approval(review.approval_id)[0].packet
    assert f"Open outcome: refund_deposit unknown ({first.action_id})" in packet.facts
    denied = desk.events(events.POLICY_DENIED)[-1]
    detail = store.protected(denied.protected_ref, reader=AUDITOR, reason="review")
    assert "reconcile the earlier payment" in detail["detail"]
    assert desk.guard.reconcile(first.action_id).verified
    desk.resume(desk.approved(key="third")[1])
    assert len(desk.library.landed) == 2


def test_only_an_open_payment_holds_its_currency(store: Any) -> None:
    from causeway.errors import OutcomeUnknown

    def change(cap: Capability) -> Capability:
        if cap.id != "refund_deposit":
            return cap
        return replace(
            cap, arguments=(*cap.arguments, named(ArgumentType.ENUM, "EUR", "USD")),
            bindings=replace(cap.bindings, currency="currency", fixed_currency=None),
            limits=tuple(per_month("80", unit) for unit in ("EUR", "USD")),
        )

    desk = Desk(store, change=change)
    euro = dict(REFUND, currency="EUR")
    _, first = desk.approved(arguments=euro)
    desk.library.confirms = False
    with pytest.raises(OutcomeUnknown):
        desk.resume(first)
    desk.library.confirms = True
    desk.resume(desk.approved(arguments=dict(REFUND, currency="USD"), key="usd")[1])
    assert desk.refused(lambda: desk.run().act("refund_deposit", euro, key="eur")) == (
        "outcome_open"
    )
    assert len(desk.library.landed) == 2

    with pytest.raises(OutcomeUnknown, match="landed"):
        desk.guard.reconcile(first.action_id)
    intent = store.action(first.action_id).intent
    assert desk.platform.approvals._doubts(intent) == ()
    check = LimitCheck(per_month("80", "EUR"), intent.tenant, None, intent.resource, None, "EUR")
    assert store.spend([check], now=desk.now)[intent.resource][0] == Decimal("40")
    _, next_payment = desk.approved(arguments=euro, key="later")
    packet = store.approval(next_payment.approval_id)[0].packet
    assert f"Paid out, not confirmed: refund_deposit ({first.action_id})" in packet.facts
    assert all(next_payment.action_id not in fact for fact in packet.facts)
    assert desk.resume(next_payment).verified
    assert desk.refused(lambda: desk.run().act(
        "refund_deposit", euro, key="too-much"
    )) == "limit_reached"
    assert len(desk.library.landed) == 3


def test_a_landed_payment_allows_its_undo(store: Any) -> None:
    from causeway.errors import OutcomeUnknown
    from guard_kit import ToolLibrary, tool_capabilities

    library = ToolLibrary()
    refund = next(c for c in tool_capabilities(library) if c.id == "refund_deposit")

    def change(cap: Capability) -> Capability:
        if cap.id == "refund_deposit":
            return replace(cap, irreversible=False, compensation_capability="take_back")
        if cap.id == "take_back":
            return replace(refund, id="take_back", summary="Undo a refund")
        return cap

    desk = Desk(store, library, change=change)
    library.confirms = False
    _, first = desk.approved()
    with pytest.raises(OutcomeUnknown):
        desk.resume(first)
    with pytest.raises(OutcomeUnknown, match="landed"):
        desk.guard.reconcile(first.action_id)
    library.confirms = True
    _, undo = desk.approved("take_back", REFUND, key="undo")
    assert desk.resume(undo).verified
    assert library.did("take_back") == 1


def test_premature_vote(desk: Desk) -> None:
    from causeway.errors import OutcomeUnknown
    from guard_kit import raising

    _, first = desk.approved(arguments=dict(REFUND, amount="7.25"))
    desk.library.after = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown):
        desk.resume(first)
    args = dict(REFUND, amount="5.25")
    assert desk.refused(lambda: desk.run().act("refund_deposit", args, key="two")) == (
        "outcome_open"
    )
    assert not desk.queue() and len(desk.library.landed) == 1


def test_unreachable_threshold() -> None:
    from causeway.contracts.facts import FactCondition
    from causeway.errors import ProfileViolation
    from causeway.policy import Rule, RuleEffect
    from guard_kit import fields_only

    def small(cap: Capability) -> Capability:
        amount = replace(cap.arguments[1], minimum=Decimal("0.01"), maximum=Decimal("10"))
        return replace(cap, arguments=(cap.arguments[0], amount))

    rule = Rule("large", RuleEffect.REQUIRE, capabilities=frozenset({"refund_deposit"}),
                amount_over=Decimal("10"), facts=(FactCondition("large.authorized"),))
    change = fields_only("refund_deposit", small)
    Desk(MemoryStore(), rules=(rule,), change=change)
    with pytest.raises(ProfileViolation, match=r"large\.authorized"):
        Desk(MemoryStore(), rules=(replace(rule, amount_over=Decimal("9")),), change=change)


def test_doubt_after_vote(desk: Desk) -> None:
    from causeway.errors import OutcomeUnknown
    from guard_kit import raising

    _, first = desk.approved()
    _, second = desk.approved(key="second")
    desk.library.after = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown):
        desk.resume(first)
    assert desk.refused(lambda: desk.resume(second)) == "outcome_open"
    assert len(desk.library.landed) == 1


def test_amount_floor() -> None:
    from causeway.contracts.facts import FactCondition
    from causeway.policy import Rule, RuleEffect
    from guard_kit import fields_only

    def small(cap: Capability) -> Capability:
        amount = replace(cap.arguments[1], minimum=10, maximum=20)
        return replace(cap, arguments=(cap.arguments[0], amount))

    names = frozenset({"refund_deposit"})
    stop = Rule("stop", RuleEffect.DENY, capabilities=names, amount_over=Decimal(9))
    ask = Rule("ask", RuleEffect.REQUIRE, capabilities=names,
               facts=(FactCondition("large.authorized"),))
    Desk(MemoryStore(), rules=(ask, stop), change=fields_only("refund_deposit", small))


def returns(store: Any, top: str, *more: Limit, reciprocal: bool = True) -> Desk:
    from guard_kit import ToolLibrary, tool_capabilities

    library = ToolLibrary()
    refund = next(c for c in tool_capabilities(library) if c.id == "refund_deposit")

    def change(cap: Capability) -> Capability:
        if cap.id == "refund_deposit":
            return replace(cap, irreversible=False, compensation_capability="take_back",
                           limits=(per_month("100"),))
        if cap.id == "take_back":
            return replace(refund, id=cap.id, irreversible=not reciprocal,
                           compensation_capability=refund.id if reciprocal else None,
                           limits=(per_month(top), *more))
        return cap

    return Desk(store, library, change=change)


@pytest.mark.parametrize("top", ["100", "1000"])
def test_a_return_frees_only_what_came_back(store: Any, top: str) -> None:
    desk = returns(store, top)

    def move(cap: str, amount: int, key: str) -> None:
        _, pause = desk.approved(cap, dict(REFUND, amount=str(amount)), key=key)
        assert desk.resume(pause).verified

    move("refund_deposit", 60, "paid")
    move("take_back", 60, "returned")
    assert desk.refused(lambda: desk.run().act("take_back", REFUND, key="extra")) == "limit_reached"
    move("refund_deposit", 40, "correct")
    move("refund_deposit", 60, "more")
    move("take_back", 10, "partial")
    assert desk.refused(lambda: desk.run().act(
        "refund_deposit", dict(REFUND, amount="11"), key="over"
    )) == "limit_reached"
    move("refund_deposit", 10, "exact")
    check = LimitCheck(per_month("100"), desk.run().tenant, None, "M-1001", None, "EUR")
    assert store.spend([check], now=desk.now)[check.key] == (Decimal(100), 6)


def test_two_approved_returns_cannot_take_the_same_payment(store: Any) -> None:
    desk = returns(store, "1000", reciprocal=False)
    assert desk.refused(lambda: desk.run().act("take_back", REFUND, key="early")) == "limit_reached"
    event = desk.events(events.POLICY_DENIED)[-1]
    detail = store.protected(event.protected_ref, reader=AUDITOR, reason="test")
    assert "check earlier returns and reduce the amount" in detail["detail"]
    desk.resume(desk.approved()[1])
    _, one = desk.approved("take_back", REFUND, key="one")
    _, two = desk.approved("take_back", REFUND, key="two")
    assert desk.resume(one).verified
    assert desk.refused(lambda: desk.resume(two)) == "limit_reached"


@pytest.mark.parametrize("scope", [LimitScope.SUBJECT, LimitScope.PRINCIPAL, LimitScope.TENANT])
def test_a_return_still_has_its_own_ceiling(store: Any, scope: LimitScope) -> None:
    daily = Limit(scope, timedelta(days=1), max_amount=Decimal(50))
    desk = returns(store, "1000", daily, reciprocal=False)
    desk.resume(desk.approved(arguments=dict(REFUND, amount="60"))[1])
    back = dict(REFUND, amount="30")
    desk.resume(desk.approved("take_back", back, key="one")[1])
    assert desk.refused(lambda: desk.run().act("take_back", back, key="two")) == "limit_reached"
    desk.resume(desk.approved("take_back", dict(REFUND, amount="20"), key="rest")[1])


def test_a_renamed_return_still_frees_the_payment(store: Any) -> None:
    from test_repeats import rename

    desk = returns(store, "1000", reciprocal=False)
    desk.resume(desk.approved(arguments=dict(REFUND, amount="60"))[1])
    rename(desk, take_back="give_back", refund_deposit="repay")

    def move(cap: str, amount: int, key: str) -> Any:
        run = desk.run(capabilities=desk.platform.registry.ids())
        _, pause = desk.approved(cap, dict(REFUND, amount=str(amount)), run=run, key=key)
        return desk.resume(pause)

    assert desk.refused(lambda: move("repay", 50, "early")) == "limit_reached"
    assert move("give_back", 40, "back").verified
    assert desk.refused(lambda: move("give_back", 21, "much")) == "limit_reached"
    assert move("give_back", 20, "rest").verified
    assert move("repay", 50, "now").verified


def quantity(cap: Capability) -> Capability:
    if cap.id not in {"lend_tool", "take_back"}:
        return cap
    limits = ()
    if cap.id == "lend_tool":
        limits = (Limit(LimitScope.RESOURCE, timedelta(days=30), max_count=3,
                        max_total=40, of="quantity"),)
    return replace(cap, arguments=(*cap.arguments[:2], ArgumentSpec(
        "quantity", ArgumentType.INTEGER, "Units", minimum=1, maximum=20,
    )), limits=limits)


def test_split_quantity(store: Any) -> None:
    from causeway.adapters.tools import dispatch

    desk = Desk(store, change=quantity)
    args = dict(member_id="M-1001", tool_id="T-042", quantity=20)
    for key in ("first", "second"):
        dispatch(desk.run(), "lend_tool", args, key=key)
    assert desk.library.did("lend_tool") == 2
    answer = dispatch(desk.run(), "lend_tool", args, key="over")
    assert answer.get("code") == "limit_reached", answer
    event = desk.events(events.POLICY_DENIED)[-1]
    detail = store.protected(event.protected_ref, reader=AUDITOR, reason="test")
    assert "max_total=40 over 30 days: reduce the quantity or wait" in detail["detail"]
    desk.run().act("take_back", dict(args, quantity=5), key="return")
    assert desk.refused(lambda: desk.run().act(
        "lend_tool", dict(args, quantity=6), key="six"
    )) == "limit_reached"
    desk.run().act("lend_tool", dict(args, quantity=5), key="five")
    desk.run().act("take_back", args, key="back")
    assert desk.refused(lambda: desk.run().act("lend_tool", args, key="fourth")) == "limit_reached"


def test_quantity_must_be_a_bounded_integer() -> None:
    for name in ("amount", "account", "missing"):
        with pytest.raises(ConfigurationError, match="name a required bounded INTEGER"):
            pays(named(ArgumentType.ENUM, "EUR"), limits=(
                per_month("100"), Limit(LimitScope.RESOURCE, timedelta(days=1),
                                        max_total=40, of=name),
            ))


def test_an_unverified_return_does_not_free_money(store: Any) -> None:
    from causeway.errors import OutcomeUnknown

    desk = returns(store, "1000", reciprocal=False)
    desk.resume(desk.approved(arguments=dict(REFUND, amount="60"))[1])
    desk.library.confirms = False
    with pytest.raises(OutcomeUnknown):
        desk.resume(desk.approved("take_back", REFUND, key="back")[1])
    check = LimitCheck(per_month("100"), desk.run().tenant, None, "M-1001", None, "EUR")
    assert store.spend([check], now=desk.now)[check.key] == (Decimal(60), 2)


def test_return_in_a_new_window_cannot_free_another_payment(store: Any) -> None:
    desk = returns(store, "100")
    desk.resume(desk.approved(arguments=dict(REFUND, amount="60"))[1])
    desk.wait(days=31)
    desk.resume(desk.approved("take_back", dict(REFUND, amount="60"), key="return")[1])
    for key in ("a", "b"):
        desk.resume(desk.approved(key=key)[1])
    reason = desk.refused(lambda: desk.run().act("refund_deposit", REFUND, key="c"))
    assert reason == "limit_reached"


@pytest.mark.parametrize("bad", [
    {"max_total": 1}, {"of": "quantity"}, {"max_total": 0, "of": "quantity"},
    {"max_total": True, "of": "quantity"}, {"max_total": 10, "of": " "},
])
def test_a_quantity_limit_needs_both_parts(bad: dict[str, Any]) -> None:
    with pytest.raises(ConfigurationError, match='write max_total=40, of="quantity"'):
        Limit(LimitScope.RESOURCE, timedelta(days=1), **bad)


def test_plain_payments_need_no_history(monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.contracts.store import ActionRecord, ActionStatus
    from causeway.stores import codec
    from store_helpers import NOW, begin, check, move, proposed, receipt_for, record, started

    store = MemoryStore()
    for n in range(12):
        tag = f"{n:064x}"
        item = replace(record(subject=f"member-{n}"), compensation="return", subject_tag=tag)
        store.create_action(item, proposed(item))
        begin(store, item, event=replace(started(item), subject_ref=tag))
        move(store, item, ActionStatus.SUCCEEDED, was=ActionStatus.STARTED,
             receipt=receipt_for(item))

    loads = codec.loads
    reads = []

    def counted(text: str, kind: Any) -> Any:
        if kind is ActionRecord:
            reads.append(text)
        return loads(text, kind)

    monkeypatch.setattr(codec, "loads", counted)
    for scope in LimitScope.PRINCIPAL, LimitScope.TENANT:
        limit = check(item, scope, max_amount=Decimal(500))
        assert store.spend([limit], now=NOW)[limit.key] == (Decimal("481.20"), 12)
    assert not reads


@pytest.mark.parametrize("reciprocal", [False, True])
def test_spend_matches_full_history(reciprocal: bool) -> None:
    from random import Random

    from causeway.contracts.store import ActionStatus, net_total
    from causeway.errors import LimitReached
    from store_helpers import (
        NOW,
        SIGNER,
        begin,
        check,
        move,
        proposed,
        receipt_for,
        record,
        started,
    )

    def names(name: str, recorded: str | None) -> frozenset[str]:
        if name in ("pay", "send"):
            return frozenset({"return", "restore"})
        return frozenset({"pay", "send"}) if reciprocal else frozenset()

    for seed in range(10):
        rng = Random(seed)
        store = MemoryStore(clock=lambda: NOW)
        store.use_default_retention("short", tag=SIGNER.tag)
        recent = set()
        for n in range(30):
            subject = rng.randrange(7)
            tag = f"{subject:064x}"
            refund = rng.random() < 0.4 and subject < 5
            new = n >= 15
            pay, back = ("send", "restore") if new else ("pay", "return")
            old = "return" if refund else "pay"
            resource = rng.choice(["a", "b"])
            amount = Decimal(rng.randint(1, 400 if refund else 900)).scaleb(-2)
            item = replace(
                record(subject=f"member-{subject}", capability=back if refund else pay,
                       principal_id=rng.choice(["one", "two"]), resource=resource, amount=amount),
                subject_tag=tag, touches=frozenset({Touches.MONEY}),
                former_tags={old: (None, "tag")} if new else {},
                compensation=(pay if reciprocal else None) if refund else back,
                undo_tags=frozenset({resource}),
            )
            store.create_action(item, proposed(item))
            if n == 29:
                break  # Include a proposal, which might itself be a return.
            begin(store, item, now=NOW - timedelta(hours=29-n),
                  event=replace(started(item), subject_ref=tag))
            if n > 5:
                recent.add(item.intent.action_id)
            move(store, item, ActionStatus.SUCCEEDED, was=ActionStatus.STARTED,
                 receipt=receipt_for(item), retention_class=rng.choice(["short", "long"]))
        store.dispose(before=NOW + timedelta(days=1), retention_class="short", authority="test")
        history = store.actions()[:-1]
        assert any(r.redacted for r in history)
        for scope in LimitScope.PRINCIPAL, LimitScope.TENANT:
            for shared in False, True:
                limit = replace(check(item, scope, max_amount=Decimal(500)),
                                capability=None if shared else item.intent.capability,
                                formerly=(old,), action_id=item.intent.action_id)
                counted = {
                    r.intent.action_id for r in history if r.intent.action_id in recent
                    and (shared or r.intent.capability in (old, item.intent.capability))
                    and (scope is LimitScope.TENANT or r.intent.principal_id == limit.key)
                }
                try:
                    expected = net_total(history, counted, item, limit, names)
                except LimitReached:
                    with pytest.raises(LimitReached, match="exceeds what is outstanding"):
                        store.spend([limit], now=NOW, undo_names=names)
                else:
                    assert store.spend([limit], now=NOW, undo_names=names)[limit.key] == (
                        expected, len(counted)
                    ), (seed, limit)


def test_plain_units_keep_their_written_name() -> None:
    from store_helpers import NOW, begin, check, proposed, record

    store = MemoryStore()
    item = record(arguments={"$units": 3}, amount=None, currency=None)
    store.create_action(item, proposed(item))
    limit = replace(check(item, of="$units", max_total=5), amount=Decimal(3))
    begin(store, item, limits=[limit])
    assert store.spend([limit], now=NOW)[limit.key] == (Decimal(3), 1)

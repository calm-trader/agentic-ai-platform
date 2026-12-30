"""What a later action means for each earlier one, in order of start."""

from dataclasses import replace
from decimal import Decimal

import pytest

from causeway.contracts import store
from causeway.contracts.store import ActionRecord
from causeway.contracts.store import ActionStatus as S
from causeway.life.action import apply
from causeway.stores import _redact
from store_helpers import facts_for, receipt_for, record


def action(
    start: int, target: str = "tool", *, name: str = "lend", undo: str = "return",
    status: S = S.SUCCEEDED, subject: str = "member", tenant: str = "desk",
    reference: str = "", amount: int | None = None, currency: str = "EUR",
    landed: bool = False,
    verified: bool | None = True, redacted: bool = False, settled: bool = False,
) -> ActionRecord:
    item = record(
        action_id=str(start), capability=name, subject=subject, tenant=tenant,
        resource=target or None, amount=Decimal(amount) if amount else None,
        currency=currency if amount else None,
    )
    receipt = replace(receipt_for(item), verified=verified, notes=("landed",) if landed else (),
                      external_ref=reference or None)
    facts = facts_for(status)
    if landed:
        facts, _ = apply(facts, "delivered_fail" if verified is False else "delivered_pending")
    item = replace(
        item, facts=replace(facts, settled=settled), start_sequence=start,
        subject_tag=subject, compensation=undo,
        undo_tags=frozenset([target] if target else []),
        created_tags=frozenset([reference] if reference else []),
        receipt=receipt,
    )
    return _redact.action(item, action_digest="digest") if redacted else item


def back(start: int, target: str = "tool", **values: object) -> ActionRecord:
    row = action(start, target, name="return", undo="lend", **values)
    return replace(row, return_of="1") if "amount" in values else row


@pytest.mark.parametrize(("records", "expected"), [
    ([action(1)], "none"),
    ([action(1, amount=30), action(2, amount=20), back(3)], "unclear unclear none"),
    ([replace(action(1, ""), created_tags=frozenset({"visit:a", "previous:b"})),
      replace(back(2, "a"), resource_argument="visit")], "all none"),
    ([replace(action(1, ""), created_tags=frozenset({"visit:a", "previous:b"})),
      replace(back(2, "b"), resource_argument="visit")], "none none"),
    ([replace(action(1, ""), created_tags=frozenset({"previous:b"})),
      replace(back(2, "b"), resource_argument="visit")], "unclear none"),
    ([replace(action(1, "", reference="previous"), output_names=None),
      back(2, "previous")], "unclear none"),
    ([action(1, ""), back(2, "other", status=S.UNKNOWN)], "unclear none"),
    ([action(1, "a"), back(2, "b", status=S.UNKNOWN)], "none none"),
    ([action(1, ""), action(2, ""), back(3, "", status=S.STARTED)], "open open none"),
    ([action(1), back(2), back(3, status=S.STARTED)], "all none none"),
    ([action(1), back(2, tenant="elsewhere")], "none none"),
    ([action(1), back(2, subject="other")], "none none"),
    ([action(1), action(2, name="read")], "none none"),
    ([back(2), action(1)], "none all"),  # Asked first, started second.
    ([action(2), back(1)], "none all"),
    ([action(1), back(2)], "all none"),
    ([action(1), back(2, status=S.STARTED)], "open none"),
    ([action(1), back(2, status=S.UNKNOWN)], "open none"),
    ([action(1), back(2, status=S.UNVERIFIED, verified=None)], "open none"),
    ([action(1), back(2, status=S.UNVERIFIED, landed=True, verified=False)], "open none"),
    ([action(1), back(2, status=S.UNVERIFIED, landed=True, verified=None)], "all none"),
    *[([action(1), back(2, status=status)], "none none")
      for status in (S.DENIED, S.NOT_EXECUTED, S.STALE, S.PROPOSED, S.WAITING)],
    ([action(1), back(2), back(3)], "all none none"),
    ([action(1), back(2), action(3)], "all all none"),
    ([action(1), back(2), action(3), back(4)], "all all all none"),
    ([action(1), action(2), back(3)], "all all none"),
    ([action(1, ""), back(2, "")], "all none"),
    ([action(1, ""), action(2, ""), back(3, "")], "unclear unclear none"),
    ([action(1, ""), back(2, "visit")], "unclear none"),
    ([action(1, "", reference="v1"), back(2, "v2")], "none none"),
    ([action(1, reference="v1"), action(2, "v1"), back(3, "v1")], "all none none"),
    ([action(1, reference="v1"), back(2, "v1"), action(3, "v1"), back(4, "v1")],
     "all all none none"),
    ([action(1, amount=30), back(2, amount=5)], "part none"),
    ([action(1, amount=30), back(2, amount=30, currency="USD")], "none none"),
    ([action(1, redacted=True), back(2, redacted=True)], "all none"),
    ([action(1), back(2, subject="other", redacted=True)], "none none"),
    ([action(1, amount=30, redacted=True), back(2, amount=5)], "part none"),
    ([action(1, amount=30), back(2, amount=5, redacted=True)], "part none"),
    # Older stores could already have disposed of either amount.
    ([replace(action(1, amount=30, redacted=True), amount_disposed=True),
      replace(back(2, amount=5), amount_disposed=True)], "unclear none"),
])
def test_undo(records: list[ActionRecord], expected: str) -> None:
    states = store.undo_states(records)
    assert [states[r.intent.action_id] for r in records] == expected.split()


def test_a_slot_is_not_a_booking_id() -> None:
    known = replace(action(1, "a"), resource_argument="slot",
                    created_tags=frozenset({"booking_id:b"}))
    missing = replace(action(2, "c"), resource_argument="slot")
    cancel = replace(back(3, "a"), resource_argument="booking_id")
    states = store.undo_states([known, missing, cancel])
    assert [states[key] for key in "12"] == ["none", "unclear"]
    assert store.undo_states([missing, replace(cancel, resource_argument="slot")])["2"] == "none"
    assert store.undo_states([missing, replace(cancel, undo_tags=frozenset({"c"}))])["2"] == "all"


@pytest.mark.parametrize("undo", ["take_back", "return", "previous"])
def test_either_release_can_name_the_undo(undo: str) -> None:
    from causeway.registry.capability import CapabilityRegistry
    from guard_kit import ToolLibrary, tool_capabilities

    loan, back, *_ = tool_capabilities(ToolLibrary())
    registry = CapabilityRegistry((
        replace(loan, formerly=("lend",)), replace(back, formerly=("return",)),
    ))
    registry.freeze()
    first = action(1, undo="previous", amount=40, redacted=True)
    later = replace(action(2, name=undo, amount=25, redacted=True), return_of="1")
    states = store.undo_states([first, later], registry.undo_names)
    assert states["1"] == "part"


def outstanding(rows: list[ActionRecord], unit: str | None = None) -> Decimal:
    from datetime import timedelta

    from causeway.contracts import Limit, LimitCheck, LimitScope

    if unit:
        limit = Limit(LimitScope.RESOURCE, timedelta(days=1), of=unit, max_total=100)
    else:
        limit = Limit(LimitScope.RESOURCE, timedelta(days=1), max_amount=Decimal(150))
    check = LimitCheck(limit, "desk", None, "tool", None, None if unit else "EUR")
    return store.net_total(rows, {r.intent.action_id for r in rows}, None, check)


def test_independent_returns() -> None:
    rows = [action(1, amount=30), action(2, amount=20),
            replace(back(3, amount=20), return_of="2")]
    assert outstanding(rows) == 30
    states = store.undo_states(rows)
    assert [states[k] for k in "12"] == ["none", "all"]


@pytest.mark.parametrize("changes", [
    {"subject": "other"}, {"tenant": "other"}, {"currency": "USD"}, {"target": "other"},
])
def test_unrelated_payment(changes: dict[str, str]) -> None:
    rows = [action(1, amount=10), back(2, amount=5, **changes)]
    assert store.undo_states(rows)["1"] == "none"
    assert outstanding(rows) == 10


def test_every_dimension_counts() -> None:
    rows = [replace(action(1), quantities={"large": 5, "small": 5}),
            replace(back(2), return_of="1", quantities={"large": 1, "small": 1})]
    assert store.undo_states(rows)["1"] == "part"
    assert outstanding(rows, "large") == outstanding(rows, "small") == 4
    rows.append(replace(back(3), return_of="1", quantities={"large": 4, "small": 0}))
    assert store.undo_states(rows)["1"] == "part"
    assert outstanding(rows, "large") == 0 and outstanding(rows, "small") == 4
    rows.append(replace(back(4), return_of="1", quantities={"small": 4}))
    assert store.undo_states(rows)["1"] == "all"


def test_zero_return() -> None:
    zero = back(2, amount=1)
    zero = replace(zero, intent=replace(zero.intent, amount=Decimal(0)))
    rows = [action(1, amount=10), zero]
    assert outstanding(rows) == 10 and store.undo_states(rows)["1"] == "none"


def test_wrong_currency() -> None:
    from datetime import timedelta

    from causeway.contracts import Limit, LimitCheck, LimitScope
    from causeway.errors import ValidationFailed

    payment = action(1, amount=10)
    refund = back(2, amount=5, currency="USD")
    limit = Limit(LimitScope.RESOURCE, timedelta(days=1), max_amount=Decimal(100))
    check = LimitCheck(limit, "desk", None, "tool", Decimal(5), "USD")
    with pytest.raises(ValidationFailed, match="no matching payment"):
        store.net_total([payment], {"1"}, refund, check)

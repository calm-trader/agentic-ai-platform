"""What a later action means for each earlier one, in order of start."""

from dataclasses import replace
from decimal import Decimal

import pytest

from causeway.contracts import store
from causeway.contracts.store import ActionRecord
from causeway.contracts.store import ActionStatus as S
from causeway.stores import _redact
from store_helpers import receipt_for, record


def action(
    start: int, target: str = "tool", *, name: str = "lend", undo: str = "return",
    status: S = S.SUCCEEDED, subject: str = "member", tenant: str = "desk",
    reference: str = "", amount: int | None = None, currency: str = "EUR",
    items: str = "", done: int | None = None, landed: bool = False,
    verified: bool | None = True, redacted: bool = False, settled: bool = False,
) -> ActionRecord:
    item = record(
        action_id=str(start), capability=name, subject=subject, tenant=tenant,
        resource=target or None, amount=Decimal(amount) if amount else None,
        currency=currency if amount else None,
    )
    receipt = replace(receipt_for(item), verified=verified, notes=("landed",) if landed else (),
                      items_done=done, external_ref=reference or None)
    item = replace(
        item, status=status, start_sequence=start, subject_tag=subject, compensation=undo,
        undo_tags=frozenset([target] if target else []), item_tags=tuple(items),
        created_tags=frozenset([reference] if reference else []),
        receipt=receipt, settled_by_person=settled,
    )
    return _redact.action(item, action_digest="digest") if redacted else item


def back(start: int, target: str = "tool", **values: object) -> ActionRecord:
    return action(start, target, name="return", undo="lend", **values)


@pytest.mark.parametrize(("records", "expected"), [
    ([action(1)], "none"),
    ([action(1, amount=30), action(2, amount=20), back(3)], "unclear unclear none"),
    ([replace(action(1, ""), created_tags=frozenset({"visit:a", "previous:b"})),
      replace(back(2, "a"), resource_argument="visit")], "all none"),
    ([replace(action(1, ""), created_tags=frozenset({"visit:a", "previous:b"})),
      replace(back(2, "b"), resource_argument="visit")], "none none"),
    ([replace(action(1, ""), created_tags=frozenset({"previous:b"})),
      replace(back(2, "b"), resource_argument="visit")], "unclear none"),
    ([action(1, amount=30, reference="a"), action(2, amount=20, reference="b"),
      back(3, amount=25), back(4, "a", amount=5)], "part part none none"),
    ([action(1, amount=30, reference="a"), action(2, amount=20, reference="b"),
      back(3, amount=20), back(4, "a", amount=30)], "all all none none"),
    ([action(1, "b"), replace(back(2, "", items="ab", done=1, status=S.PART_DONE),
                              output_names=None)], "unclear none"),
    ([replace(action(1, "", reference="previous"), output_names=None),
      back(2, "previous")], "unclear none"),
    ([action(1, ""), back(2, "other", status=S.UNKNOWN)], "unclear none"),
    ([action(1, "a"), back(2, "b", status=S.UNKNOWN)], "none none"),
    ([action(1, "b"), back(2, "", items="ab", status=S.UNKNOWN)], "open none"),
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
    ([action(1, amount=30), back(2, amount=31)], "all none"),
    ([action(1, amount=30), back(2, amount=30, currency="USD")], "none none"),
    ([action(1, amount=30), action(2, amount=20), back(3, amount=5)], "part part none"),
    ([action(1, amount=30), action(2, amount=20), action(3, amount=10),
      back(4, amount=5), back(5, amount=55)], "all all all none none"),
    ([action(1, amount=30), back(2, amount=35), action(3, amount=10), back(4, amount=5)],
     "all part part none"),
    ([action(1, "", items="abc"), back(2, "a")], "part none"),
    ([action(1, "", items="abc"), back(2, "", items="ab"), back(3, "", items="bc")],
     "all none none"),
    ([action(1, "", items="abc"), back(2, "", items="abc", status=S.PART_DONE, done=2)],
     "part none"),
    ([action(1, "c"), back(2, "", items="abc", status=S.PART_DONE, done=2)], "none none"),
    # A person said that the last item landed. The check of it had said no, or nothing.
    ([action(1, "", items="abc"), back(2, "", items="abc", done=3, verified=False, settled=True)],
     "open none"),
    ([action(1, "", items="abc"), back(2, "", items="abc", done=3, verified=None, settled=True)],
     "all none"),
    ([action(1, "", items="abc", status=S.PART_DONE, done=2), back(2, "a"), back(3, "b")],
     "all none none"),
    ([action(1, redacted=True), back(2, redacted=True)], "all none"),
    ([action(1), back(2, subject="other", redacted=True)], "none none"),
    ([action(1, amount=30, redacted=True), back(2, amount=5)], "part none"),
    ([action(1, amount=30), back(2, amount=5, redacted=True)], "part none"),
    ([action(1, "", items="abc", redacted=True), back(2, "c", redacted=True)], "part none"),
    # Older stores could already have disposed of either amount.
    ([replace(action(1, redacted=True), amount_disposed=True), back(2, amount=5)], "unclear none"),
    ([action(1, amount=30), replace(back(2, redacted=True), amount_disposed=True)], "unclear none"),
])
def test_undo(records: list[ActionRecord], expected: str) -> None:
    states = store.undo_states(records)
    assert [states[r.intent.action_id] for r in records] == expected.split()


def test_landed_item_does_not_include_an_unsent_tail() -> None:
    # A reconciler found the second item. The verifier has not answered yet.
    undo = back(4, "", items="abc", status=S.UNVERIFIED, done=1, verified=None, landed=True)
    states = store.undo_states([action(1, "a"), action(2, "b"), action(3, "c"), undo])
    assert [states[key] for key in "123"] == ["all", "all", "none"]


def test_a_slot_is_not_a_booking_id() -> None:
    known = replace(action(1, "a"), resource_argument="slot",
                    created_tags=frozenset({"booking_id:b"}))
    missing = replace(action(2, "c"), resource_argument="slot")
    cancel = replace(back(3, "a"), resource_argument="booking_id")
    states = store.undo_states([known, missing, cancel])
    assert [states[key] for key in "12"] == ["none", "unclear"]
    assert store.undo_states([missing, replace(cancel, resource_argument="slot")])["2"] == "none"
    assert store.undo_states([missing, replace(cancel, undo_tags=frozenset({"c"}))])["2"] == "all"


def test_a_refused_return_leaves_only_that_item_open() -> None:
    undo = back(4, "", items="abc", status=S.PART_DONE, done=1, verified=False,
                landed=True, settled=True)
    states = store.undo_states([action(1, "a"), action(2, "b"), action(3, "c"), undo])
    assert [states[key] for key in "123"] == ["all", "open", "none"]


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
    later = action(2, name=undo, amount=25, redacted=True)
    states = store.undo_states([first, later], registry.undo_names)
    assert states["1"] == "part"


def test_shared_returns_fit_the_possible_splits() -> None:
    """A named return after a shared one can rule out some earlier splits."""
    from itertools import product

    for a, b, shared, named in product(range(1, 5), repeat=4):
        splits = [(x + named, shared - x) for x in range(shared + 1)
                  if x + named <= a and shared - x <= b]
        if not splits:
            continue
        states = store.undo_states([
            action(1, amount=a, reference="first"), action(2, amount=b, reference="second"),
            back(3, amount=shared), back(4, "first", amount=named),
        ])
        for index, amount in enumerate((a, b)):
            key = str(index + 1)
            possible = {pair[index] for pair in splits}
            if states[key] == "all":
                assert possible == {amount}
            elif states[key] == "none":
                assert possible == {0}
            else:
                assert states[key] == "part" and possible != {0}
                if len(possible) > 1:
                    assert key in states.shared

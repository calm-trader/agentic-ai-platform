"""Asking twice does it once, and a receipt is the only success."""

from __future__ import annotations

from dataclasses import replace

import pytest

from causeway.contracts.action import ResultClass
from causeway.contracts.store import ActionStatus
from causeway.errors import ValidationFailed
from causeway.evidence import events
from guard_kit import LEND, OTHER_CLERK, READ, REFUND, Desk, fields_only


def test_a_repeated_key_returns_the_first_receipt(desk: Desk) -> None:
    run = desk.run()
    first = run.act("lend_tool", LEND, key="k")
    second = run.act("lend_tool", LEND, key="k")
    assert second == replace(first, result_class=ResultClass.DUPLICATE)
    assert desk.library.did("lend_tool") == 1
    assert len(desk.store.actions()) == 1


def test_a_key_used_for_something_else_is_refused(desk: Desk) -> None:
    """Answering "already done" would hide an action that was never taken."""
    run = desk.run()
    run.act("lend_tool", LEND, key="k")
    assert desk.refused(lambda: run.act("lend_tool", {**LEND, "tool_id": "T-043"}, key="k")) == (
        "idempotency_key_conflict"
    )
    assert desk.library.did("lend_tool") == 1


@pytest.mark.parametrize("key", [None, "", "  "])
def test_a_write_needs_a_key(desk: Desk, key: str | None) -> None:
    run = desk.run()
    assert desk.refused(lambda: run.act("lend_tool", LEND, key=key)) == "missing_idempotency_key"
    assert run.act("read_member", READ).result_class is ResultClass.SUCCESS


def test_another_persons_key_is_another_key(desk: Desk) -> None:
    """Or one clerk could learn, by guessing, what another did."""
    desk.run().act("lend_tool", LEND, key="k")
    second = desk.run(OTHER_CLERK).act("lend_tool", LEND, key="k")
    assert second.result_class is ResultClass.SUCCESS
    assert desk.library.did("lend_tool") == 2


def test_a_receipt_points_at_its_evidence(desk: Desk) -> None:
    receipt = desk.run().act("lend_tool", LEND, key="k")
    assert receipt.evidence_ref == f"action:{receipt.action_id}"
    record = desk.store.action(receipt.action_id)
    assert record.status is ActionStatus.SUCCEEDED and record.receipt == receipt
    assert receipt.action_digest == record.intent.digest
    trail = [e.event_type for e in desk.store.events() if e.action_id == receipt.action_id]
    assert trail == [
        events.ACTION_PROPOSED,
        events.POLICY_EVALUATED,
        events.ACTION_STARTED,
        events.ACTION_OBSERVED,
        events.ACTION_SUCCEEDED,
    ]
    desk.store.verify()


def test_a_receipt_says_what_was_checked_and_what_undoes_it(desk: Desk) -> None:
    run = desk.run()
    lent = run.act("lend_tool", LEND, key="k")
    assert (lent.verified, lent.compensation_capability) == (True, "take_back")
    read = run.act("read_member", READ)
    # Nobody checks a read, and "not checked" is not "checked".
    assert read.verified is None
    _, pause = desk.approved()
    assert desk.resume(pause).compensation_capability is None


def test_arguments_are_checked_before_anything_is_stored(desk: Desk) -> None:
    def weekdays(arguments: object) -> None:
        raise ValidationFailed("the library is closed that day")

    odd = Desk(
        desk.store,
        change=fields_only("lend_tool", lambda c: replace(c, semantic_validators=(weekdays,))),
    )
    assert odd.refused(lambda: odd.run().act("lend_tool", LEND, key="k")) == "validation_failed"
    assert odd.judge.calls == 0 and not odd.store.actions()


@pytest.mark.parametrize(
    ("capability", "arguments"),
    [
        ("lend_tool", {**LEND, "urgent": True}),
        ("lend_tool", {"member_id": "M-1001"}),
        ("lend_tool", {**LEND, "days": "a week"}),
        ("refund_deposit", {**REFUND, "amount": "NaN"}),
        ("refund_deposit", {**REFUND, "currency": "USD"}),
    ],
)
def test_arguments_the_capability_does_not_know_are_refused(
    desk: Desk, capability: str, arguments: dict[str, object]
) -> None:
    """Dropping what a caller meant is how an approval drifts away from the effect."""
    run = desk.run()
    assert desk.refused(lambda: run.act(capability, arguments, key="k")) == "validation_failed"
    assert not desk.store.actions()

"""Every legal move of an action, made by the guard and not by the test.

``TRANSITIONS`` lists 14 moves. Each has a row here with the story that causes it, what
the caller is told, and whether anything happened in the world.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from causeway.contracts.action import ResultClass
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.store import TRANSITIONS, ActionStatus
from causeway.errors import (
    ApprovalRequired,
    CausewayError,
    NotExecuted,
    OutcomeUnknown,
    PolicyDenied,
)
from causeway.evidence import events, reconstruct
from guard_kit import LEAD, LEND, SELL, Desk, assert_says_little, nothing_ran, raising

S = ActionStatus
Told = type[CausewayError] | None


def lend(desk: Desk) -> str:
    return str(desk.run().act("lend_tool", LEND, key="k").action_id)


def lend_badly(desk: Desk) -> str:
    """Lend, when that is going to end in doubt. Gives the action's id."""
    with pytest.raises(OutcomeUnknown) as caught:
        desk.run().act("lend_tool", LEND, key="k")
    assert_says_little(caught.value)
    return caught.value.action_id


def propose_and_wait(desk: Desk) -> Told:
    desk.waiting()
    return ApprovalRequired


def run_at_once(desk: Desk) -> Told:
    lend(desk)
    return None


def refuse_at_once(desk: Desk) -> Told:
    desk.refused(lambda: desk.run().act("sell_tool", SELL, key="k"))
    return PolicyDenied


def approve_and_run(desk: Desk) -> Told:
    desk.resume(desk.approved()[1])
    return None


def reviewer_says_no(desk: Desk) -> Told:
    _, pause = desk.waiting()
    desk.vote(pause.approval_id, LEAD, DecisionOutcome.DENIED)
    assert desk.refused(lambda: desk.resume(pause)) == "approval_denied"
    return PolicyDenied


def consent_goes_while_waiting(desk: Desk) -> Told:
    _, pause = desk.approved()
    desk.library.facts["address_confirmed"] = False
    assert desk.refused(lambda: desk.resume(pause)) == "fact_missing:address_confirmed"
    return PolicyDenied


def nobody_confirms(desk: Desk) -> Told:
    desk.library.confirms = False
    lend_badly(desk)
    return OutcomeUnknown


def times_out(desk: Desk) -> Told:
    desk.library.after = raising(TimeoutError("no answer from the shelf"))
    lend_badly(desk)
    return OutcomeUnknown


def handler_promises_nothing_ran(desk: Desk) -> Told:
    desk.library.before = raising(nothing_ran())
    with pytest.raises(NotExecuted):
        lend(desk)
    return NotExecuted


def settle(first: Callable[[Desk], Told], landed: bool) -> Callable[[Desk], Told]:
    """Reach a doubtful state, then ask the library how it really was."""

    def story(desk: Desk) -> Told:
        first(desk)
        (record,) = desk.store.actions()
        desk.library.remembers = lambda there: landed
        if landed:
            receipt = desk.guard.reconcile(record.intent.action_id)
            assert receipt.result_class is ResultClass.SUCCESS and receipt.verified is True
            return None
        with pytest.raises(NotExecuted):
            desk.guard.reconcile(record.intent.action_id)
        return NotExecuted

    return story


MOVES: dict[tuple[S, S], tuple[Callable[[Desk], Told], Told, int]] = {
    (S.PROPOSED, S.WAITING): (propose_and_wait, ApprovalRequired, 0),
    (S.PROPOSED, S.STARTED): (run_at_once, None, 1),
    (S.PROPOSED, S.DENIED): (refuse_at_once, PolicyDenied, 0),
    (S.WAITING, S.STARTED): (approve_and_run, None, 1),
    (S.WAITING, S.DENIED): (reviewer_says_no, PolicyDenied, 0),
    (S.WAITING, S.STALE): (consent_goes_while_waiting, PolicyDenied, 0),
    (S.STARTED, S.SUCCEEDED): (run_at_once, None, 1),
    (S.STARTED, S.UNVERIFIED): (nobody_confirms, OutcomeUnknown, 1),
    (S.STARTED, S.UNKNOWN): (times_out, OutcomeUnknown, 1),
    (S.STARTED, S.NOT_EXECUTED): (handler_promises_nothing_ran, NotExecuted, 0),
    (S.UNVERIFIED, S.SUCCEEDED): (settle(nobody_confirms, True), None, 1),
    (S.UNVERIFIED, S.NOT_EXECUTED): (settle(nobody_confirms, False), NotExecuted, 1),
    (S.UNKNOWN, S.SUCCEEDED): (settle(times_out, True), None, 1),
    (S.UNKNOWN, S.NOT_EXECUTED): (settle(times_out, False), NotExecuted, 1),
}


def watch(store: Any) -> list[tuple[S, S]]:
    """Note every move the store makes, without changing one."""
    moves: list[tuple[S, S]] = []
    save = store._save_action

    def noting(db: Any, record: Any) -> Any:
        before = store._load_action(db, record.intent.action_id).status
        moves.append((before, record.status))
        return save(db, record)

    store._save_action = noting
    return moves


def test_every_legal_move_has_a_story() -> None:
    assert set(MOVES) == {(start, end) for start, ends in TRANSITIONS.items() for end in ends}


@pytest.mark.parametrize("move", MOVES, ids=lambda move: f"{move[0]}-to-{move[1]}")
def test_the_guard_makes_this_move(desk: Desk, move: tuple[S, S]) -> None:
    story, told, effects = MOVES[move]
    moves = watch(desk.store)
    assert story(desk) is told
    assert move in moves
    assert len(desk.library.landed) == effects
    # The chain tells the same story as the table of actions.
    (record,) = desk.store.actions()
    told_by_evidence = reconstruct(desk.store, record.intent.run_id).actions
    shown = told_by_evidence[record.intent.action_id]["status"]
    assert shown == ("denied" if record.status is S.STALE else record.status.value)


# -- after the end -----------------------------------------------------------------


@pytest.mark.parametrize(
    "story", [approve_and_run, reviewer_says_no, consent_goes_while_waiting]
)
def test_a_settled_action_does_not_run_again(desk: Desk, story: Callable[[Desk], Told]) -> None:
    story(desk)
    (record,) = desk.store.actions()
    effects, status = len(desk.library.landed), record.status
    for ask in (desk.guard.resume, lambda action_id, run_id: desk.guard.reconcile(action_id)):
        try:
            again = ask(record.intent.action_id, run_id=record.intent.run_id)
        except PolicyDenied as refusal:
            assert_says_little(refusal)
            assert status is not S.SUCCEEDED
        else:
            assert again.result_class is ResultClass.DUPLICATE and status is S.SUCCEEDED
    assert len(desk.library.landed) == effects
    assert desk.status(record.intent.action_id) is status


def test_doubt_keeps_the_key_and_certainty_frees_it(desk: Desk) -> None:
    desk.library.after = raising(TimeoutError("no answer"))
    run = desk.run()
    with pytest.raises(OutcomeUnknown) as first:
        run.act("lend_tool", LEND, key="k")
    run.pending = None  # a caller that forgets, such as a new process
    with pytest.raises(OutcomeUnknown) as again:
        run.act("lend_tool", LEND, key="k")
    assert again.value.action_id == first.value.action_id
    assert desk.library.did("lend_tool") == 1

    desk.library.landed.clear()
    with pytest.raises(NotExecuted):
        desk.guard.reconcile(first.value.action_id)
    desk.library.after = lambda: None
    run.pending = None
    assert run.act("lend_tool", LEND, key="k").action_id != first.value.action_id


def test_an_action_nobody_can_settle_stays_unknown(desk: Desk) -> None:
    times_out(desk)
    (record,) = desk.store.actions()
    desk.library.remembers = lambda there: None
    with pytest.raises(OutcomeUnknown):
        desk.guard.reconcile(record.intent.action_id)
    assert desk.status(record.intent.action_id) is S.UNKNOWN


def test_a_system_that_is_down_during_reconcile_leaves_it_unknown(desk: Desk) -> None:
    """The caller must not see the other system's error, which may quote the record."""
    times_out(desk)
    (record,) = desk.store.actions()
    desk.library.remembers = lambda there: raising(ConnectionError("M-1001 at 10.0.0.7"))()  # type: ignore[func-returns-value]
    with pytest.raises(OutcomeUnknown) as caught:
        desk.guard.reconcile(record.intent.action_id)
    assert "M-1001" not in str(caught.value) and caught.value.__cause__ is None
    assert desk.status(record.intent.action_id) is S.UNKNOWN


def test_an_effect_that_was_later_confirmed_keeps_its_reference(desk: Desk) -> None:
    nobody_confirms(desk)
    (record,) = desk.store.actions()
    receipt = desk.guard.reconcile(record.intent.action_id)
    assert (receipt.external_ref, receipt.output) == ("REF-1", {"reference": "REF-1"})


def test_an_action_that_never_ran_says_so_when_asked_again(desk: Desk) -> None:
    """"Not permitted" would send people looking for a rule that does not exist."""
    handler_promises_nothing_ran(desk)
    (record,) = desk.store.actions()
    with pytest.raises(NotExecuted):
        desk.guard.resume(record.intent.action_id, run_id=record.intent.run_id)


def test_events_of_a_whole_life_are_in_order(desk: Desk) -> None:
    _, pause = desk.approved()
    desk.resume(pause)
    kinds = [e.event_type for e in desk.store.events() if e.action_id == pause.action_id]
    assert kinds == [
        events.ACTION_PROPOSED,
        events.POLICY_EVALUATED,
        events.APPROVAL_REQUESTED,
        events.VOTE_CAST,
        events.ACTION_STARTED,
        events.ACTION_SUCCEEDED,
    ]
    desk.store.verify()

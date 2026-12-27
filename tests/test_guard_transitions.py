"""Each guard transition has a story, a reply and a count of effects."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from causeway.contracts.action import ResultClass
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.store import TRANSITIONS, ActionStatus
from causeway.errors import (
    ApprovalRequired,
    CausewayError,
    ContractViolation,
    NotExecuted,
    OutcomeUnknown,
    PolicyDenied,
)
from causeway.evidence import events, forensic_package, history_for, reconstruct
from causeway.runtime.workflow import RunState, RunStatus
from causeway.stores import MemoryStore
from guard_kit import (
    AUDITOR,
    LEAD,
    LEND,
    READ,
    REFUND,
    SELL,
    Desk,
    assert_says_little,
    fields_only,
    nothing_ran,
    raising,
)
from store_helpers import asked, begin, move, receipt_for, record, told
from test_guard_items import ASK, Loans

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
        if landed and not desk.library.confirms:
            with pytest.raises(OutcomeUnknown, match="landed"):
                desk.guard.reconcile(record.intent.action_id)
            assert desk.status(record.intent.action_id) is S.UNVERIFIED
            return OutcomeUnknown
        if landed:
            receipt = desk.guard.reconcile(record.intent.action_id)
            assert receipt.result_class is ResultClass.SUCCESS and receipt.verified is True
            return None
        with pytest.raises(NotExecuted):
            desk.guard.reconcile(record.intent.action_id)
        return NotExecuted

    return story


def person_finds_no_loan(desk: Desk) -> Told:
    nobody_confirms(desk)
    (record,) = desk.store.actions()
    desk.platform.approvals.settle(
        action_id=record.intent.action_id, person=LEAD, happened=False,
        reason="The ledger shows no loan", now=desk.now,
    )
    assert desk.status(record.intent.action_id) is S.NOT_EXECUTED
    return None


def verify_again(desk: Desk) -> Told:
    desk.library.confirms = None
    with pytest.raises(OutcomeUnknown, match="not checked yet") as lost:
        lend(desk)
    desk.library.confirms = True
    assert desk.guard.reconcile(lost.value.action_id).verified
    return None


def timeout_then_no(desk: Desk) -> Told:
    desk.library.confirms = False
    return times_out(desk)


def partial(source: S) -> Callable[[Desk], Told]:
    def story(desk: Desk) -> Told:
        loans = desk.library
        assert isinstance(loans, Loans)

        def stop() -> None:
            if source is S.STARTED:
                loans.before = raising(nothing_ran())
            elif len(loans.calls) == 2:
                if source is S.UNKNOWN:
                    raise TimeoutError()
                loans.confirms = None

        loans.after = stop
        run = desk.run()
        if source is S.STARTED:
            done = run.act("lend_tool", ASK, key="k")
        else:
            with pytest.raises(OutcomeUnknown) as lost:
                run.act("lend_tool", ASK, key="k")
            if source is S.UNVERIFIED:
                # The verifier comes back before the third item runs.
                loans.confirms = True
            done = desk.guard.reconcile(lost.value.action_id)
        assert done.result_class is ResultClass.PART_DONE
        assert done.items_done == len(loans.landed)
        return None

    return story


MOVES: dict[tuple[S, S], tuple[Callable[[Desk], Told], Told, int]] = {
    (S.STARTED, S.PART_DONE): (partial(S.STARTED), None, 1),
    (S.UNKNOWN, S.PART_DONE): (partial(S.UNKNOWN), None, 2),
    (S.UNVERIFIED, S.PART_DONE): (partial(S.UNVERIFIED), None, 2),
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
    (S.UNVERIFIED, S.SUCCEEDED): (verify_again, None, 1),
    (S.UNVERIFIED, S.UNVERIFIED): (settle(nobody_confirms, True), OutcomeUnknown, 1),
    (S.UNKNOWN, S.UNVERIFIED): (settle(timeout_then_no, True), OutcomeUnknown, 1),
    (S.UNVERIFIED, S.NOT_EXECUTED): (person_finds_no_loan, None, 1),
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
    assert set(MOVES) == {
        (start, end) for start, ends in TRANSITIONS.items() for end in ends
    }
    for source, target in MOVES:
        if target is not S.PART_DONE:
            continue
        with MemoryStore() as store:
            desk = Desk(store)
            item = record(idempotency_key="k", build=desk.platform.code_digest.all)
            store.create_action(item, asked(item))
            begin(store, item)
            if source is not S.STARTED:
                reason = "not_checked" if source is S.UNVERIFIED else "handler_error"
                move(store, item, source, was=S.STARTED, reason_code=reason)
                for answer in (True, False):
                    wrong = told(item, source, target, payload={"landed": answer})
                    with pytest.raises(ContractViolation, match="does not say"):
                        store.move_action(
                            item.intent.action_id, expected=source, to=target, events=[wrong]
                        )
            receipt = replace(
                receipt_for(item), result_class=ResultClass.PART_DONE, items=2, items_done=1,
                output={}, verified=None,
            )
            moved = move(store, item, target, was=source, receipt=receipt)
            assert moved.status is target
            replay = reconstruct(store, item.intent.run_id)
            assert replay.actions[item.intent.action_id]["status"] == "part_done"
            assert replay.possible_side_effects == (item.intent.action_id,)
            assert replay.to_reconcile == ()
            assert store.action(item.intent.action_id).receipt == receipt
            assert desk.guard.resume(item.intent.action_id, run_id=item.intent.run_id) == receipt
            assert not desk.library.landed


@pytest.mark.parametrize("move", MOVES, ids=lambda move: f"{move[0]}-to-{move[1]}")
def test_the_guard_makes_this_move(store: Any, move: tuple[S, S]) -> None:
    if move[1] is S.PART_DONE:
        loans = Loans()
        desk = Desk(store, loans, change=fields_only("lend_tool", loans.batch))
    else:
        desk = Desk(store)
    story, told, effects = MOVES[move]
    moves = watch(desk.store)
    assert story(desk) is told
    assert move in moves
    assert len(desk.library.landed) == effects
    # The chain tells the same story as the table of actions.
    (record,) = desk.store.actions()
    told_by_evidence = reconstruct(desk.store, record.intent.run_id).actions
    shown = told_by_evidence[record.intent.action_id]["status"]
    assert shown == record.status.value


# -- after the end -----------------------------------------------------------------


@pytest.mark.parametrize("story", [approve_and_run, reviewer_says_no, consent_goes_while_waiting])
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
    desk.library.remembers = lambda there: raising(ConnectionError("M-1001 at 10.0.0.7"))()
    with pytest.raises(OutcomeUnknown) as caught:
        desk.guard.reconcile(record.intent.action_id)
    assert "M-1001" not in str(caught.value) and caught.value.__cause__ is None
    assert desk.status(record.intent.action_id) is S.UNKNOWN


def test_an_effect_that_was_later_confirmed_keeps_its_reference(desk: Desk) -> None:
    nobody_confirms(desk)
    (record,) = desk.store.actions()
    with pytest.raises(OutcomeUnknown, match="landed"):
        desk.guard.reconcile(record.intent.action_id)
    receipt = desk.store.action(record.intent.action_id).receipt
    assert receipt.verified is False
    assert (receipt.external_ref, receipt.output) == ("REF-1", {"reference": "REF-1"})


def test_an_action_that_never_ran_says_so_when_asked_again(desk: Desk) -> None:
    """ "Not permitted" would send people looking for a rule that does not exist."""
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
        events.PACKET_OPENED,
        events.VOTE_CAST,
        events.ACTION_STARTED,
        events.ACTION_SUCCEEDED,
    ]
    desk.store.verify()


# -- time runs out -----------------------------------------------------------------


@pytest.mark.parametrize("swept_by", ["a new run", "a sweep", "a restart", "a repeat elsewhere"])
@pytest.mark.parametrize("voted", [False, True])
def test_an_approval_nobody_came_back_for_ends_as_stale(
    desk: Desk, swept_by: str, voted: bool
) -> None:
    run, pause = desk.waiting()
    if voted:
        desk.vote(pause.approval_id)
    desk.wait(hours=3, minutes=59)
    desk.guard.sweep()
    assert desk.status(pause.action_id) is S.WAITING, "the window is still open"
    desk.wait(minutes=1)
    match swept_by:
        case "a new run":
            desk.run()
        case "a sweep":
            assert [r.intent.action_id for r in desk.guard.sweep()] == [pause.action_id]
        case "a restart":
            desk.guard.recover()
        case "a repeat elsewhere":
            desk.guard._swept_at = desk.now  # so that starting the other run does not do it
            with pytest.raises(ApprovalRequired) as again:
                desk.run().act("refund_deposit", REFUND, key="k-1")
            assert again.value.action_id != pause.action_id
    assert desk.status(pause.action_id) is S.STALE
    (event,) = desk.events(events.ACTION_STALE)
    assert (event.action_id, event.run_id) == (pause.action_id, run.run_id)
    assert dict(event.payload) == {"public_code": "not_permitted", "retryable": False}
    assert desk.why(pause.action_id) == "approval_expired"
    assert desk.events(events.POLICY_DENIED) == []
    assert pause.approval_id not in [i.approval_id for i in desk.queue()]
    desk.guard.sweep()
    assert len(desk.events(events.ACTION_STALE)) == 1, "once"
    assert desk.refused(lambda: desk.resume(pause)) == "approval_expired"
    assert not desk.library.landed


def test_a_no_that_nobody_came_back_for_stays_a_no(desk: Desk) -> None:
    _, pause = desk.waiting()
    desk.vote(pause.approval_id, outcome=DecisionOutcome.DENIED)
    desk.wait(hours=5)
    desk.guard.sweep()
    assert desk.status(pause.action_id) is S.DENIED
    assert desk.why(pause.action_id) == "approval_denied"
    assert desk.events(events.ACTION_STALE) == []


def test_a_sweep_closes_a_stranded_proposal_and_leaves_a_live_one(desk: Desk) -> None:

    def store_goes_away() -> None:
        desk.store.fail_before, desk.store.stay_down = desk.store.writes + 1, True

    desk.judge.when_asked = store_goes_away
    with pytest.raises(PolicyDenied):
        desk.run().act("lend_tool", LEND, key="k")
    desk.store.heal()
    desk.store.stay_down = False
    (left,) = desk.store.actions(status=S.PROPOSED)
    assert desk.guard.sweep() == ()
    desk.wait(minutes=6)
    assert [r.intent.action_id for r in desk.guard.sweep()] == [left.intent.action_id]
    assert desk.why(left.intent.action_id) == "proposal_expired"


def test_starting_many_runs_does_not_sweep_each_time(desk: Desk) -> None:
    desk.run()
    asked, look = [], desk.store.actions

    def counting(**how: Any) -> Any:
        asked.append(how)
        return look(**how)

    desk.store.actions = counting
    desk.run()
    assert asked == []
    desk.wait(minutes=1)
    desk.run()
    assert len(asked) == 2


# -- the evidence reads the same way -------------------------------------------------


def test_every_reader_of_the_chain_sees_a_stale_action(desk: Desk) -> None:
    """The exact reason is in the protected part, and only there."""
    consent_goes_while_waiting(desk)
    (record,) = desk.store.actions()
    action_id, run_id = record.intent.action_id, record.intent.run_id
    (event,) = desk.events(events.ACTION_STALE)
    assert event.subject_ref is not None and record.reason_code not in str(event.payload)
    assert desk.why(action_id) == record.reason_code
    run = reconstruct(desk.store, run_id)
    assert run.actions[action_id]["status"] == "stale"
    assert events.ACTION_STALE in [e.event_type for e in run.timeline]
    assert run.possible_side_effects == run.to_reconcile == ()
    package = forensic_package(
        desk.store, run_id, reader=AUDITOR, reason="test", include_protected=True
    )
    (told,) = [e for e in package["events"] if e["event_type"] == events.ACTION_STALE]
    assert told["protected"]["reason_code"] == record.reason_code
    # The queue could see the question. Nobody received anything because it went stale.
    seen = history_for(desk.store, event.subject_ref)
    assert events.APPROVAL_REQUESTED in [e.event_type for e in seen]
    assert events.ACTION_STALE not in [e.event_type for e in seen]


def test_an_attempt_that_was_refused_does_not_rewrite_the_action(desk: Desk) -> None:
    """A system was down when the approved action was resumed. It still waits, and the
    chain says so. Then it runs, and a slower process that is refused changes nothing."""
    _, pause = desk.approved()
    desk.library.facts_down = True
    with pytest.raises(PolicyDenied) as refusal:
        desk.resume(pause)
    assert refusal.value.retryable is True
    desk.library.facts_down = False
    ask = desk.guard._facts.gather

    def shown() -> str:
        return str(reconstruct(desk.store, pause.run_id).actions[pause.action_id]["status"])

    assert (shown(), desk.status(pause.action_id)) == ("waiting", S.WAITING)

    def the_other_is_faster(*asked: Any, **how: Any) -> Any:
        desk.guard._facts.gather = ask
        desk.resume(pause)
        raise PolicyDenied("too late", reason_code="test")

    desk.guard._facts.gather = the_other_is_faster
    desk.resume(pause)
    assert desk.events(events.POLICY_DENIED)[-1].sequence > (
        desk.events(events.ACTION_SUCCEEDED)[-1].sequence
    )
    assert (shown(), desk.status(pause.action_id)) == ("succeeded", S.SUCCEEDED)
    run = reconstruct(desk.store, pause.run_id)
    assert run.possible_side_effects == (pause.action_id,)


def test_a_read_is_not_a_possible_side_effect(desk: Desk) -> None:
    run = desk.run()
    read = run.act("read_member", READ)
    lent = run.act("lend_tool", LEND, key="k")
    told = reconstruct(desk.store, run.run_id)
    assert told.actions[read.action_id]["status"] == "succeeded"
    assert told.possible_side_effects == (lent.action_id,)


def test_a_repeat_is_not_one_more_possible_side_effect(desk: Desk) -> None:
    run = desk.run()
    first = run.act("lend_tool", LEND, key="k")
    assert run.act("lend_tool", LEND, key="k").action_id == first.action_id
    told = reconstruct(desk.store, run.run_id)
    assert told.possible_side_effects == (first.action_id,)
    assert told.to_reconcile == ()
    (repeat,) = [a for a in told.actions.values() if a["status"] == "duplicate"]
    assert repeat["original_action_id"] == first.action_id


def test_a_cancelled_run_is_told_as_cancelled(desk: Desk) -> None:
    run = desk.run()
    run._record(events.RUN_STARTED, by_principal=True)
    going = RunState(run.run_id, "w", "1", RunStatus.RUNNING, "s", run.identity())
    desk.store.save_run(run.run_id, going.as_json())
    run.end()
    assert reconstruct(desk.store, run.run_id).status == "cancelled"

"""Everything around the guard can fail. None of it may become an effect nobody ordered,
an effect nobody recorded, or an answer that says too much."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from causeway.contracts.action import ExecutionReceipt, ResultClass
from causeway.contracts.store import ActionStatus
from causeway.errors import (
    ApprovalRequired,
    CausewayError,
    ContractViolation,
    NotExecuted,
    OutcomeUnknown,
    PolicyDenied,
    StoreUnavailable,
)
from guard_kit import (
    LEND,
    NOTICE,
    READ,
    REFUND,
    Desk,
    WatchedMemory,
    assert_says_little,
    fields_only,
    raising,
)

S = ActionStatus


def retryable(desk: Desk, call: Callable[[], object], reason: str) -> None:
    """Refused for now: no effect, a vague answer, and the exact reason on file."""
    with pytest.raises(PolicyDenied) as caught:
        call()
    assert_says_little(caught.value)
    assert caught.value.retryable is True
    assert str(caught.value) == "unavailable"
    assert desk.why(caught.value.action_id) == reason


# -- the broker, the systems of record, the material to review ----------------------


def test_broker_down_before_anything_ran(desk: Desk) -> None:
    desk.broker.down = True
    run = desk.run()
    retryable(desk, lambda: run.act("lend_tool", LEND, key="k"), "credential_unavailable")
    assert not desk.library.landed
    desk.broker.down = False
    assert run.act("lend_tool", LEND, key="k").result_class is ResultClass.SUCCESS


def test_broker_down_does_not_cost_the_approval(desk: Desk) -> None:
    _, pause = desk.approved()
    desk.broker.down = True
    for _ in range(2):
        retryable(desk, lambda: desk.resume(pause), "credential_unavailable")
    assert desk.status(pause.action_id) is S.WAITING
    desk.broker.down = False
    assert desk.resume(pause).verified is True
    assert desk.library.did("refund_deposit") == 1


def test_facts_down_while_waiting(desk: Desk) -> None:
    _, pause = desk.approved()
    desk.library.facts_down = True
    retryable(desk, lambda: desk.resume(pause), "fact_unavailable")
    assert desk.status(pause.action_id) is S.WAITING and not desk.library.landed
    desk.library.facts_down = False
    assert desk.resume(pause).verified is True


def test_facts_down_at_the_start(desk: Desk) -> None:
    desk.library.facts_down = True
    run = desk.run()
    retryable(desk, lambda: run.act("lend_tool", LEND, key="k"), "fact_unavailable")
    assert desk.judge.calls == 0 and not desk.library.landed


def test_the_letter_cannot_be_read_while_waiting(desk: Desk) -> None:
    _, pause = desk.approved("send_notice", NOTICE)
    text = desk.library.letters.pop("L-1")
    retryable(desk, lambda: desk.resume(pause), "fact_unavailable")
    desk.library.letters["L-1"] = text
    assert desk.resume(pause).verified is True


def test_a_repeat_of_a_waiting_action_fails_like_a_resume(desk: Desk) -> None:
    """Asking again under the same key continues the first action. What goes wrong there
    has to come back whole: the first action's id, and whether trying again helps."""
    run, pause = desk.approved()
    run.pending = None  # a caller that remembers only its key
    desk.library.facts_down = True
    with pytest.raises(PolicyDenied) as caught:
        run.act("refund_deposit", REFUND, key="k-1")
    assert (caught.value.action_id, caught.value.retryable) == (pause.action_id, True)
    denials = [e for e in desk.store.events() if e.event_type == "policy.denied"]
    assert [e.action_id for e in denials] == [pause.action_id]
    desk.library.facts_down = False
    assert run.act("refund_deposit", REFUND, key="k-1").action_id == pause.action_id


@pytest.mark.parametrize("bad", [None, {"reference": "x"}, 7])
def test_a_handler_that_returns_nonsense(desk: Desk, bad: Any) -> None:
    odd = Desk(
        desk.store,
        change=fields_only("lend_tool", lambda c: replace(c, handler=lambda i, g: bad)),
    )
    with pytest.raises(OutcomeUnknown) as caught:
        odd.run().act("lend_tool", LEND, key="k")
    assert odd.status(caught.value.action_id) is S.UNKNOWN


def test_a_verifier_that_fails_is_not_a_yes(desk: Desk) -> None:
    def broken(intent: Any, result: Any) -> bool:
        raise ConnectionError("catalogue down")

    odd = Desk(desk.store, change=fields_only("lend_tool", lambda c: replace(c, verifier=broken)))
    with pytest.raises(OutcomeUnknown) as caught:
        odd.run().act("lend_tool", LEND, key="k")
    assert odd.status(caught.value.action_id) is S.UNVERIFIED


def test_an_interrupted_handler_leaves_the_truth_behind(desk: Desk) -> None:
    desk.library.after = raising(KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        desk.run().act("lend_tool", LEND, key="k")
    (record,) = desk.store.actions()
    assert record.status is S.UNKNOWN


# -- the store ----------------------------------------------------------------------

TROUBLE: dict[str, dict[str, Any]] = {
    "refused once": {"at": "fail_before", "stay_down": False},
    "refused and stays down": {"at": "fail_before", "stay_down": True},
    "saved but said no": {"at": "fail_after", "stay_down": False},
    "saved, said no and stays down": {"at": "fail_after", "stay_down": True},
}


def writes_in(desk_for: Callable[[], Desk], prepare: Any, act: Any) -> int:
    desk = desk_for()
    ready = prepare(desk)
    before = desk.store.writes
    act(desk, ready)
    return int(desk.store.writes - before)


def prepare_lend(desk: Desk) -> Any:
    return desk.run()


def do_lend(desk: Desk, run: Any) -> ExecutionReceipt:
    receipt: ExecutionReceipt = run.act("lend_tool", LEND, key="k-1")
    return receipt


def prepare_refund(desk: Desk) -> Any:
    return desk.approved()


def do_refund(desk: Desk, ready: Any) -> ExecutionReceipt:
    receipt: ExecutionReceipt = ready[0].act("refund_deposit", REFUND, key="k-1")
    return receipt


JOURNEYS = {
    "lend_tool": (prepare_lend, do_lend, 12),
    "refund_deposit": (prepare_refund, do_refund, 6),
}


@pytest.mark.parametrize("trouble", TROUBLE)
@pytest.mark.parametrize(
    ("what", "turn"),
    [(what, turn) for what, (_, _, count) in JOURNEYS.items() for turn in range(1, count + 1)],
)
def test_the_store_fails_at_each_write(desk: Desk, what: str, turn: int, trouble: str) -> None:
    """Whatever write breaks, and however: the caller hears "no" or "unknown", never a
    success and never the store's own message. After recovery one retry gives one effect."""
    prepare, act, _ = JOURNEYS[what]
    ready = prepare(desk)
    store, how = desk.store, TROUBLE[trouble]
    setattr(store, how["at"], store.writes + turn)
    store.stay_down = how["stay_down"]

    with pytest.raises(CausewayError) as caught:
        act(desk, ready)
    error = caught.value
    assert_says_little(error)
    effects = desk.library.did(what)
    if effects:
        assert isinstance(error, OutcomeUnknown), "an effect was reported as a refusal"
    elif isinstance(error, OutcomeUnknown):
        # The start was saved and reported as failed. The guard cannot tell that from
        # another process having started it, so it does not promise that nothing ran.
        assert desk.status(error.action_id) is S.STARTED
    else:
        assert isinstance(error, PolicyDenied) and error.retryable, "nothing ran: try later"

    store.heal()
    desk.guard.recover()
    for record in store.actions():
        assert record.status not in (S.PROPOSED, S.STARTED)
        if record.status is S.UNKNOWN:
            try:
                desk.guard.reconcile(record.intent.action_id)
            except NotExecuted:
                assert effects == 0
            else:
                assert effects == 1
    store.verify()

    run = desk.run()
    try:
        run.act(what, LEND if what == "lend_tool" else REFUND, key="k-1")
    except ApprovalRequired as pause:
        desk.vote(pause.approval_id)
        desk.resume(pause)
    except PolicyDenied:
        # Waiting under the first run's name. That run continues it.
        desk.resume(ready[1])
    assert desk.library.did(what) == 1
    assert [r.status for r in store.actions()].count(S.SUCCEEDED) == 1


def test_the_table_of_writes_is_complete(tmp_path: Any) -> None:
    """If the guard writes more often one day, the test above must follow."""
    for prepare, act, count in JOURNEYS.values():
        # The last write only records time after the guard returned. Its failure
        # is tested separately because the receipt is already on file.
        assert writes_in(lambda: Desk(WatchedMemory()), prepare, act) == count + 1


def test_an_approval_survives_a_store_that_blinked(desk: Desk) -> None:
    """One failed write is the world being unavailable, not a reason to ask people again."""
    _, pause = desk.approved()
    desk.store.fail_before = desk.store.writes + 1
    with pytest.raises(PolicyDenied) as caught:
        desk.resume(pause)
    assert caught.value.retryable
    assert desk.status(pause.action_id) is S.WAITING
    assert desk.resume(pause).verified is True


# -- races ---------------------------------------------------------------------------


@pytest.mark.parametrize("racers", [2, 8])
def test_many_resumes_one_effect(desk: Desk, racers: int) -> None:
    """The losers are told that the outcome is not theirs to know yet, or get the receipt."""
    _, pause = desk.approved()
    together, answers = threading.Barrier(racers), []

    def resume() -> None:
        together.wait()
        try:
            answers.append(desk.resume(pause).result_class.value)
        except CausewayError as error:
            assert_says_little(error)
            answers.append(type(error).__name__)

    threads = [threading.Thread(target=resume) for _ in range(racers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert desk.library.did("refund_deposit") == 1
    assert answers.count("success") == 1
    assert set(answers) <= {"success", "duplicate", "OutcomeUnknown"}
    assert desk.status(pause.action_id) is S.SUCCEEDED


def test_a_loser_that_was_already_past_its_checks(desk: Desk) -> None:
    """The same race, made to happen: another resume wins while this one gets its credential."""
    _, pause = desk.approved()

    def other_wins() -> None:
        desk.broker.when_asked = lambda: None
        desk.resume(pause)

    desk.broker.when_asked = other_wins
    # By the time this one loses, the other has finished, so the answer is known.
    assert desk.resume(pause).result_class is ResultClass.DUPLICATE
    assert desk.library.did("refund_deposit") == 1
    assert desk.status(pause.action_id) is S.SUCCEEDED


def test_a_store_that_cannot_be_read_is_unavailable(desk: Desk) -> None:
    run, _ = desk.approved()
    read = type(desk.store).action

    def down(action_id: str) -> Any:
        raise StoreUnavailable("volume /srv/ledger is gone")

    desk.store.action = down
    with pytest.raises(PolicyDenied) as caught:
        run.act("refund_deposit", REFUND, key="k-1")
    assert_says_little(caught.value)
    assert caught.value.retryable and run.pending is not None
    desk.store.action = lambda action_id: read(desk.store, action_id)
    assert run.act("refund_deposit", REFUND, key="k-1").verified is True


def test_a_loser_against_a_refusal_hears_a_refusal(desk: Desk) -> None:
    """If the other attempt was refused, nothing is unknown: it did not happen."""
    _, pause = desk.approved()

    def other_is_refused() -> None:
        desk.broker.when_asked = lambda: None
        desk.library.facts["address_confirmed"] = False
        desk.refused(lambda: desk.resume(pause))

    desk.broker.when_asked = other_is_refused
    desk.refused(lambda: desk.resume(pause))
    assert desk.status(pause.action_id) is S.STALE and not desk.library.landed


@pytest.mark.parametrize(
    "error",
    [
        NotExecuted("member 1001 is on hold"),
        OutcomeUnknown("member 1001 is on hold", action_id="act_other"),
        ApprovalRequired("member 1001", action_id="act_x", approval_id="apr_x", run_id="run_x"),
    ],
)
def test_an_applications_code_cannot_speak_for_the_guard(desk: Desk, error: CausewayError) -> None:
    """Only the guard says "waiting", "unknown" or "did not run". From an application's
    validator the same words are a failure: told in public codes, and put on file."""
    odd = Desk(
        desk.store,
        change=fields_only(
            "lend_tool",
            lambda c: replace(c, semantic_validators=(lambda arguments: raising(error)(),)),
        ),
    )
    with pytest.raises(PolicyDenied) as caught:
        odd.run().act("lend_tool", LEND, key="k")
    assert_says_little(caught.value)
    assert odd.why(caught.value.action_id) == error.reason_code
    assert not odd.library.landed


# -- repeats --------------------------------------------------------------------------


def test_another_run_learns_that_it_happened_and_not_what_came_back(desk: Desk) -> None:
    first = desk.run().act("lend_tool", LEND, key="k")
    assert first.output == {"reference": "REF-1"}
    again = desk.run().act("lend_tool", LEND, key="k")
    assert again.result_class is ResultClass.DUPLICATE and again.output == {}
    assert desk.library.did("lend_tool") == 1


def test_a_read_is_never_answered_from_memory(desk: Desk) -> None:
    run = desk.run()
    run.act("read_member", READ, key="k")
    desk.store.set_switch("capability:read_member", off=True, by="ops", reason="test")
    assert desk.refused(lambda: run.act("read_member", READ, key="k")) == "kill_switch"


# -- proposals nobody is working on ----------------------------------------------------


def stranded(desk: Desk) -> str:
    """The store goes away while the judge thinks. Gives the id of what is left."""

    def store_goes_away() -> None:
        desk.store.fail_before, desk.store.stay_down = desk.store.writes + 1, True

    desk.judge.when_asked = store_goes_away
    with pytest.raises(PolicyDenied) as caught:
        desk.run().act("lend_tool", LEND, key="k")
    desk.judge.when_asked = lambda: None
    desk.store.heal()
    desk.store.stay_down = False
    action_id = str(caught.value.action_id)
    assert desk.status(action_id) is S.PROPOSED
    return action_id


def test_a_stranded_proposal_lets_go_of_its_key(desk: Desk) -> None:
    left = stranded(desk)
    run = desk.run()
    with pytest.raises(OutcomeUnknown):
        run.act("lend_tool", LEND, key="k")
    desk.wait(minutes=5)
    with pytest.raises(OutcomeUnknown):
        run.act("lend_tool", LEND, key="k")
    desk.wait(seconds=1)
    receipt = run.act("lend_tool", LEND, key="k")
    assert receipt.result_class is ResultClass.SUCCESS and receipt.action_id != left
    assert desk.status(left) is S.DENIED and desk.why(left) == "proposal_expired"
    assert desk.library.did("lend_tool") == 1
    with pytest.raises(NotExecuted):
        desk.guard.reconcile(left)
    desk.store.verify()


@pytest.mark.parametrize("what", ["lend_tool", "refund_deposit"])
def test_a_process_that_was_only_slow_loses_cleanly(desk: Desk, what: str) -> None:
    """It is alive after all, with its judge still thinking, when another takes the key."""
    asked = LEND if what == "lend_tool" else REFUND
    other: list[str] = []

    def another_comes_along() -> None:
        desk.judge.when_asked = lambda: None
        desk.wait(minutes=6)
        run = desk.run()
        try:
            other.append(run.act(what, asked, key="k").action_id)
        except ApprovalRequired as pause:
            desk.vote(pause.approval_id, signed_in=desk.now)
            other.append(desk.resume(pause).action_id)

    desk.judge.when_asked = another_comes_along
    slow = desk.run()
    with pytest.raises(PolicyDenied) as caught:
        slow.act(what, asked, key="k")
    assert_says_little(caught.value)
    assert (str(caught.value), caught.value.retryable) == ("unavailable", True)
    assert desk.library.did(what) == 1
    assert desk.status(str(caught.value.action_id)) is S.DENIED
    assert desk.queue() == ()
    again = slow.act(what, asked, key="k")
    assert (again.result_class, again.action_id) == (ResultClass.DUPLICATE, other[0])
    assert desk.library.did(what) == 1


@pytest.mark.parametrize("status", [S.WAITING, S.STARTED, S.UNKNOWN])
def test_only_a_proposal_expires(desk: Desk, status: S) -> None:
    """Anything further along may have had an effect, or has a person's time in it."""
    run = desk.run()

    def store_goes_away() -> None:
        desk.store.fail_before, desk.store.stay_down = desk.store.writes + 1, True

    if status is S.WAITING:
        action_id = desk.waiting(run=run, key="k")[1].action_id
    else:
        desk.library.after = raising(TimeoutError())
        if status is S.STARTED:
            desk.library.before = store_goes_away
        with pytest.raises(OutcomeUnknown) as caught:
            run.act("lend_tool", LEND, key="k")
        desk.store.heal()
        desk.store.stay_down = False
        action_id = caught.value.action_id
    assert desk.status(action_id) is status
    desk.wait(hours=1)
    with pytest.raises((ApprovalRequired, OutcomeUnknown)):
        fresh = desk.run(run_id=run.run_id)
        desk.guard.resume(action_id, run_id=run.run_id, caller=fresh.delegation)
    assert desk.status(action_id) is status


def test_a_question_about_an_action_that_was_lost_is_never_put(desk: Desk) -> None:
    """The slow process was about to put the question in the queue when the other one took
    the key. Nobody may be asked about an action that is over."""
    opened, move = [], desk.store.move_action

    def another_takes_the_key(action_id: str, *, approval: Any = None, **how: Any) -> Any:
        if approval is not None:
            opened.append(approval)
            if len(opened) == 1:
                desk.wait(minutes=6)
                with pytest.raises(ApprovalRequired):
                    desk.run().act("refund_deposit", REFUND, key="k")
        return move(action_id, approval=approval, **how)

    desk.store.move_action = another_takes_the_key
    with pytest.raises(PolicyDenied) as caught:
        desk.run().act("refund_deposit", REFUND, key="k")
    assert (str(caught.value), caught.value.retryable) == ("unavailable", True)
    lost, kept = opened
    assert lost.action_id == caught.value.action_id
    assert [i.approval_id for i in desk.queue()] == [kept.approval_id]
    with pytest.raises(ContractViolation, match="there is no approval"):
        desk.vote(lost.approval_id)
    desk.vote(kept.approval_id, signed_in=desk.now)
    assert desk.resume(kept).verified is True
    assert desk.library.did("refund_deposit") == 1

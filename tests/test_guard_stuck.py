"""What nobody can settle, what nobody is running any more, and who may say so.

These began as a payment that ran twice, and as a command that said "nothing to reconcile"
about a payment that nobody had written an end for.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import ExitStack, suppress
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from causeway.contracts.delegation import BreakGlass
from causeway.contracts.store import ActionStatus
from causeway.errors import (
    ApprovalRequired,
    ConfigurationError,
    ContractViolation,
    NotExecuted,
    OutcomeUnknown,
    PolicyDenied,
    StoreUnavailable,
)
from causeway.evidence import events
from causeway.gateway import store_watch, transaction_guard
from causeway.registry.capability import Capability
from causeway.stores import MemoryStore, SqliteStore
from guard_kit import (
    AUDITOR,
    LEND,
    NOTICE,
    REFUND,
    Desk,
    ToolLibrary,
    fields_only,
    nothing_ran,
    raising,
)

S = ActionStatus
HERE = Path(__file__).parent


# -- another version ---------------------------------------------------------------


def in_doubt(desk: Desk) -> str:
    """Lend a tool and never hear how it went. The effect is in the world."""
    desk.library.after = raising(TimeoutError("no answer"))
    with pytest.raises(OutcomeUnknown) as caught:
        desk.run().act("lend_tool", LEND, key="k")
    desk.library.after = lambda: None
    return caught.value.action_id


@pytest.mark.parametrize("says", [False, True])
def test_another_version_cannot_say_what_became_of_it(store: Any, says: bool) -> None:
    """It may look in another system, find nothing, and free the key for a second payment."""
    first = Desk(store)
    action_id = in_doubt(first)
    asked: list[Any] = []

    def version_99(capability: Capability) -> Capability:
        def reconciler(intent: Any, key: Any) -> bool:
            asked.append(key)
            return says

        return replace(capability, version="99", reconciler=reconciler)

    with pytest.warns(RuntimeWarning, match=f"{action_id} \\(lend_tool@1\\)"):
        desk = Desk(store, first.library, change=fields_only("lend_tool", version_99))
    with pytest.raises(OutcomeUnknown, match="lend_tool@1"):
        desk.guard.reconcile(action_id)
    assert not asked and desk.status(action_id) is S.UNKNOWN
    with pytest.raises(OutcomeUnknown) as again:
        desk.run().act("lend_tool", LEND, key="k")
    assert again.value.action_id == action_id
    assert desk.library.did("lend_tool") == 1
    # The version that ran it still can. It does not take over from the newer one.
    with pytest.warns(RuntimeWarning, match="a newer release replaced"):
        old = Desk(store, first.library)
    assert old.guard.reconcile(action_id).verified is True


@pytest.mark.parametrize("says", [False, True, None])
def test_a_version_that_says_it_can_answer_is_asked(store: Any, says: bool | None) -> None:
    first = Desk(store)
    action_id = in_doubt(first)

    def version_2(capability: Capability) -> Capability:
        return replace(
            capability,
            version="2",
            reconciler=lambda intent, key: says,
            reconciles_versions=frozenset({"1"}),
        )

    desk = Desk(store, first.library, change=fields_only("lend_tool", version_2))
    if says:
        assert desk.guard.reconcile(action_id).verified is True
    else:
        with pytest.raises(OutcomeUnknown if says is None else NotExecuted):
            desk.guard.reconcile(action_id)
    ends = {True: S.SUCCEEDED, False: S.NOT_EXECUTED, None: S.UNKNOWN}
    assert desk.status(action_id) is ends[says]


def test_a_capability_that_is_gone_leaves_the_action_unknown(desk: Desk) -> None:
    action_id = in_doubt(desk)
    del desk.guard._registry._by_id["lend_tool"]
    with pytest.raises(OutcomeUnknown):
        desk.guard.reconcile(action_id)
    assert desk.status(action_id) is S.UNKNOWN
    assert [item.action_id for item in desk.guard.beyond_reconciling()] == [action_id]


def test_an_approval_does_not_carry_over_to_another_version(store: Any) -> None:
    desk = Desk(store)
    _, pause = desk.approved()
    newer = Desk(
        store,
        desk.library,
        change=fields_only(
            "refund_deposit",
            lambda c: replace(c, version="2", reconciles_versions=frozenset({"1"})),
        ),
    )
    assert newer.refused(lambda: newer.resume(pause)) == "stale_version"


@pytest.mark.parametrize("named", ["1", {"1"}, frozenset({1}), frozenset({""})])
def test_the_versions_are_a_set_of_names(named: Any) -> None:
    """ "1" is a part of "10", and a string would be searched for its parts."""
    with pytest.raises(ConfigurationError, match="reconciles_versions"):
        Desk(MemoryStore(), change=lambda c: replace(c, reconciles_versions=named))


# -- started, and nobody is running it ---------------------------------------------


@pytest.fixture
def two(tmp_path: Path) -> Iterator[tuple[Desk, Desk]]:
    """Two servers on one file, as far as the store can see."""
    with ExitStack() as stack:
        library = ToolLibrary()
        stores = [stack.enter_context(SqliteStore(tmp_path / "s.db")) for _ in range(2)]
        yield Desk(stores[0], library), Desk(stores[1], library)


def left_started(desk: Desk) -> str:
    """The handler ran, and then the store failed."""
    real = desk.store.move_action

    def broken(action_id: str, *, expected: ActionStatus, **how: Any) -> Any:
        if expected is S.STARTED:
            raise StoreUnavailable("disk full")
        return real(action_id, expected=expected, **how)

    desk.store.move_action = broken
    with pytest.raises(OutcomeUnknown) as caught:
        desk.run().act("lend_tool", LEND, key="k")
    desk.store.move_action = real
    assert desk.status(caught.value.action_id) is S.STARTED
    return caught.value.action_id


def test_an_action_without_an_end_is_named(desk: Desk) -> None:
    action_id = left_started(desk)
    assert [item.action_id for item in desk.guard.stuck()] == [action_id]
    assert desk.status(action_id) is S.STARTED, "naming it changes nothing"


def test_an_action_that_runs_in_this_process_is_left_alone(desk: Desk) -> None:
    said: list[Any] = []

    def look() -> None:
        (record,) = desk.store.actions(status=S.STARTED)
        desk.wait(hours=2)  # a slow handler is still a running one
        said.append(desk.guard.stuck())
        for touch in (
            desk.guard.recover,
            lambda: desk.guard.mark_unknown(record.intent.action_id, by="ops", reason="slow"),
        ):
            with pytest.raises(ContractViolation, match="this process is running"):
                touch()

    desk.library.before = look
    run = desk.run()
    receipt = run.act("lend_tool", LEND, key="k")
    assert said == [()] and desk.status(receipt.action_id) is S.SUCCEEDED
    assert not transaction_guard._here


def test_what_may_run_in_another_process_is_left_alone(two: tuple[Desk, Desk]) -> None:
    here, there = two
    action_id = left_started(there)
    mark = lambda: here.guard.mark_unknown(action_id, by="ops-1", reason="gone")  # noqa: E731
    assert here.guard.stuck() == ()
    with pytest.raises(ContractViolation, match="may still be running"):
        mark()
    with pytest.raises(ContractViolation, match="somebody else has the store open"):
        here.guard.recover()
    here.wait(minutes=15, seconds=1)
    assert [item.action_id for item in here.guard.stuck()] == [action_id]
    with pytest.raises(ContractViolation, match="mark_unknown"):
        here.guard.recover()  # it takes everything, so time does not help
    assert here.status(action_id) is S.STARTED
    assert mark().status is S.UNKNOWN


def test_once_the_other_process_is_gone_no_time_has_to_pass(two: tuple[Desk, Desk]) -> None:
    here, there = two
    action_id = left_started(there)
    there.store.close()
    assert [item.action_id for item in here.guard.stuck()] == [action_id]
    assert [r.intent.action_id for r in here.guard.recover()] == [action_id]


def test_one_stuck_action_is_marked_and_the_others_run_on(desk: Desk) -> None:
    stuck = left_started(desk)
    marked: list[Any] = []

    def meanwhile() -> None:
        marked.append(desk.guard.mark_unknown(stuck, by="ops-1", reason="server 2 is gone"))

    desk.library.before = meanwhile
    other = desk.run().act("lend_tool", {**LEND, "tool_id": "T-043"}, key="k-2")
    assert desk.status(other.action_id) is S.SUCCEEDED and marked[0].status is S.UNKNOWN
    (event,) = desk.events(events.ACTION_UNKNOWN)
    assert (event.actor, event.action_id) == ("ops-1", stuck)
    assert dict(event.payload) == {"cause": "marked_by_person"}
    detail = desk.store.protected(event.protected_ref, reader=AUDITOR, reason="test")
    assert detail["reason"] == "server 2 is gone"
    assert desk.guard.reconcile(stuck).verified is True
    assert desk.library.did("lend_tool") == 2


def test_only_a_stuck_action_can_be_marked_and_by_somebody(desk: Desk) -> None:
    done = desk.run().act("lend_tool", LEND, key="k-9").action_id
    stuck = left_started(desk)
    for action_id, by, why in ((done, "ops", "x"), (stuck, " ", "x"), (stuck, "ops", " ")):
        with pytest.raises(ContractViolation):
            desk.guard.mark_unknown(action_id, by=by, reason=why)
    assert (desk.status(done), desk.status(stuck)) == (S.SUCCEEDED, S.STARTED)


def test_a_payment_in_a_real_other_process_is_not_touched(tmp_path: Path) -> None:
    code = """
import sys
from pathlib import Path
from causeway.stores import SqliteStore
from guard_kit import LEND, Desk, ToolLibrary
def busy():
    print("running", flush=True)
    sys.stdin.readline()
desk = Desk(SqliteStore(sys.argv[1]), ToolLibrary(before=busy))
print(desk.run().act("lend_tool", LEND, key="k").result_class, flush=True)
"""
    path = os.pathsep.join([str(HERE), str(HERE.parent / "src")])
    with subprocess.Popen(
        [sys.executable, "-c", code, str(tmp_path / "s.db")],
        env={**os.environ, "PYTHONPATH": path},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as child:
        assert child.stdout is not None and child.stdin is not None
        assert child.stdout.readline().strip() == "running"
        with SqliteStore(tmp_path / "s.db") as store:
            desk = Desk(store)
            (item,) = store.overview({S.STARTED})
            assert desk.guard.stuck() == ()
            for touch in (
                desk.guard.recover,
                lambda: desk.guard.mark_unknown(item.action_id, by="ops", reason="?"),
            ):
                with pytest.raises(ContractViolation):
                    touch()
            child.stdin.write("go on\n")
            child.stdin.flush()
            assert child.stdout.readline().strip() == "success"
            assert desk.status(item.action_id) is S.SUCCEEDED
            store.verify()


# -- a question and its event ------------------------------------------------------


class Died(BaseException):
    """The process ends here. An ordinary error would be caught and tidied up."""


def test_a_question_is_put_with_its_event_or_not_at_all(desk: Desk) -> None:
    real = desk.store._append

    def dies(db: Any, draft: Any, **how: Any) -> Any:
        if draft.event_type == events.APPROVAL_REQUESTED:
            raise Died
        return real(db, draft, **how)

    desk.store._append = dies
    with pytest.raises(Died):
        desk.run().act("refund_deposit", REFUND, key="k")
    desk.store._append = real
    assert desk.queue() == () and desk.events(events.APPROVAL_REQUESTED) == []
    (left,) = desk.store.actions()
    assert left.status is S.PROPOSED and left.approval_id is None
    desk.guard.recover()
    desk.waiting(key="k")
    assert len(desk.queue()) == len(desk.events(events.APPROVAL_REQUESTED)) == 1


def emergency(desk: Desk) -> tuple[Any, BreakGlass]:
    desk.library.facts_down = True
    declared = BreakGlass("the members system is down", "clerk-ines", desk.now + timedelta(days=2))
    return desk.run(emergency=declared), declared


def test_a_review_is_opened_with_its_event_and_its_date(desk: Desk) -> None:
    run, declared = emergency(desk)
    real = desk.store._append

    def dies(db: Any, draft: Any, **how: Any) -> Any:
        if draft.event_type == events.EMERGENCY_REVIEW_OPENED:
            raise Died
        return real(db, draft, **how)

    desk.store._append = dies
    with pytest.raises(Died):
        run.act("lend_tool", LEND, key="k")
    desk.store._append = real
    assert desk.queue() == () and not desk.library.landed
    desk.guard.recover()
    run, declared = emergency(desk)
    run.act("lend_tool", LEND, key="k")
    (entry,) = desk.queue()
    (event,) = desk.events(events.EMERGENCY_REVIEW_OPENED)
    assert event.payload["approval_id"] == entry.approval_id
    assert event.payload["review_by"] == "2026-05-06T09:00:00.000000Z"
    assert entry.expires_at == declared.review_by


# -- how long it took --------------------------------------------------------------


@pytest.fixture
def ticking(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The clock a handler is measured with. Only the test moves it."""
    now = [100.0]
    monkeypatch.setattr(transaction_guard, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


@pytest.mark.parametrize(
    ("ends", "kind"),
    [
        ("well", events.ACTION_SUCCEEDED),
        ("in doubt", events.ACTION_UNVERIFIED),
        ("badly", events.ACTION_UNKNOWN),
        ("without effect", events.ACTION_NOT_EXECUTED),
    ],
)
def test_an_outcome_says_how_long_the_handler_ran(
    desk: Desk, ticking: list[float], ends: str, kind: str
) -> None:
    def works() -> None:
        ticking[0] += 1.2341
        desk.now -= timedelta(hours=1)  # somebody sets the wall clock

    desk.library.before = works
    if ends == "badly":
        desk.library.after = raising(TimeoutError("no answer"))
    if ends == "in doubt":
        desk.library.confirms = False
    if ends == "without effect":
        desk.library.before = lambda: (works(), raising(nothing_ran())())[0]
    with suppress(OutcomeUnknown, NotExecuted):
        desk.run().act("lend_tool", LEND, key="k")
    (event,) = desk.events(kind)
    assert event.payload["duration_ms"] == 1235


def test_no_time_is_given_for_a_handler_that_did_not_run(desk: Desk) -> None:
    """Nought would be a claim, and on a refusal a time tells what was looked at."""
    desk.library.facts["member_in_good_standing"] = False
    with pytest.raises(PolicyDenied):
        desk.run().act("lend_tool", LEND, key="k-0")
    desk.library.facts["member_in_good_standing"] = True
    stuck = left_started(desk)
    desk.guard.mark_unknown(stuck, by="ops", reason="gone")
    told = desk.store.events()
    assert {events.POLICY_DENIED, events.ACTION_UNKNOWN} <= {e.event_type for e in told}
    assert [e for e in told if "duration_ms" in e.payload] == []


# -- the store fails, and somebody hears of it -------------------------------------

SECRET = "Wilhelmina-Ostrander"


def lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == store_watch.LOGGER_NAME]


def test_a_write_that_fails_after_the_effect_is_heard_of(
    desk: Desk, caplog: pytest.LogCaptureFixture
) -> None:
    action_id = left_started(desk)
    assert desk.library.did("lend_tool") == 1
    assert lines(caplog) == [
        f"store write failed action={action_id} event={name} error=StoreUnavailable"
        for name in (events.ACTION_SUCCEEDED, events.ACTION_UNKNOWN)
    ]
    assert {r.levelno for r in caplog.records} == {logging.ERROR}


def test_nothing_protected_gets_into_the_log(
    desk: Desk, caplog: pytest.LogCaptureFixture
) -> None:
    """Every write of a run fails in turn, with an error that quotes what it was given."""
    caplog.set_level(logging.DEBUG)
    real = {name: getattr(desk.store, name) for name in sorted(store_watch._WRITES)}
    names: set[str] = set()

    class Quoting(Exception):
        pass

    Quoting.__name__ = f"Error about {SECRET}"

    def failing(name: str) -> Callable[..., Any]:
        def fail(*args: Any, **how: Any) -> Any:
            names.add(name)
            raise Quoting(SECRET, args, how)

        return fail

    asks = (
        ("lend_tool", {**LEND, "remark": SECRET}),
        ("change_address", {"member_id": "M-1001", "address": SECRET}),
        ("send_notice", NOTICE),
    )
    for turn, (name, write) in enumerate(real.items()):
        for number, (capability, arguments) in enumerate(asks):
            run = desk.run()
            setattr(desk.store, name, failing(name))
            with suppress(PolicyDenied, OutcomeUnknown, ApprovalRequired):
                run.act(capability, arguments, key=f"{SECRET} {turn} {number}", note=SECRET)
            setattr(desk.store, name, write)
    run, _ = emergency(desk)
    desk.store.save_review = failing("save_review")
    with pytest.raises(PolicyDenied):
        run.act("lend_tool", LEND, key="k-e")
    desk.store.save_review = real["save_review"]
    from guard_kit import LEAD
    from test_guard_items import ASK, Loans

    loans = Loans()
    batch = Desk(MemoryStore(), loans, change=fields_only("lend_tool", loans.batch))
    loans.after = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown) as lost:
        batch.run().act("lend_tool", ASK, key="loan")
    batch.platform.approvals.settle(action_id=lost.value.action_id, person=LEAD, happened=True,
                                    reason="I checked the loan records", now=batch.now)
    batch.store.verify_settled = failing("verify_settled")
    with pytest.raises(Quoting):
        batch.guard.reconcile(lost.value.action_id)
    from test_guard_last_moment import address_book

    batch = Desk(desk.store, loans, change=lambda cap: loans.batch(cap)
                 if cap.id == "take_back" else address_book(cap))
    batch.store.start_item = failing("start_item")
    loans.after = lambda: None
    with pytest.raises(OutcomeUnknown):
        batch.run().act("take_back", ASK, key="return")
    assert names == set(real), "each of them was made to fail"
    said = lines(caplog)
    shape = r"store write failed action=(act_[0-9A-Z]{26}|\?) event=[a-z_.,-]+ error=\?"
    assert said and all(re.fullmatch(shape, line) for line in said), said
    for r in caplog.records:
        if r.name == store_watch.LOGGER_NAME:
            assert SECRET not in repr(vars(r)) and "M-1001" not in repr(vars(r))
            assert r.exc_info is None


def test_a_slow_write_is_heard_of_and_an_ordinary_refusal_is_not(
    desk: Desk, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk.store.set_switch("capability:take_back", off=True, by="ops", reason="x")
    with pytest.raises(PolicyDenied):
        desk.run().act("take_back", {"member_id": "M-1001", "tool_id": "T-1"}, key="k")
    assert lines(caplog) == []
    monkeypatch.setattr(store_watch, "SLOW_SECONDS", -1.0)
    receipt = desk.run().act("lend_tool", LEND, key="k")
    slow = [line for line in lines(caplog) if f"action={receipt.action_id}" in line]
    assert any(re.search(r"slow .* event=tool.action_started seconds=\d", line) for line in slow)


def test_whoever_loses_a_race_wakes_nobody(
    desk: Desk, caplog: pytest.LogCaptureFixture
) -> None:
    _, pause = desk.approved()
    caplog.set_level(logging.INFO)
    real = desk.store.begin_action

    def after_the_other(*args: Any, **how: Any) -> Any:
        desk.store.begin_action = real
        assert desk.resume(pause).verified is True
        return real(*args, **how)

    desk.store.begin_action = after_the_other
    with suppress(PolicyDenied, OutcomeUnknown):
        desk.resume(pause)
    said = [r.levelno for r in caplog.records if r.name == store_watch.LOGGER_NAME]
    assert desk.library.did("refund_deposit") == 1
    assert said and set(said) == {logging.INFO}, lines(caplog)


def test_a_log_that_fails_does_not_spoil_a_payment(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store_watch, "SLOW_SECONDS", -1.0)
    monkeypatch.setattr(store_watch._log, "log", lambda *_: raising(OSError("no space"))())
    assert desk.run().act("lend_tool", LEND, key="k").verified is True


def test_every_write_of_the_guard_is_watched() -> None:
    source = Path(transaction_guard.__file__).read_text()
    used = set(re.findall(r"self\._store\.(\w+)\(", source))
    reads = {
        *("action", "action_by_key", "actions", "alone", "approval", "events", "load_run"),
        *("marks_since", "overview", "people_behind", "refusal", "spend", "switched_off"),
        "address_warnings", "check_payment",
        "raise_run_class",  # Without a class argument this only reads.
    }
    assert used <= store_watch._WRITES | reads, "a new call is neither watched nor a read"
    assert used >= store_watch._WRITES

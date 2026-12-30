"""Only known returns free units. Reading a limit must let another worker stop work."""

from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from causeway.errors import PolicyDenied
from causeway.profiles import load_profile
from causeway.stores import SqliteStore, codec
from guard_kit import CLERK, SELL, Desk
from store_helpers import NOW, begin, check, proposed, record
from store_helpers import checkpoint as run_checkpoint
from test_limits import count_only, quantity


@pytest.mark.parametrize("dispose", [False, True])
def test_aged_return(store, dispose):
    profile = load_profile("general")
    schedule = replace(profile.retention[0], days=1)
    profile = replace(profile, retention=(schedule,))
    old = Desk(store, change=count_only, profile=profile)
    store._clock = lambda: old.now
    args = dict(SELL, quantity=20)
    loan = old.run().act("lend_tool", args, key="loan")
    part = dict(args, quantity=5, return_of=loan.action_id)
    back = old.run().act("take_back", part, key="back")
    old.wait(days=3)
    if dispose:
        store.dispose(before=old.now - timedelta(days=1), retention_class=schedule.id,
                      authority="records")
        assert store.action(back.action_id).redacted
    old.wait(days=28)
    desk = Desk(store, change=quantity, profile=profile, now=old.now)
    run = desk.run(replace(CLERK, authenticated_at=desk.now))
    assert run.act("lend_tool", dict(args, tool_id="T-043"), key="other").verified
    assert run.act("lend_tool", args, key="new").verified
    assert run.act("lend_tool", args, key="last").verified
    assert desk.refused(lambda: run.act("lend_tool", args, key="extra")) == "limit_reached"


def test_return_without_saved_units(store):
    desk = Desk(store, change=quantity)
    args = dict(SELL, quantity=20)
    loan = desk.run().act("lend_tool", args, key="loan")
    part = dict(args, quantity=5, return_of=loan.action_id)
    back = desk.run().act("take_back", part, key="back")
    # The count-only writer kept the argument but did not materialise the measure.
    saved = replace(store.action(back.action_id), quantities={})
    with store._transaction() as db:
        db.execute("UPDATE actions SET body=? WHERE action_id=?",
                   (codec.dumps(saved), back.action_id))
    assert desk.run().act("lend_tool", args, key="new").verified
    assert desk.run().act("lend_tool", dict(args, quantity=5), key="last").verified


@pytest.mark.parametrize("scope", ["all", "tenant:another"])
def test_stop_during_scan(tmp_path, scope):
    path = tmp_path / "store"
    with SqliteStore(path) as store, SqliteStore(path) as peer, ThreadPoolExecutor(1) as pool:
        a = record()
        store.create_action(a, proposed(a))
        limit = check(a, max_amount=Decimal(500))
        scan = store._spent
        writes = []

        def competing(*args):
            if not writes:
                writes.append(pool.submit(
                    peer.set_switch, scope, off=True, by="ops", reason="stop"
                ))
                assert not wait(writes, timeout=1).not_done
                writes[0].result()
            return scan(*args)

        store._spent = competing
        if scope == "all":
            with pytest.raises(PolicyDenied):
                begin(store, a, limits=[limit], switches=("all",))
            assert store.action(a.intent.action_id).status == a.status
        else:
            assert begin(store, a, limits=[limit], switches=("all",)).start_sequence


def checkpoint(path, scheduled):
    with SqliteStore(path, clock=lambda: NOW) as store:
        if scheduled:
            store.use_default_retention("regular", days={"regular": 1})
        run_checkpoint(store, "r", {"name": "Café"}, "run.finished")
    later = NOW + timedelta(days=3)
    with SqliteStore(path, clock=lambda: later) as store:
        store.use_default_retention("regular", days={"regular": 1})
        store.dispose(before=later - timedelta(days=1), retention_class="regular",
                      authority="records")
        return store.load_run("r")


def test_unscheduled(tmp_path):
    assert checkpoint(tmp_path / "store", False) == {"status": "completed", "name": "Café"}


def test_scheduled(tmp_path):
    assert checkpoint(tmp_path / "store", True) == {"status": "completed"}


def test_start_finishes_cleanup(tmp_path, monkeypatch):
    from store_helpers import draft

    path = tmp_path / "store"
    now = NOW
    with SqliteStore(path, clock=lambda: now) as store:
        store.use_default_retention("regular", days={"regular": 1})
        item = record()
        store.create_action(item, proposed(item))
        store.append(draft("app.note", protected={"name": "Café"}))
        now += timedelta(days=3)
        with monkeypatch.context() as m:
            m.setattr(store, "_clean", lambda *args: False)
            with pytest.warns(RuntimeWarning):
                store.dispose(before=now - timedelta(days=1), retention_class="regular",
                              authority="records")
        begin(store, item, limits=[check(item, max_amount=Decimal(500))])
        with store._reading() as db:
            assert not store._setting(db, "disposed_text_left")


def test_old_codes(store):
    from causeway.registry.capability import ArgumentSpec, ArgumentType

    def codes(cap):
        cap = count_only(cap)
        if cap.id not in ("lend_tool", "take_back"):
            return cap
        code = ArgumentSpec("quantity", ArgumentType.STRING, "Units", pattern="Q-[0-9]{1,2}")
        return replace(cap, arguments=(*cap.arguments[:2], code))

    old = Desk(store, change=codes)
    store._clock = lambda: old.now
    old.run().act("lend_tool", dict(SELL, quantity="Q-20"), key="loan")
    old.run().act("take_back", dict(SELL, quantity="Q-5"), key="back")
    old.wait(days=31)
    desk = Desk(store, change=quantity, now=old.now)
    run = desk.run(replace(CLERK, authenticated_at=desk.now))
    assert run.act("lend_tool", dict(SELL, quantity=20), key="new").verified


def test_early_state(store):
    now = NOW
    store._clock = lambda: now
    store.swap_run("r", {"name": "Café"}, was=None)
    store.use_default_retention("regular", days={"regular": 1})
    run_checkpoint(store, "r", {"name": "Café"}, "run.finished")
    now += timedelta(days=3)
    store.dispose(before=now - timedelta(days=1), retention_class="regular", authority="records")
    assert store.load_run("r") == {"name": "Café", "status": "completed"}


def last_place(store, clock):
    a, b = record(resource="a"), record(resource="b")
    for item in (a, b):
        store.create_action(item, proposed(item))
    begin(store, a, now=NOW)
    limit = check(b, max_amount=Decimal(60), window=timedelta(minutes=2))
    return begin(store, b, clock=clock, limits=[limit])


def test_exact_window(store):
    end = NOW + timedelta(minutes=2)
    assert last_place(store, lambda: end).started_at == end


@pytest.mark.parametrize("ticks", [2, 3])
def test_clock_reversed(tmp_path, ticks):
    from causeway.errors import LimitReached

    end = NOW + timedelta(minutes=2)
    times = iter([end] * ticks)
    with SqliteStore(tmp_path / "db") as store, pytest.raises(LimitReached):
        last_place(store, lambda: next(times, end - timedelta(milliseconds=1)))


def test_reversed_inside_read(tmp_path):
    from causeway.errors import StoreUnavailable

    end = NOW + timedelta(minutes=2)
    times = iter([end])
    with SqliteStore(tmp_path / "db") as store, pytest.raises(StoreUnavailable, match="clock"):
        last_place(store, lambda: next(times, end - timedelta(milliseconds=1)))


def test_reversed_inside_write():
    from causeway.errors import StoreUnavailable
    from causeway.stores import MemoryStore

    end = NOW + timedelta(minutes=2)
    times = iter([end, end - timedelta(milliseconds=1)])
    with MemoryStore() as store, pytest.raises(StoreUnavailable, match="clock"):
        last_place(store, lambda: next(times))


def test_last_place(tmp_path):
    from causeway.errors import LimitReached

    path = tmp_path / "store"
    with SqliteStore(path) as store, SqliteStore(path) as peer:
        a, b = record(resource="a"), record(resource="b")
        for item in (a, b):
            store.create_action(item, proposed(item))
        scan = store._spent

        def compete(*args):
            store._spent = scan
            begin(peer, a, limits=[check(a, max_amount=Decimal(60))])
            return scan(*args)

        store._spent = compete
        with pytest.raises(LimitReached):
            begin(store, b, limits=[check(b, max_amount=Decimal(60))])
        assert store.action(b.intent.action_id).start_sequence == 0

"""A switch and a loan share one decision, including after a crash."""

import json
import os
import signal
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest

from causeway.contracts.store import ActionStatus
from causeway.errors import ConfigurationError, PolicyDenied
from causeway.evidence import events
from causeway.stores import SqliteStore
from guard_kit import LEAD, LEND, NOW, READ, REFUND
from test_core_start import ask
from test_old_and_new_release import lend
from test_old_and_new_release import release as release
from test_retrieval_gateway import chunk


def test_wiring():
    from test_conformance_suite import _built, _wiring

    with _built() as platform:
        status, detail = _wiring(platform)
        assert status == "pass", detail


def through_middle(store, build):
    # Only the middle name has a loan.
    build(store, app="1", most=1)
    middle = build(store, ("lend_tool",), app="2", most=1, lend_tool="lend.out")
    lend(middle, "lend.out", "41")
    return build(store, ("lend_tool", "lend.out"), app="3", most=1,
                 lend_tool="lend.next", sell_tool="sell_tool")


def test_middle(store, release):
    current = through_middle(store, release)
    head = store.head()
    with pytest.raises(ConfigurationError, match=r"missing capabilities .*lend.out.*formerly="):
        release(store, app="4", most=1)
    assert store.head() == head
    assert current.refused(lambda: lend(current, "lend.next", "42")) == "limit_reached"


def test_retired_middle(store, release):
    through_middle(store, release)
    with pytest.raises(ConfigurationError, match=r"lend.out.*keep formerly="):
        release(store, app="4", most=1, retired=("lend.next", "lend.out"))


def test_full_history(store, release):
    through_middle(store, release)
    back = release(store, ("lend.out", "lend.next"), app="4", most=1)
    assert back.refused(lambda: lend(back, "lend_tool", "42")) == "limit_reached"
    again = release(store, ("lend_tool", "lend.next"), app="5", most=1, lend_tool="lend.out")
    assert again.refused(lambda: lend(again, "lend.out", "43")) == "limit_reached"
    assert [a.intent.capability for a in store.actions() if a.start_sequence] == ["lend.out"]
    again.wait(days=2)
    lend(again, "lend.out", "44")


@pytest.mark.parametrize("route", ["begin", "rejoin", "read", "retrieve", "model", "loan"])
def test_same_rules(store, release, route):
    old = release(store, app="1")
    run = old.run()
    old.platform.retrieval.ingest(chunk(tenant=run.tenant))
    current = release(store, app="2")
    attempt = {
        "begin": old.run,
        "rejoin": lambda: old.run(run_id=run.run_id),
        "read": lambda: run.act("read_member", READ),
        "retrieve": lambda: run.retrieve("asthma"),
        "model": lambda: ask(run),
        "loan": lambda: run.act("lend_tool", LEND, key="first"),
    }
    with pytest.raises(PolicyDenied) as stopped:
        attempt[route]()
    error = stopped.value
    assert (old.why(error.action_id) if error.action_id else error.reason_code) == "stale_code"
    assert not old.library.landed and not run.model_use.calls
    assert not old.events("tool.action_started")
    current.run().act("read_member", READ)


def test_proposal(store, release, monkeypatch):
    old = release(store, app="1")
    run = old.run()
    create = store.create_action

    def switch(*args, **kwargs):
        release(store, app="2", most=2)
        return create(*args, **kwargs)

    monkeypatch.setattr(store, "create_action", switch)
    with pytest.raises(PolicyDenied) as refused:
        run.act("refund_deposit", REFUND, key="first")
    assert refused.value.reason_code == "stale_code"
    assert not store.actions()


def test_late_wait(store, release, monkeypatch):
    old = release(store, app="1")
    move = store.move_action

    def switch(*args, **kwargs):
        if kwargs["events"][0].event_type == events.APPROVAL_REQUESTED:
            release(store, app="2", most=2)
        return move(*args, **kwargs)

    monkeypatch.setattr(store, "move_action", switch)
    with pytest.raises(PolicyDenied) as refused:
        old.run().act("refund_deposit", REFUND, key="late")
    assert old.why(refused.value.action_id) == "stale_code"
    assert not store.actions(status=ActionStatus.WAITING)


def test_waits(store, release, caplog):
    old = release(store, app="1")
    waits = [old.waiting(key=str(i))[1] for i in range(6)]
    other = release(store, app="2")
    waits.append(other.waiting(key="next")[1])
    caplog.clear()
    release(store, app="3")
    for index, wait in enumerate(waits):
        messages = [m for m in caplog.messages if wait.action_id in m]
        assert len(messages) == 1
        line = messages[0]
        assert f"version {1 if index < 6 else 2}" in line
        assert "refund_deposit" in line and "fresh approval" in line
        assert "requester should use the current form" in line
        assert REFUND["member_id"] not in line
    assert len(store.actions(status=ActionStatus.WAITING)) == len(waits)


def test_new_approval(store, release):
    old = release(store, app="1")
    run, wait = old.approved()
    new = release(store, app="2")
    new.platform.end_run(run.run_id, person=LEAD, reason="Ask again after the switch")
    assert old.status(wait.action_id) is ActionStatus.STALE
    _, fresh = new.approved()
    assert fresh.action_id != wait.action_id
    assert new.resume(fresh).verified
    assert new.library.did("refund_deposit") == 1 and not old.library.landed


def test_displaced_version(store, release):
    release(store, app="1", most=3)
    current = release(store, app="2", most=1)
    lend(current, "lend_tool", "41")
    with pytest.warns(RuntimeWarning, match="new AppSpec.version"):
        back = release(store, app="1", most=2)
    assert back.refused(lambda: lend(back, "lend_tool", "42")) == "stale_code"
    assert current.refused(lambda: lend(current, "lend_tool", "42")) == "limit_reached"
    lend(release(store, app="3", most=2), "lend_tool", "42")


def test_prior_read(store, release):
    old = release(store, app="1")
    run = old.run()
    new = release(store, app="2")
    current = new.run(run_id=run.run_id)
    read = current.act("read_member", READ)
    assert new.guard.resume(read.action_id, run_id=run.run_id, caller=current.delegation).output
    with pytest.raises(PolicyDenied, match="denied"):
        old.guard.resume(read.action_id, run_id=run.run_id, caller=run.delegation)
    current.act("lend_tool", LEND, key="new")
    assert old.refused(lambda: run.act("lend_tool", LEND, key="new")) == "stale_code"


def test_read_race(store, release, monkeypatch):
    # release/review/race.py. The switch lands after the old worker was let in.
    old = release(store, app="1")
    run = old.run()
    find = store.action_by_key

    def switch(**wanted):
        monkeypatch.setattr(store, "action_by_key", find)
        new = release(store, app="2")
        assert new.run(run_id=run.run_id).act("lend_tool", LEND, key="new").verified
        return find(**wanted)

    monkeypatch.setattr(store, "action_by_key", switch)
    with pytest.raises(PolicyDenied) as refused:
        run.act("lend_tool", LEND, key="new")
    assert refused.value.reason_code == "stale_code" or (
        old.why(refused.value.action_id) == "stale_code")
    assert not old.library.landed


def test_trial_is_quiet(caplog):
    from causeway.conformance import run_conformance
    from causeway.templates.general.app import build

    run_conformance(build())
    assert not [m for m in caplog.messages if "waits under" in m]


def test_withdrawn_wait(store, release, caplog):
    _, wait = release(store, app="1").waiting()
    release(store, app="2", retired=("refund_deposit",), refund_deposit="newrefund")
    line, = (m for m in caplog.messages if wait.action_id in m)
    assert "End the old run" in line and "no longer offers it" in line
    assert "fresh approval" not in line


def test_old_log(tmp_path, release):
    # A start written before this change may still promise time to an older release.
    path = tmp_path / "old"
    with SqliteStore(path, clock=lambda: NOW) as store, pytest.MonkeyPatch.context() as before:
        fields = {**events.OPEN_FIELDS}
        fields[events.PLATFORM_STARTED] |= {"old_workers_until"}
        before.setattr(events, "OPEN_FIELDS", fields)
        write = store._append

        def append(db, draft, **kwargs):
            if draft.event_type == events.PLATFORM_STARTED:
                draft = replace(draft, payload={
                    **draft.payload, "old_workers_until": "2030-01-01T00:00:00.000000Z"})
            return write(db, draft, **kwargs)

        before.setattr(store, "_append", append)
        old = release(store, app="1")
        release(store, app="2")
    with SqliteStore(path, clock=lambda: NOW) as store:
        store.verify()
        starts = [e for e in store.events() if e.event_type == events.PLATFORM_STARTED]
        assert all(e.payload["old_workers_until"] for e in starts) and len(starts) == 2
        with pytest.warns(RuntimeWarning, match="newer release"):
            old = release(store, app="1")
        assert old.refused(old.run) == "stale_code"
        release(store, app="2").run().act("read_member", READ)
        release(store, app="3")
        last = [e for e in store.events() if e.event_type == events.PLATFORM_STARTED][-1]
        assert "old_workers_until" not in json.dumps(dict(last.payload))


def test_note(store, release):
    run = release(store, app="1").run()
    run.remember("tone", "short")
    release(store, app="2")
    with pytest.raises(PolicyDenied):
        run.remember("tone", "different")


def test_helper(store, release):
    run = release(store, app="1").run()
    names = frozenset({"read_member"})
    helper = run.spawn(capabilities=names)
    release(store, app="2")
    with pytest.raises(PolicyDenied):
        run.spawn(capabilities=names)
    with pytest.raises(PolicyDenied):
        helper.act("read_member", READ)


def test_vote(store, release):
    old = release(store, app="1")
    _, pause = old.waiting()
    release(store, app="2")
    with pytest.raises(PolicyDenied):
        old.vote(pause.approval_id)
    assert not store.approval(pause.approval_id)[1]


def switch(store, build, cut):
    # Map the real activation transaction on a pilot before choosing any kill.
    points = []

    def stop(point):
        points.append(point)
        if len(points) == cut:
            os.kill(os.getpid(), signal.SIGKILL)

    def trace(sql):
        verb = sql.split()[0]
        if verb in {"INSERT", "UPDATE", "DELETE", "REPLACE", "COMMIT"}:
            stop(verb)

    transaction = store._transaction

    @contextmanager
    def watch(mode="IMMEDIATE"):
        with transaction(mode) as db:
            if mode == "IMMEDIATE":
                db.set_trace_callback(trace)
            yield db
        if mode == "IMMEDIATE":
            db.set_trace_callback(None)
            stop("committed")

    store._transaction = watch
    build(store, app="2", most=1, days=30, lend_tool="lend.out", lent=("lend_tool",))
    store._transaction = transaction
    stop("returned")
    print(" ".join(points), flush=True)


def child(path, command):
    with SqliteStore(path, clock=lambda: NOW) as store, pytest.MonkeyPatch.context() as patch:
        build = release.__wrapped__(patch)
        if command.isdigit():
            switch(store, build, int(command))
            return
        if command == "back":
            desk = build(store, ("lend.out",), app="3", most=2)
            lend(desk, "lend_tool", "43")
            return
        desk = build(store, app="1", most=2)
        desk.library.path = path.with_suffix(".effects")
        run = desk.run()
        print("ready", flush=True)
        if command == "first":
            def pause():
                print("landed", flush=True)
                input()

            desk.library.after = pause
        else:
            input()
        if command == "second":
            assert desk.refused(lambda: run.act("lend_tool", LEND, key="41")) == "stale_code"
        else:
            assert run.act("lend_tool", LEND, key="41").verified


HERE = Path(__file__).parent
PLACES = (HERE.parent / "src", HERE, HERE.parent)
ENV = {**os.environ, "PYTHONPATH": os.pathsep.join(
    [*filter(None, [os.environ.get("PYTHONPATH")]), *map(str, PLACES)])}


def worker(path, command):
    return [sys.executable, __file__, str(path), str(command)]


def run_worker(path, command):
    return subprocess.run(worker(path, command), capture_output=True, text=True, timeout=30,
                          env=ENV)


@pytest.mark.parametrize("order", ["first", "second"])
def test_workers(tmp_path, release, order):
    path = tmp_path / "live"
    with SqliteStore(path, clock=lambda: NOW) as store, subprocess.Popen(
        worker(path, order), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=ENV
    ) as peer:
        old = release(store, app="1", most=2)
        assert peer.stdout.readline().strip() == "ready"
        if order == "first":
            assert peer.stdout.readline().strip() == "landed"
        old.run().act("read_member", READ)
        new = release(store, ("lend_tool",), app="2", most=1, lend_tool="lend.out")
        peer.communicate("continue\n", timeout=30)
        assert peer.returncode == 0
        effects = path.with_suffix(".effects")
        if order == "first":
            assert len(effects.read_text().splitlines()) == 1
            assert new.refused(lambda: lend(new, "lend.out", "42")) == "limit_reached"
        else:
            assert not effects.exists()
            lend(new, "lend.out", "42")
        assert old.refused(old.run) == "stale_code"
        result = run_worker(path, "back")
        assert result.returncode == 0, result.stderr
        assert new.refused(lambda: new.run(capabilities=frozenset({"lend.out"}))) == "stale_code"
        with pytest.warns(RuntimeWarning, match="newer release"):
            restarted = release(store, app="1", most=2)
        assert restarted.refused(restarted.run) == "stale_code"
        assert sum(bool(a.start_sequence) and a.intent.capability != "read_member"
                   for a in store.actions()) == 2
        store.verify()


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs process kill")
def test_killed_switch(tmp_path, release):
    for cut in range(100):
        path = tmp_path / str(cut)
        with SqliteStore(path, clock=lambda: NOW) as store:
            old = release(store, app="1", most=2)
            lend(old, "lend_tool", "41")
            head = store.head()
            settings = store._db.execute("SELECT * FROM settings ORDER BY name").fetchall()
            result = run_worker(path, cut)
            if not cut:
                assert result.returncode == 0, result.stderr
                points = result.stdout.split()
                assert points[-3:] == ["COMMIT", "committed", "returned"]
                assert points.count("COMMIT") == 1 and len(points) > 4
            else:
                assert result.returncode == -signal.SIGKILL, result.stderr
            committed = not cut or cut > points.index("COMMIT") + 1
            assert (store.head() != head) == committed
            after = store._db.execute("SELECT * FROM settings ORDER BY name").fetchall()
            assert (settings != after) == committed
            if committed:
                assert old.refused(old.run) == "stale_code"
            else:
                old.run().act("read_member", READ)
        with SqliteStore(path, clock=lambda: NOW) as opened:
            opened.verify()
            new = release(opened, ("lend_tool",), app="2", most=1, days=30, lend_tool="lend.out")
            assert new.refused(lambda desk=new: lend(desk, "lend.out", "42")) == (
                "limit_reached"
            )
            assert len([a for a in opened.actions() if a.intent.capability == "lend_tool"]) == 1
        if cut == len(points):
            return
    pytest.fail("did not reach the last switch write")


if __name__ == "__main__":
    child(Path(sys.argv[1]), sys.argv[2])

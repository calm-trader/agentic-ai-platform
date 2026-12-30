"""A slow or killed worker in a process of its own, beside the operator's worker."""

import os
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from causeway.contracts.store import ActionStatus as S
from causeway.errors import CausewayError, ContractViolation, OutcomeUnknown, PolicyDenied
from causeway.evidence import reconstruct
from causeway.registry import CapabilityResult
from causeway.stores import SqliteStore
from guard_kit import LEAD, LEND, NOW, Desk
from test_guard_stuck import in_doubt
from test_outcome import evidence

DETAIL = CapabilityResult({"reference": "REF-1"}, external_ref="REF-1", disclosed=("loan",))


def wait():
    print("waiting", flush=True)
    sys.stdin.readline()


def app(store):
    return Desk(store)


def slow(path, job, action):
    """What the other worker does: one lookup or one loan."""
    with SqliteStore(path, clock=lambda: NOW) as store:
        desk = app(store)
        loans = desk.library
        loans.remembers = lambda there: wait() or {"yes": True, "no": False, "detail": DETAIL}[job]
        loans.after = lambda: wait() if job == "loan" else None
        try:
            if action:
                desk.guard.reconcile(action)
            else:
                desk.run().act("lend_tool", LEND, key="k")
            print("done", flush=True)
        except CausewayError as exc:
            print(type(exc).__name__, str(exc), flush=True)


HERE = Path(__file__).parent
PLACES = (HERE.parent / "src", HERE, HERE.parent)
ENV = {**os.environ, "PYTHONPATH": os.pathsep.join(
    [*filter(None, [os.environ.get("PYTHONPATH")]), *map(str, PLACES)])}


@contextmanager
def worker(path, job, action=""):
    with subprocess.Popen(
        [sys.executable, __file__, str(path), job, action],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=ENV,
    ) as child:
        try:
            assert child.stdout.readline().strip() == "waiting"
            yield child
        finally:
            child.kill()


def finish(child):
    return child.communicate("go on\n", timeout=30)[0]


def last(desk):
    """The newest reply on file, or nothing."""
    return (evidence(desk) or [{}])[-1]


def gone(desk, action):
    return desk.guard.mark_unknown(action, by="ops-1", reason="server 2 does not answer")


@contextmanager
def opened(path, job=""):
    """The operator's worker. Its store and its app read the same clock."""
    desks = []
    with SqliteStore(path, clock=lambda: desks[0].now if desks else NOW) as store:
        desks.append(app(store))
        yield store, desks[0]


def settle(desk, action, happened, reviewer=LEAD):
    desk.platform.approvals.settle(action_id=action, person=reviewer, happened=happened,
                                   reason="Looked in the shelf list", now=desk.now)


def test_killed_lookup(tmp_path):
    path = tmp_path / "s.db"
    with opened(path) as (store, desk), opened(path) as (_, other):
        action = in_doubt(desk)
        with worker(path, "yes", action) as child:
            child.kill()
            child.wait()
        other.library.landed = desk.library.landed
        with pytest.raises(OutcomeUnknown, match="lookup in progress"):
            other.guard.reconcile(action)
        with pytest.raises(ContractViolation, match="may still be running"):
            gone(other, action)
        other.wait(minutes=15, seconds=1)
        # After the interval the store can replace the lost claim directly.
        assert other.guard.reconcile(action).verified
        assert desk.library.did("lend_tool") == 1
        store.verify()


def test_fresh_claim(tmp_path):
    # The payment is old, the lookup is not.
    path = tmp_path / "s.db"
    with SqliteStore(path, clock=lambda: NOW - timedelta(hours=1)) as store:
        early = app(store)
        early.now = NOW - timedelta(hours=1)
        action = in_doubt(early)
    with opened(path) as (store, desk):
        with worker(path, "no", action) as child:
            with pytest.raises(ContractViolation, match="may still be running"):
                gone(desk, action)
            finish(child)
        assert store.action(action).status is S.NOT_EXECUTED
        store.verify()


@pytest.mark.parametrize("by_person", [False, True])
@pytest.mark.parametrize("job", ["yes", "detail"])
def test_late_lookup(tmp_path, job, by_person):
    path = tmp_path / "s.db"
    with opened(path) as (store, desk):
        action = in_doubt(desk)
        with worker(path, job, action) as child:
            desk.wait(minutes=16)
            gone(desk, action)
            if by_person:
                with pytest.warns(UserWarning, match="lookup never answered"):
                    settle(desk, action, False, replace(LEAD, authenticated_at=desk.now))
            else:
                desk.library.remembers = lambda there: False
                with pytest.raises(CausewayError):
                    desk.guard.reconcile(action)
            assert store.action(action).status is S.NOT_EXECUTED
            assert "check changed" in finish(child)
        row = store.action(action)
        assert (row.status, row.reason_code) == (S.UNVERIFIED, "conflicting_reply")
        late = last(desk)
        assert late.get("landed") is True or late.get("reference") == "REF-1"
        with pytest.raises(OutcomeUnknown):
            desk.run().act("lend_tool", LEND, key="k")
        assert action in reconstruct(store, row.intent.run_id).to_reconcile
        with pytest.warns(UserWarning, match="lookup never answered"):
            settle(desk, action, False, replace(LEAD, authenticated_at=desk.now))
        assert store.action(action).status is S.NOT_EXECUTED
        assert desk.run().act("lend_tool", LEND, key="k").verified
        store.verify()


def test_late_after_retry(tmp_path):
    path = tmp_path / "s.db"
    with opened(path) as (store, desk):
        action = in_doubt(desk)
        with worker(path, "yes", action) as child:
            desk.wait(minutes=16)
            gone(desk, action)
            with pytest.warns(UserWarning, match="lookup never answered"):
                settle(desk, action, False, replace(LEAD, authenticated_at=desk.now))
            again = desk.run().act("lend_tool", LEND, key="k")
            finish(child)
        # The old yes is disputed even after retry. The retry keeps its key.
        old = store.action(action)
        assert old.status is S.UNVERIFIED and old.reason_code == "conflicting_reply"
        assert action in reconstruct(store, old.intent.run_id).to_reconcile
        assert store.action(again.action_id).status is S.SUCCEEDED
        assert desk.run().act("lend_tool", LEND, key="k").action_id == again.action_id
        assert last(desk).get("landed") is True
        store.verify()


def test_late_no(tmp_path):
    path = tmp_path / "s.db"
    with opened(path) as (store, desk):
        action = in_doubt(desk)
        with worker(path, "no", action) as child:
            desk.wait(minutes=16)
            gone(desk, action)
            assert desk.guard.reconcile(action).verified
            finish(child)
        assert store.action(action).status is S.UNVERIFIED
        assert store.action(action).reason_code == "conflicting_reply"
        assert last(desk).get("landed") is False
        store.verify()


def test_late_reply(tmp_path):
    job = "loan"
    path = tmp_path / "s.db"
    with opened(path, job) as (store, desk):
        desk.library.remembers = lambda there: False
        with worker(path, job) as child:
            (row,) = store.actions(status=S.STARTED)
            action = row.intent.action_id
            desk.wait(minutes=16)
            gone(desk, action)
            with pytest.raises(CausewayError):
                desk.guard.reconcile(action)
            assert "OutcomeUnknown" in finish(child)
        assert store.action(action).reason_code == "conflicting_reply"
        assert "index" not in last(desk)
        with pytest.raises((OutcomeUnknown, PolicyDenied)):
            desk.run().act("lend_tool", LEND, key="k")
        settle(desk, action, True, replace(LEAD, authenticated_at=desk.now))
        assert not desk.library.landed
        store.verify()


def test_reply_after_yes(tmp_path):
    path = tmp_path / "s.db"
    with opened(path) as (store, desk):
        desk.library.remembers = lambda there: True
        with worker(path, "loan") as child:
            (row,) = store.actions(status=S.STARTED)
            action = row.intent.action_id
            desk.wait(minutes=16)
            gone(desk, action)
            assert desk.guard.reconcile(action).verified
            finish(child)
        assert store.action(action).status is S.SUCCEEDED
        assert last(desk).get("reference") == "REF-1"
        store.verify()


if __name__ == "__main__":
    slow(Path(sys.argv[1]), sys.argv[2], sys.argv[3])

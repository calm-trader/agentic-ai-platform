"""Claims about the SQLite file that need real processes to prove."""

from __future__ import annotations

import os
import signal
import sqlite3
import stat
import subprocess
import sys
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from causeway.contracts.store import ActionStatus
from causeway.errors import ConfigurationError, StoreUnavailable
from causeway.evidence import events
from causeway.stores import MemoryStore, SqliteStore
from store_helpers import (
    NOW,
    approval_for,
    begin,
    check,
    draft,
    proposed,
    record,
    vote_event,
    vote_on,
)

HERE = Path(__file__).resolve().parent
SETUP = """
import os, sys, time
from decimal import Decimal
from store_helpers import *
from causeway.stores import SqliteStore
from causeway.errors import CausewayError
store = SqliteStore(sys.argv[1])
"""


def spawn(code: str, *arguments: object) -> subprocess.Popen[str]:
    """Run ``code`` in a separate interpreter with the test helpers available."""
    path = os.pathsep.join([str(HERE), str(HERE.parent / "src")])
    return subprocess.Popen(
        [sys.executable, "-c", SETUP + code, *map(str, arguments)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": path},
    )


def race(code: str, arguments: list[tuple[object, ...]]) -> list[str]:
    """Start processes, let them go together, and return what each one printed."""
    processes = [
        spawn("print('ready', flush=True); sys.stdin.readline()\n" + code, *a) for a in arguments
    ]
    for process in processes:
        assert process.stdout is not None
        assert process.stdout.readline() == "ready\n"
    for process in processes:
        assert process.stdin is not None
        process.stdin.write("go\n")
        process.stdin.flush()
    results = [process.communicate(timeout=60)[0].strip() for process in processes]
    assert all(process.returncode == 0 for process in processes)
    return sorted(results)


BEGIN = """
item = store.action(sys.argv[2])
approval = sys.argv[3] or None
try:
    begin(store, item, expected=item.status, approval_id=approval,
          limits=[check(item, max_amount=Decimal(100))])
    print("won")
except CausewayError as exc:
    print(type(exc).__name__)
"""


@pytest.mark.parametrize("attempt", range(5))
def test_two_processes_race_for_the_last_of_a_limit(tmp_path: Path, attempt: int) -> None:
    path = tmp_path / "s.db"
    with SqliteStore(path) as store:
        items = [record(amount=Decimal(60)) for _ in range(2)]
        for item in items:
            store.create_action(item, proposed(item))
        result = race(BEGIN, [(path, item.intent.action_id, "") for item in items])
        assert result == ["LimitReached", "won"]
        assert len(store.actions(status=ActionStatus.STARTED)) == 1
        assert [e.event_type for e in store.events()].count(events.ACTION_STARTED) == 1
        store.verify()


@pytest.mark.parametrize("attempt", range(5))
def test_two_processes_race_for_one_approval(tmp_path: Path, attempt: int) -> None:
    path = tmp_path / "s.db"
    with SqliteStore(path) as store:
        item = record()
        store.create_action(item, proposed(item))
        approval = approval_for(item)
        store.save_approval(approval)
        store.move_action(
            item.intent.action_id,
            expected=ActionStatus.PROPOSED,
            to=ActionStatus.WAITING,
            approval_id=approval.approval_id,
        )
        store.add_vote(vote_on(approval), vote_event(approval))
        arguments = (path, item.intent.action_id, approval.approval_id)
        assert race(BEGIN, [arguments, arguments]) == ["ReplayDetected", "won"]
        assert [e.event_type for e in store.events()].count(events.ACTION_STARTED) == 1
        store.verify()


@pytest.mark.parametrize("attempt", range(5))
def test_two_processes_race_for_one_idempotency_key(tmp_path: Path, attempt: int) -> None:
    path = tmp_path / "s.db"
    code = """
item = record(idempotency_key="k")
try:
    store.create_action(item, proposed(item))
    print("won")
except CausewayError as exc:
    print(type(exc).__name__)
"""
    assert race(code, [(path,), (path,)]) == ["KeyConflict", "won"]
    with SqliteStore(path) as store:
        assert len(store.actions()) == 1
        assert len(store.events()) == 1


def test_many_processes_write_one_chain(tmp_path: Path) -> None:
    """Also covers several processes creating the same new file at once."""
    path = tmp_path / "s.db"
    code = "for _ in range(25): store.append(draft('run.started'))\nprint('ok')"
    # The children open the file before they are told to go, so this races creation too.
    assert race(code, [(path,)] * 6) == ["ok"] * 6
    with SqliteStore(path) as store:
        assert store.head().sequence == 150
        store.verify()


def test_a_process_killed_during_the_effect_leaves_the_truth(tmp_path: Path) -> None:
    """SIGKILL runs no cleanup. What is on disk is what the commit put there."""
    path = tmp_path / "s.db"
    effect = tmp_path / "effect"
    child = spawn(
        """
item = record(idempotency_key="k")
store.create_action(item, proposed(item))
begin(store, item)
open(sys.argv[2], "w").write("money moved")      # the handler's effect
print(item.intent.action_id, flush=True)
time.sleep(60)                                    # never gets to record the outcome
store.move_action(item.intent.action_id, expected=ActionStatus.STARTED, to=ActionStatus.SUCCEEDED)
""",
        path,
        effect,
    )
    assert child.stdout is not None
    action_id = child.stdout.readline().strip()
    child.send_signal(signal.SIGKILL)
    child.communicate(timeout=30)
    assert child.returncode == -signal.SIGKILL
    assert effect.read_text() == "money moved"

    with SqliteStore(path) as store:
        assert store.action(action_id).status is ActionStatus.STARTED
        last = store.events()[-1]
        assert (last.event_type, last.action_id) == (events.ACTION_STARTED, action_id)
        store.verify()
        # The key is still held, so a retry cannot repeat the effect.
        held = store.action_by_key(
            tenant="northwind", capability="pay", principal_id="p.moreau", key="k"
        )
        assert held is not None and held.intent.action_id == action_id
        store.move_action(action_id, expected=ActionStatus.STARTED, to=ActionStatus.UNKNOWN)


def test_a_process_killed_inside_the_transaction_leaves_nothing(tmp_path: Path) -> None:
    path = tmp_path / "s.db"
    child = spawn(
        """
item = record()
store.create_action(item, proposed(item))
real = store._append
def stop(*a, **k):
    real(*a, **k)
    print(item.intent.action_id, flush=True)
    time.sleep(60)
store._append = stop
begin(store, item)
""",
        path,
    )
    assert child.stdout is not None
    action_id = child.stdout.readline().strip()
    child.kill()
    child.communicate(timeout=30)
    with SqliteStore(path) as store:
        assert store.action(action_id).status is ActionStatus.PROPOSED
        assert [e.event_type for e in store.events()] == [events.ACTION_PROPOSED]
        begin(store, store.action(action_id))


def test_state_survives_reopening_and_the_chain_goes_on(tmp_path: Path) -> None:
    path = tmp_path / "s.db"
    item = record()
    with SqliteStore(path) as store:
        store.create_action(item, proposed(item))
    with SqliteStore(path) as store:
        assert store.action(item.intent.action_id) == item
        begin(store, item, limits=[check(item, max_count=1)])
        store.verify()
        assert store.head().sequence == 2


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_a_forked_child_gets_its_own_connection(tmp_path: Path) -> None:
    memory = MemoryStore()
    with SqliteStore(tmp_path / "s.db") as store:
        store.append(draft(events.RUN_STARTED))
        child = os.fork()
        if child == 0:
            code = 1
            try:
                store.append(draft(events.RUN_FINISHED))
                try:
                    memory.head()
                except StoreUnavailable:
                    code = 0
            finally:
                os._exit(code)
        assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 0
        store.append(draft(events.RUN_FINISHED))
        assert store.head().sequence == 3
        store.verify()
    memory.close()


def test_only_the_owner_can_read_the_files(tmp_path: Path) -> None:
    path = tmp_path / "s.db"
    previous = os.umask(0)
    try:
        with SqliteStore(path) as store:
            store.append(draft(events.RUN_STARTED))
            files = list(tmp_path.iterdir())
            assert len(files) == 3  # the file, its log and its index
            assert {stat.S_IMODE(f.stat().st_mode) for f in files} == {0o600}
        path.chmod(0o644)
        with SqliteStore(path):
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
    finally:
        os.umask(previous)


def test_disposed_text_is_gone_from_the_disk(tmp_path: Path) -> None:
    path = tmp_path / "s.db"
    secret = "canary-7391-canary"
    with SqliteStore(path) as store:
        store.append(
            draft(events.MODEL_CALLED, protected={"note": secret * 400}, retention_class="1y")
        )
        assert any(secret.encode() in f.read_bytes() for f in tmp_path.iterdir())
        later = NOW + timedelta(days=36500)
        assert store.dispose(before=later, retention_class="1y", authority="s") == 1
        assert not any(secret.encode() in f.read_bytes() for f in tmp_path.iterdir())
        store.verify()


def test_files_that_are_not_ours_are_refused(tmp_path: Path) -> None:
    newer, foreign, garbage = (tmp_path / n for n in ("newer", "foreign", "garbage"))
    SqliteStore(newer).close()
    for path, statement in ((newer, "PRAGMA user_version = 99"), (foreign, "CREATE TABLE t (x)")):
        db = sqlite3.connect(path)
        db.execute(statement)
        db.commit()
        db.close()
        with pytest.raises(ConfigurationError):
            SqliteStore(path)
    garbage.write_bytes(b"not a database at all" * 100)
    before = garbage.read_bytes()
    with pytest.raises(StoreUnavailable):
        SqliteStore(garbage)
    assert garbage.read_bytes() == before
    with pytest.raises(StoreUnavailable):
        SqliteStore(tmp_path / "missing" / "s.db")
    with pytest.raises(ConfigurationError):
        SqliteStore(":memory:")

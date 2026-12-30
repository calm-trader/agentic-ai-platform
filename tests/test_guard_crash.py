"""The process is killed with SIGKILL, and another one picks up what it left."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from causeway.contracts.action import ResultClass
from causeway.contracts.store import ActionStatus
from causeway.errors import ApprovalRequired, NotExecuted, OutcomeUnknown, PolicyDenied
from causeway.runtime.workflow import RunStatus, WorkflowRunner
from causeway.stores import SqliteStore
from guard_kit import CLERK, CRASHED, LEND, OPERATOR, REFUND, WORKLOAD, Desk, ToolLibrary
from test_workflow_place import CASE, JOURNEY

HERE = Path(__file__).parent
S = ActionStatus


def crash(
    folder: Path, moment: str, journey: str, open_store: Callable[[Path], SqliteStore]
) -> Desk:
    """Let a child die at ``moment``, then open what it left in this process."""
    # The digest follows imports. Give the child the same source roots as pytest.
    path = os.pathsep.join([str(HERE), str(HERE.parent / "src"), str(HERE.parent)])
    done = subprocess.run(
        [sys.executable, str(HERE / "guard_crash_child.py"), str(folder), moment, journey],
        env={**os.environ, "PYTHONPATH": path},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == -signal.SIGKILL, done.stderr
    return Desk(open_store(folder / "store.db"), ToolLibrary(folder / "landed.jsonl"))


@pytest.mark.parametrize(
    ("moment", "left", "landed"),
    [
        ("judging", S.PROPOSED, 0),
        ("before the effect", S.STARTED, 0),
        ("after the effect", S.STARTED, 1),
    ],
)
def test_killed_while_lending(
    tmp_path: Path, moment: str, left: S, landed: int, open_store: Callable[[Path], SqliteStore]
) -> None:
    desk = crash(tmp_path, moment, "lend", open_store)
    (record,) = desk.store.actions()
    action_id = record.intent.action_id
    assert (record.status, desk.library.did("lend_tool")) == (left, landed)
    desk.store.verify()

    unknown = desk.guard.recover()
    run = desk.run()
    if left is S.PROPOSED:
        # It never started, so nothing is in doubt and the key is free again.
        assert unknown == () and desk.status(action_id) is S.DENIED
        assert desk.why(action_id) == "process_stopped"
    else:
        assert [r.intent.action_id for r in unknown] == [action_id]
        with pytest.raises(OutcomeUnknown):
            run.act("lend_tool", LEND, key="k-1")
        assert desk.library.did("lend_tool") == landed
        if landed:
            assert desk.guard.reconcile(action_id).verified is True
        else:
            with pytest.raises(NotExecuted):
                desk.guard.reconcile(action_id)
        run.pending = None

    receipt = run.act("lend_tool", LEND, key="k-1")
    assert receipt.result_class is (ResultClass.DUPLICATE if landed else ResultClass.SUCCESS)
    assert desk.library.did("lend_tool") == 1
    desk.store.verify()


def test_killed_with_an_approval_on_file(
    tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    """Nothing was running. The approval is as good in the next process."""
    desk = crash(tmp_path, "waiting", "refund", open_store)
    (record,) = desk.store.actions()
    assert record.status is S.WAITING and desk.guard.recover() == ()
    receipt = desk.guard.resume(record.intent.action_id, run_id=CRASHED, caller=record.delegation)
    assert receipt.verified is True and desk.library.did("refund_deposit") == 1


def test_an_approval_spent_by_a_dead_process_stays_spent(
    tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    desk = crash(tmp_path, "before the effect", "refund", open_store)
    (record,) = desk.guard.recover()
    with pytest.raises(NotExecuted):
        desk.guard.reconcile(record.intent.action_id)
    # Nothing ran, so the refund may be asked for again. People have to say yes again.
    with pytest.raises(ApprovalRequired):
        desk.run().act("refund_deposit", REFUND, key="k-1")
    assert desk.library.did("refund_deposit") == 0


@pytest.mark.parametrize("moment", ["judging", "after the effect", "before save", "after save"])
def test_a_killed_workflow_continues_where_it_was(
    tmp_path: Path, moment: str, open_store: Callable[[Path], SqliteStore]
) -> None:
    desk = crash(tmp_path, moment, "workflow", open_store)
    unknown = desk.guard.recover()
    runner = WorkflowRunner(JOURNEY)
    saved = desk.store.load_run(CRASHED)
    assert saved["current_step"] == ("finish" if moment == "after save" else "send")
    run = desk.platform.rejoin(CRASHED, principal=CLERK, workload=WORKLOAD)
    with pytest.raises(PolicyDenied, match="another worker holds"):
        runner.resume(run)
    desk.platform.end_run(run.run_id, person=OPERATOR, reason="the original process has stopped")
    run = desk.run()
    state = runner.start(run, initial=CASE)
    if moment == "after the effect":
        assert state.status is RunStatus.BLOCKED
        desk.guard.reconcile(unknown[0].intent.action_id)
        state = runner.resume(run)
    assert state.status is RunStatus.COMPLETED
    assert state.history.count("prepare") == 1 and len(desk.events("app.prepared")) == 2
    # An unknown effect blocks once before the lookup lets the same step finish.
    assert state.history.count("send") == (2 if moment == "after the effect" else 1)
    assert state.data["lent"] == desk.library.landed[0]["action"]
    assert len(desk.events("run.finished")) == 1
    assert not desk.store.load_run(CRASHED + "/models")["pending"]
    assert desk.library.did("lend_tool") == 1
    desk.store.verify()

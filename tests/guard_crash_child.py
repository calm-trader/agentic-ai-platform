"""Run by ``test_guard_crash``: work on a real file, then die without warning.

SIGKILL cannot be caught. No ``finally``, no ``atexit`` and no commit happens after it.
"""

from __future__ import annotations

import os
import signal
import sqlite3
import sys
from pathlib import Path

from causeway.runtime.workflow import WorkflowRunner
from causeway.stores import MemoryStore, SqliteStore
from guard_kit import CRASHED, LEND, REFUND, Desk, ToolLibrary


def die() -> None:
    os.kill(os.getpid(), signal.SIGKILL)


def main(folder: str, moment: str, journey: str) -> None:
    root = Path(folder)
    store = MemoryStore() if journey == "memory" else SqliteStore(root / "store.db")
    desk = Desk(store, ToolLibrary(root / "landed.jsonl"))
    if journey in ("memory", "sqlite"):
        from test_workflow_place import CASE, PAYMENT

        def kill():
            if not store.durable:
                # Test fixture only. Keep the last committed image outside the dying process.
                with sqlite3.connect(root / "store.db") as target:
                    store._db.backup(target)
            die()

        runner = WorkflowRunner(PAYMENT)
        run = desk.run(run_id=CRASHED)
        waiting = runner.start(run, initial=CASE)
        desk.vote(waiting.pending_approval_id)
        if moment == "before":
            desk.library.before = kill
        elif moment == "during":
            desk.library.after = kill
        else:
            swap = store.swap_run

            def save(key, state, **kwargs):
                if getattr(kwargs.get("event"), "event_type", "") == "run.finished":
                    kill()
                return swap(key, state, **kwargs)

            store.swap_run = save
        runner.resume(run)
        sys.exit("payment was supposed to be interrupted")
    if moment == "judging":
        desk.judge.when_asked = die
    if moment == "before the effect":
        desk.library.before = die
    if moment == "after the effect":
        desk.library.after = die

    if journey == "lend":
        desk.run(run_id=CRASHED).act("lend_tool", LEND, key="k-1")
    elif journey == "refund":
        run, _ = desk.approved(run=desk.run(run_id=CRASHED))
        if moment == "waiting":
            die()
        run.act("refund_deposit", REFUND, key="k-1")
    else:
        from test_workflow_place import CASE, JOURNEY, interrupt_save

        interrupt_save(desk.store, moment, die)
        WorkflowRunner(JOURNEY).start(desk.run(run_id=CRASHED), initial=CASE)
    sys.exit("the process was supposed to die")


if __name__ == "__main__":
    main(*sys.argv[1:])

"""Run by ``test_guard_crash``: work on a real file, then die without warning.

SIGKILL cannot be caught. No ``finally``, no ``atexit`` and no commit happens after it.
"""

from __future__ import annotations

import os
import signal
import sys
from pathlib import Path

from causeway.runtime.workflow import WorkflowRunner
from causeway.stores import SqliteStore
from guard_kit import LEND, REFUND, Desk, ToolLibrary


def die() -> None:
    os.kill(os.getpid(), signal.SIGKILL)


def main(folder: str, moment: str, journey: str) -> None:
    root = Path(folder)
    desk = Desk(SqliteStore(root / "store.db"), ToolLibrary(root / "landed.jsonl"))
    if moment == "judging":
        desk.judge.when_asked = die
    if moment == "before the effect":
        desk.library.before = die
    if moment == "after the effect":
        desk.library.after = die

    if journey == "lend":
        desk.run(run_id="run_crash").act("lend_tool", LEND, key="k-1")
    elif journey == "refund":
        run, _ = desk.approved(run=desk.run(run_id="run_crash"))
        if moment == "waiting":
            die()
        run.act("refund_deposit", REFUND, key="k-1")
    else:
        from test_guard_run import LENDING

        WorkflowRunner(LENDING).start(desk.run(run_id="run_crash"))
    sys.exit("the process was supposed to die")


if __name__ == "__main__":
    main(*sys.argv[1:])

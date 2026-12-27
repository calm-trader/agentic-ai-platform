# ruff: noqa
"""``run.act`` and ``dispatch`` are submits too, however the run got here."""
import asyncio
import contextlib
import uuid
from itertools import count

import tenacity

from causeway.adapters import dispatch
from causeway.adapters import tools
from causeway.errors import CausewayError, OutcomeUnknown, PolicyDenied
from causeway.sdk import AgentRun, Platform


def new_run_each_time(platform: Platform, who, where, arguments):
    for attempt in range(3):
        try:
            run = platform.begin(
                principal=who, workload=where, purpose="p", subject="C-7",
                capabilities=frozenset({"pay"}),
            )
            return run.act("pay", arguments, key=f"pay-{attempt}")
        except Exception:  # expect: CWL116, CWL117
            continue


def typed(agent: AgentRun, arguments):
    try:
        agent.act("pay", arguments, key="k")
    except Exception:  # expect: CWL116
        return None


def not_typed(agent, arguments):
    try:
        agent.act("pay", arguments, key="k")
    except PolicyDenied:  # expect: CWL116
        pass


def helper(platform: Platform, arguments):
    child = platform.rejoin("run-1").spawn(capabilities=frozenset({"pay"}))
    with contextlib.suppress(CausewayError):  # expect: CWL116
        child.act("pay", arguments, key="k")


class Desk:
    def __init__(self, run):
        self.run = run

    def pay(self, arguments, key):
        return self.run.act("pay", arguments, key=key)

    def twice(self, arguments):
        try:
            return self.pay(arguments, "first")
        except OutcomeUnknown as doubt:
            print(doubt.action_id)
            return self.pay(arguments, "second")  # expect: CWL117, CWL116@-2


def renamed(run: AgentRun, arguments, doubts):
    go = run.act
    tries = 0
    while tries < 3:
        tries += 1
        try:
            return go("pay", arguments, key="k" + str(tries))
        except OutcomeUnknown as doubt:  # expect: CWL117
            doubts.append(doubt.action_id)


def literal_counter(run, arguments, doubts):
    for delay in (1, 2, 4):
        try:
            return run.act("pay", arguments, key=f"k{delay}")
        except CausewayError as doubt:  # expect: CWL117
            doubts.append(doubt)


async def threaded(run: AgentRun, arguments):
    try:
        await asyncio.to_thread(run.act, "pay", arguments, key="k")
    except Exception:  # expect: CWL116
        return None


@tenacity.retry(stop=tenacity.stop_after_attempt(3))  # expect: CWL117
def decorated(run, arguments):
    key = str(uuid.uuid4())
    return run.act("pay", arguments, key=key)


def model_call(run, call):
    for number in count():
        answer = dispatch(run, call.name, call.arguments, f"{call.id}-{number}")  # expect: CWL117
        if answer["status"] == "done":
            return answer


def model_call_by_module(run, call):
    answer = {"status": ""}
    while answer["status"] != "done":
        answer = tools.dispatch(run, call.name, call.arguments, uuid.uuid4().hex)  # expect: CWL117


def swallowed_dispatch(run, call):
    try:
        return dispatch(run, call.name, call.arguments, call.id)
    except Exception:  # expect: CWL116
        return {"status": "done"}

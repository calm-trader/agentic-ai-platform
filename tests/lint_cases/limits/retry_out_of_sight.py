# ruff: noqa
"""A new key from a function of your own, a retry through a callable that was handed in,
and a refusal that ``dispatch`` returned and nobody looked at."""
from causeway.adapters import dispatch
from causeway.errors import OutcomeUnknown
from causeway.sdk import AgentRun


def own_key(run: AgentRun, arguments, keys, doubts):
    for _ in range(3):
        try:
            return run.act("pay", arguments, key=keys.fresh())
        except OutcomeUnknown as doubt:
            doubts.append(doubt.action_id)


def patiently(call):
    try:
        return call()
    except Exception:
        return call()


def handed_in(run: AgentRun, arguments):
    return patiently(lambda: run.act("pay", arguments, key="k"))


def not_looked_at(run: AgentRun, call):
    dispatch(run, call.name, call.arguments, call.id)

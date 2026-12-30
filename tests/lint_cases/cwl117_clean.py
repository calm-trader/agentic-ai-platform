# ruff: noqa
from causeway.errors import FactUnavailable, OutcomeUnknown


def once(guard, delegation):
    try:
        return guard.submit(capability_id="x", arguments={}, delegation=delegation)
    except OutcomeUnknown as doubt:
        return guard.reconcile(doubt.action_id)


def loop(guard, delegation):
    for attempt in range(3):
        try:
            return guard.submit(capability_id="x", arguments={}, delegation=delegation)
        except FactUnavailable:
            continue


def queue(guard, delegation, pending, doubts):
    while pending:
        case = pending.pop()
        try:
            guard.submit(capability_id="x", arguments={"case": case}, delegation=delegation)
        except OutcomeUnknown as doubt:
            doubts.append(doubt.action_id)


def same_payment(run, data):
    try:
        return run.act("pay", data, part="refund")
    except FactUnavailable:
        return run.act("pay", data, part="refund")



def model(run, proposal, call_id):
    return run.act("pay", proposal, part="payment")

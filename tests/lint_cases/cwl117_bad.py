# ruff: noqa
from causeway.errors import OutcomeUnknown


def again(guard, delegation, seen):
    try:
        return guard.submit(capability_id="x", arguments={}, delegation=delegation)
    except OutcomeUnknown:
        return guard.submit(capability_id="x", arguments={}, delegation=delegation)  # expect: CWL117, CWL116@-1


def loop(guard, delegation, seen):
    for attempt in range(3):
        try:
            return guard.submit(capability_id="x", arguments={}, delegation=delegation)
        except OutcomeUnknown as doubt:  # expect: CWL117
            seen.append(doubt.action_id)


def repeat_payment(run, data):
    try:
        return run.act("pay", data, part=run.run_id)  # expect: CWL117
    except OutcomeUnknown:
        return run.act("pay", data, part=run.run_id)  # expect: CWL117, CWL116@-1



def model(run, proposal, call_id):
    return run.act("pay", proposal, part=call_id)  # expect: CWL117

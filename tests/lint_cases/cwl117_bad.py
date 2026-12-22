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

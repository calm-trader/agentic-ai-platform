# ruff: noqa
from causeway.errors import ApprovalRequired, PolicyDenied


def act(guard, delegation, log):
    try:
        guard.submit(capability_id="x", arguments={}, delegation=delegation)
    except ApprovalRequired:  # expect: CWL116
        pass
    try:
        guard.submit(capability_id="x", arguments={}, delegation=delegation)
    except PolicyDenied as refusal:  # expect: CWL116
        log.warning("denied: %s", refusal)
    try:
        guard.submit(capability_id="x", arguments={}, delegation=delegation)
    except Exception:  # expect: CWL116
        return "done"

# ruff: noqa
from causeway.errors import ApprovalRequired, OutcomeUnknown, PolicyDenied


def act(guard, delegation, log, cases):
    waiting = []
    for case in cases:
        try:
            guard.submit(capability_id="x", arguments={"case": case}, delegation=delegation)
        except ApprovalRequired as pause:
            waiting.append(pause.action_id)
        except PolicyDenied as refusal:
            return str(refusal)
        except OutcomeUnknown as doubt:
            guard.reconcile(doubt.action_id)
        except Exception:
            log.exception("submit failed")
            raise
    try:
        log.flush()
    except Exception:
        pass
    return waiting

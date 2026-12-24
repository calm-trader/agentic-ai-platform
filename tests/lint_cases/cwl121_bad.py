# ruff: noqa
from causeway.contracts.action import ActionIntent
from causeway.registry.capability import Capability, CapabilityResult

ALWAYS = True


def fine(intent: ActionIntent, result: CapabilityResult) -> bool:  # expect: CWL121
    return ALWAYS


def logged(intent, result):  # expect: CWL121
    print("checked", intent.action_id)
    if intent.amount:
        return True
    return True


def never(intent, key):  # expect: CWL121
    return False


def asks_and_does_not_listen(intent, key):  # expect: CWL121
    BANK.find(key)
    return False


class Landed:
    def __call__(self, intent, key):  # expect: CWL121
        landed = False
        return landed


Capability(id="a", handler=None, verifier=fine, reconciler=never)
Capability(id="b", handler=None, verifier=logged, reconciler=asks_and_does_not_listen)
Capability(id="c", handler=None, verifier=lambda intent, result: True)  # expect: CWL121
Capability(id="d", handler=None, reconciler=lambda intent, key: True)  # expect: CWL121
Capability(id="e", handler=None, reconciler=Landed())
Capability(id="f", handler=None, reconciler=lambda i, k: not True)  # expect: CWL121

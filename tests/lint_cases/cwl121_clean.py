# ruff: noqa
from causeway.registry.capability import Capability


def cannot_tell(intent, key):
    """Honest: this system keeps no keys, so a person has to look."""
    return None


def says_nothing(intent, key):
    print("ask the desk about", intent.action_id)


def found(intent, result):
    for row in BANK.rows():
        if row == result.external_ref:
            return True
    return False


def raises_when_missing(intent, result):
    BANK.get(result.external_ref).raise_for_status()
    return True


def refuses(intent, result):
    if result.external_ref is None:
        raise LookupError
    return True


def is_there(intent, result):
    BANK_ROWS[result.external_ref]
    return True


def only_a_404_is_a_no(intent, key):
    if BANK.get(key).status == 404:
        return False
    return None


def changed_on_the_way(intent, key):
    there = False
    for row in BANK.rows():
        there = there or row == key
    return there


def always(intent, result):  # not a callback of anything
    return True


Capability(id="a", handler=None, verifier=found, reconciler=cannot_tell)
Capability(id="b", handler=None, verifier=raises_when_missing, reconciler=says_nothing)
Capability(id="c", handler=None, verifier=refuses, reconciler=only_a_404_is_a_no)
Capability(id="d", handler=None, verifier=is_there, reconciler=changed_on_the_way)

# ruff: noqa
"""An answer that is worked out, and never from the other system."""
import functools

from causeway.registry.capability import Capability


def says(answer, intent, key):
    return answer


def compares_nothing(intent, result):
    return result is not None


Capability(id="a", handler=None, reconciler=functools.partial(says, False))
Capability(id="b", handler=None, verifier=compares_nothing)

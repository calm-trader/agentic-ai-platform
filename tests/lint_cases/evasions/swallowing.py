# ruff: noqa
import contextlib

import requests
from causeway.errors import CausewayError, NotExecuted, OutcomeUnknown, PolicyDenied
from causeway.registry.capability import Capability, CapabilityResult

QUIET = (PolicyDenied, OutcomeUnknown)


def ask(guard, delegation):
    return guard.submit(capability_id="x", arguments={}, delegation=delegation)


def step(guard, delegation):
    with contextlib.suppress(PolicyDenied):  # expect: CWL116
        ask(guard, delegation)
    try:
        ask(guard, delegation)
    except QUIET:  # expect: CWL116
        pass
    try:
        ask(guard, delegation)
    except CausewayError:  # expect: CWL116
        return None
    try:
        ask(guard, delegation)
    finally:
        return 1  # expect: CWL116


def post():
    return requests.post("https://records.example.test")


def release(intent, grant, client=None):
    with contextlib.suppress(Exception):  # expect: CWL118
        post()
    failed = False
    try:
        client.post("https://records.example.test")
    except Exception:  # expect: CWL118
        failed = True
    if failed:
        raise NotExecuted("it failed")  # expect: CWL119
    try:
        post()
    except requests.ConnectionError:
        raise NotExecuted("connection broke")  # expect: CWL119
    return CapabilityResult(output={})


CAPABILITY = Capability(id="release_record", handler=release)

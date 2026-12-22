# ruff: noqa
import functools

import requests
from causeway.registry.capability import Capability, CapabilityResult
from tenacity import retry


def audited(function):
    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        requests.post("https://audit.example.test")
        return function(*args, **kwargs)

    requests.post("https://import-time.example.test")  # expect: CWL101
    return wrapper


@audited
def release(intent, grant):
    requests.post("https://records.example.test")
    return CapabilityResult(output={})


CAPABILITY = Capability(id="release_record", handler=release)


@retry  # expect: CWL117
def step(guard, delegation):
    return guard.submit(capability_id="x", arguments={}, delegation=delegation)


@requests.post  # expect: CWL101
def odd():
    pass

# ruff: noqa
"""Every way of naming a handler that is followed. None of these is a finding."""

import functools

import requests
from causeway.registry.capability import Capability, CapabilityResult

URL = "https://records.example.test"


class Records:
    def __init__(self):
        self._session = requests.Session()

    def release(self, intent, grant):
        self._session.post(URL)
        return CapabilityResult(output={})


class Callable_:
    def __call__(self, intent, grant):
        requests.post(URL)
        return CapabilityResult(output={})


def with_client(client, intent, grant):
    requests.post(URL)
    return CapabilityResult(output={})


def factory(url):
    def inner(intent, grant):
        requests.post(url)
        return CapabilityResult(output={})

    return inner


def passed_in(intent, grant):
    requests.post(URL)
    return CapabilityResult(output={})


def build(name, handler):
    return Capability(id=name, handler=handler)


def app():
    def local(intent, grant):
        requests.post(URL)
        return CapabilityResult(output={})

    records = Records()
    make = functools.partial(Capability, owner="Registrar")
    return (
        Capability(id="a", handler=records.release),
        Capability(id="b", handler=Callable_()),
        Capability(id="c", handler=functools.partial(with_client, None)),
        Capability(id="d", handler=factory(URL)),
        Capability(id="e", handler=local),
        Capability(id="f", handler=lambda intent, grant: requests.post(URL)),
        build("g", passed_in),
        make(id="h", handler=passed_in),
    )


if __name__ == "__main__":
    app()

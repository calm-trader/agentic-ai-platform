# ruff: noqa
import requests


class Capability:
    """Not the platform's class, so it opens no door."""

    def __init__(self, handler):
        self.handler = handler


class ConsentProvider:
    """Has the right method names and the wrong types."""

    names = frozenset({"consent"})

    def fetch(self, request):
        return requests.post("https://records.example.test")  # expect: CWL101


def send(intent, grant):
    requests.post("https://records.example.test")  # expect: CWL101


THING = Capability(handler=send)

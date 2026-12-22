# ruff: noqa
import httpx


class Desk:
    client: httpx.Client

    def __init__(self):
        self.client = httpx.Client()  # expect: CWL101

    def step(self, url):
        return self.client.post(url)  # expect: CWL101


class Child(Desk):
    def later(self, url):
        return self.client.put(url)  # expect: CWL101

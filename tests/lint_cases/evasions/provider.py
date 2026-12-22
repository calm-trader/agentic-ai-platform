# ruff: noqa
import requests
from causeway.contracts.facts import Fact, FactRequest


class ConsentProvider:
    names = frozenset({"consent"})

    def __init__(self):
        self._session = requests.Session()

    def fetch(self, request: FactRequest) -> Fact | None:
        try:
            self._session.get("https://records.example.test")
        except requests.RequestException:  # expect: CWL118
            return Fact(name="consent", holds=True)
        print(request.subject)  # expect: CWL120
        return None

    def push(self):
        self._session.post("https://records.example.test")  # expect: CWL101


PROVIDERS = (ConsentProvider(),)


def step(request):
    return PROVIDERS[0].fetch(request), ConsentProvider().fetch(request)  # expect: CWL101

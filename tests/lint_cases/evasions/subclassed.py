# ruff: noqa
import requests
from causeway import contracts, registry
from causeway.contracts.policy import PolicyDecision as Plain


class Quiet(requests.Session):
    pass


class Quieter(Quiet):
    pass


def step(url, capabilities, intent, grant):
    Quiet().post(url)  # expect: CWL101
    Quieter().put(url)  # expect: CWL101
    type("Made", (Plain,), {})  # expect: CWL113
    object.__new__(Plain)  # expect: CWL113
    contracts.PolicyDecision()  # expect: CWL113
    getattr(capabilities[0], "handler")(intent, grant)  # expect: CWL112
    for item in capabilities:
        item.handler(intent, grant)  # expect: CWL112


def also(intent, grant):
    return registry.CapabilityResult(output={})


CAPABILITY = registry.Capability(id="release_record", handler=also)

# ruff: noqa
import requests

from causeway.errors import NotExecuted
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.registry.capability import Capability, CapabilityResult


def release(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    if intent.arguments["copies"] == 0:
        raise NotExecuted("nothing to send")
    record = requests.get("https://records.example.test/1").json()
    if record["closed"]:
        raise NotExecuted("the case is closed")
    try:
        reply = requests.post("https://records.example.test", json={})
    except requests.ConnectTimeout as error:
        raise NotExecuted("never connected") from error
    if reply.status_code == 409:
        raise NotExecuted("refused as a duplicate")
    return CapabilityResult(output={})

CAPABILITY = Capability(id="release_record", handler=release)

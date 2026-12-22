# ruff: noqa
import requests
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.registry.capability import Capability, CapabilityResult


def release(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    requests.post("https://records.example.test", json={})
    return CapabilityResult(output={"sent": True})

CAPABILITY = Capability(id="release_record", handler=release)

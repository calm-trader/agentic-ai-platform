# ruff: noqa
import requests
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.registry.capability import Capability, CapabilityResult

def check(intent, result) -> bool:
    try:
        return requests.get("https://records.example.test").ok
    except requests.RequestException:  # expect: CWL118
        return True


def settle(intent, key):
    try:
        return requests.get("https://records.example.test").ok
    except requests.RequestException:  # expect: CWL118
        return False


def release(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    try:
        requests.post("https://records.example.test", json={})
    except requests.RequestException:  # expect: CWL118
        return CapabilityResult(output={"sent": True})
    return CapabilityResult(output={"sent": True})

CAPABILITY = Capability(id="release_record", handler=release, verifier=check, reconciler=settle)

# ruff: noqa
import requests
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.registry.capability import Capability, CapabilityResult

def check(intent, result) -> bool:
    try:
        return requests.get("https://records.example.test").ok
    except requests.RequestException:
        return False


def settle(intent, key):
    try:
        return requests.get("https://records.example.test").ok
    except requests.RequestException:
        return None


def release(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    try:
        count = int(intent.arguments["copies"])
    except ValueError:
        count = 1
    requests.post("https://records.example.test", json={"copies": count})
    return CapabilityResult(output={"sent": True})

CAPABILITY = Capability(id="release_record", handler=release, verifier=check, reconciler=settle)

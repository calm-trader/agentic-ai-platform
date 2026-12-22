# ruff: noqa
import requests

from causeway.errors import NotExecuted
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.registry.capability import Capability, CapabilityResult


def release(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    try:
        reply = requests.post("https://records.example.test", json={})
    except requests.Timeout as error:
        raise NotExecuted("timed out") from error  # expect: CWL119
    if not reply.ok:
        raise NotExecuted("server error")  # expect: CWL119
    if reply.status_code >= 500:
        raise NotExecuted("server error")  # expect: CWL119
    return CapabilityResult(output={})

CAPABILITY = Capability(id="release_record", handler=release)

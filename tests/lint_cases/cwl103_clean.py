# ruff: noqa
import socket
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.registry.capability import Capability, CapabilityResult


def release(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    socket.create_connection(("records.example.test", 9100))
    return CapabilityResult(output={"sent": True})

CAPABILITY = Capability(id="release_record", handler=release)

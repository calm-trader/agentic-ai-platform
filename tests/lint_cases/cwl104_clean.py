# ruff: noqa
import psycopg
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.registry.capability import Capability, CapabilityResult


def release(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    psycopg.connect("dbname=records").execute("UPDATE letters SET sent = true")
    return CapabilityResult(output={"sent": True})

CAPABILITY = Capability(id="release_record", handler=release)

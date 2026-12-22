# ruff: noqa
import sqlite3

from causeway.stores import SqliteStore
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.registry.capability import Capability, CapabilityResult

STORE = SqliteStore("/srv/causeway.db")

def release(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    sqlite3.connect("var/letters.db").execute("SELECT 1")
    return CapabilityResult(output={})

CAPABILITY = Capability(id="release_record", handler=release)

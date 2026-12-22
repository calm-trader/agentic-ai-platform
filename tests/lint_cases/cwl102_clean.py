# ruff: noqa
import subprocess
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.registry.capability import Capability, CapabilityResult


def release(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    subprocess.run(["lpr", "letter.pdf"], check=True)
    return CapabilityResult(output={"sent": True})

CAPABILITY = Capability(id="release_record", handler=release)

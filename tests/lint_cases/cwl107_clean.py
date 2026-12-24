# ruff: noqa
import anthropic
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.registry.capability import Capability, CapabilityResult


def release(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    anthropic.Anthropic().messages.create(model="m", max_tokens=9, messages=[])
    return CapabilityResult(output={"sent": True})

CAPABILITY = Capability(id="release_record", handler=release)

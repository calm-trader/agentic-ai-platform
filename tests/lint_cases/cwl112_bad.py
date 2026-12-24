# ruff: noqa
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.registry.capability import Capability, CapabilityResult


def release(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    return CapabilityResult(output={})

CAPABILITY = Capability(id="release_record", handler=release)


def shortcut(registry, intent, grant):
    release(intent, grant)  # expect: CWL112
    return registry.get("release_record").handler(intent, grant)  # expect: CWL112

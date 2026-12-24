# ruff: noqa
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.registry.capability import Capability, CapabilityResult


def release(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    return CapabilityResult(output={})

CAPABILITY = Capability(id="release_record", handler=release)


class Router:
    def handler(self, event: str) -> str:
        return event


def shortcut(guard, delegation):
    Router().handler("opened")
    return guard.submit(capability_id="release_record", arguments={}, delegation=delegation)

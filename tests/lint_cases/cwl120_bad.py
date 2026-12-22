# ruff: noqa
import logging
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.registry.capability import Capability, CapabilityResult

log = logging.getLogger(__name__)


def note(text: str) -> None:
    log.info(text)  # expect: CWL120


def release(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    name = intent.arguments["name"]
    print(intent)  # expect: CWL120
    log.info("sending to %s", name)  # expect: CWL120
    log.debug(f"{intent.arguments}")  # expect: CWL120
    note(name)
    return CapabilityResult(output={})

CAPABILITY = Capability(id="release_record", handler=release)

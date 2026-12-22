# ruff: noqa
import logging

import requests
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.registry.capability import Capability, CapabilityResult

log = logging.getLogger(__name__)
print("starting")


def release(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    name = intent.arguments["name"]
    log.info("sending %s under %s", intent.action_id, grant.grant_id)
    reply = requests.post("https://records.example.test", json={"name": name})
    log.info("answered %s", reply.status_code)
    return CapabilityResult(output={})

CAPABILITY = Capability(id="release_record", handler=release)

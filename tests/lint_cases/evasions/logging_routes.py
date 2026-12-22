# ruff: noqa
import dataclasses
import logging
import sys

from causeway.registry.capability import Capability, CapabilityResult

LOG = logging.getLogger("x")


def release(intent, grant):
    same = intent
    words = [same.arguments["name"]]
    LOG.info("x", extra={"args": intent.arguments})  # expect: CWL120
    LOG.info("%s", dataclasses.asdict(same))  # expect: CWL120
    sys.stdout.write(str(words))  # expect: CWL120
    for word in words:
        print(word.upper())  # expect: CWL120
    print(grant.secret_ref, {**intent.arguments})  # expect: CWL120
    print(len(words), intent.digest)

    def inner():
        print(intent.subject)  # expect: CWL120

    inner()
    return CapabilityResult(output={})


CAPABILITY = Capability(id="release_record", handler=release)

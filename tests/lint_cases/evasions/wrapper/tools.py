# ruff: noqa
from causeway.registry import Capability, CapabilityResult

from transport import deliver


def release(intent, grant):
    deliver("https://records.example.test")
    return CapabilityResult(output={})


CAPABILITY = Capability(id="release_record", handler=release)

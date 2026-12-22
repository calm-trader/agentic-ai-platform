# ruff: noqa
"""The name ends up in whatever logs the exception."""

from causeway.registry.capability import Capability


def release(intent, grant):
    raise ValueError(intent.arguments["name"])


CAPABILITY = Capability(id="release_record", handler=release)

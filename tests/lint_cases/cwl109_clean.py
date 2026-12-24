# ruff: noqa
import json as codec

CODECS = {"json": codec}


def load(name: str) -> object:
    return CODECS[name]

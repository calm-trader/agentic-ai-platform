# ruff: noqa
import os


def region() -> str:
    if "CI" in os.environ:
        return "local"
    return os.environ.get("RECORDS_REGION", "north")

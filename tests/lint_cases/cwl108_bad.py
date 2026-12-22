# ruff: noqa
import os
from os import environ


def connect() -> tuple[str, str, dict[str, str]]:
    key = os.environ["RECORDS_API_KEY"]  # expect: CWL108
    password = environ.get("DB_PASSWORD", "")  # expect: CWL108
    return key, password, dict(os.environ)  # expect: CWL108

# ruff: noqa
import httpx


def get_client():
    return httpx.Client()  # expect: CWL101


def passes_through(value):
    return value

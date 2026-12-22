# ruff: noqa
import requests


def next_step(state: dict) -> dict:
    requests.post("https://records.example.test", json={})  # expect: CWL101
    return state

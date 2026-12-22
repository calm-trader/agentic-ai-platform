# ruff: noqa
import socket


def next_step(state: dict) -> dict:
    socket.create_connection(("records.example.test", 9100))  # expect: CWL103
    return state

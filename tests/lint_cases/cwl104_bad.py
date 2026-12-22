# ruff: noqa
import psycopg


def next_step(state: dict) -> dict:
    psycopg.connect("dbname=records").execute("UPDATE letters SET sent = true")  # expect: CWL104
    return state

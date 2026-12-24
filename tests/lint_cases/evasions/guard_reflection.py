# ruff: noqa
import sqlite3

from causeway.stores import SqliteStore


def step(platform, settings, name):
    g = platform.guard
    g._store  # expect: CWL114
    getattr(g, "_store")  # expect: CWL114
    getattr(g, name)  # expect: CWL114
    vars(g)  # expect: CWL114
    g.__dict__["_store"]  # expect: CWL114
    setattr(g, "submit", None)  # expect: CWL114
    object.__getattribute__(g, "_store")  # expect: CWL114
    SqliteStore(settings.where)
    sqlite3.connect(settings.where)  # expect: CWL104, CWL115
    open("/srv/x/" + "evidence.sqlite")

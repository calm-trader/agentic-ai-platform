"""Index the last custody commitment. Full verification rebuilds it from every row."""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable

from ..authority.signer import row_tag
from ..errors import EvidenceChainBroken

_TABLES = {
    "settings": "name value",
    "protected": "ref at run_id",
    "holds": "kind target hold_id since",
    "disposals": "kind ref at pending",
    "people": "run_id form party",
}
_LAST = """instr(run_rows, '"custody":') > 0"""
SCHEMA = (
    "CREATE TABLE people (run_id TEXT, form TEXT, party TEXT, PRIMARY KEY(run_id, form))",
    "CREATE INDEX by_party ON people(party, form)",
    "CREATE INDEX by_form ON people(form, run_id)",
    "CREATE TABLE disposals (kind TEXT, ref TEXT, at TEXT, pending INTEGER,"
    " PRIMARY KEY(kind, ref))",
    "CREATE INDEX pending_clean ON disposals(pending) WHERE pending = 1",
    "CREATE TABLE custody_delta (sign INTEGER, body TEXT)",
    "CREATE TABLE custody_total (n INTEGER, digest TEXT)",
    "INSERT INTO custody_total VALUES (0, '0')",
    f"CREATE INDEX custody_last ON events(sequence) WHERE {_LAST}",
    "CREATE INDEX detail_age ON protected(at, run_id)",
    "CREATE INDEX run_age ON runs(saved_at)",
    "CREATE INDEX run_details ON events(run_id) WHERE protected_ref IS NOT NULL",
    "CREATE INDEX action_details ON events(action_id) WHERE protected_ref IS NOT NULL",
)


def install(db: sqlite3.Connection) -> None:
    for statement in SCHEMA:
        db.execute(statement)
    # No callback or key is needed to notice a write by a different connection.
    for table, fields in _TABLES.items():
        for op in ("INSERT", "UPDATE", "DELETE"):
            changes = ""
            for name, sign in (("OLD", -1), ("NEW", 1)):
                if (op, name) in (("INSERT", "OLD"), ("DELETE", "NEW")):
                    continue
                values = ", ".join(f"{name}.{f}" for f in fields.split())
                changes += (f"INSERT INTO custody_delta VALUES ({sign},"
                            f" json_array('{table}', {values}));")
            db.execute(f"CREATE TRIGGER track_{table}_{op} AFTER {op} ON {table}"
                       f" BEGIN {changes} END")


def _total(secret: bytes, n: int, digest: str,
           changes: Iterable[tuple[int, str]]) -> tuple[int, str]:
    # Each table has unique keys. Removing a row cancels its keyed contribution.
    value = int(digest, 16)
    for sign, body in changes:
        n += sign
        value ^= int(row_tag(secret, body.encode()), 16)
    return n, format(value, "x")


def _stamp(secret: bytes, total: tuple[int, str]) -> str:
    return row_tag(secret, json.dumps(total).encode())


def pending(db: sqlite3.Connection) -> bool:
    return db.execute("SELECT 1 FROM custody_delta LIMIT 1").fetchone() is not None


def changes(db: sqlite3.Connection) -> list[tuple[int, str]]:
    return db.execute("SELECT * FROM custody_delta").fetchall()


def seal(db: sqlite3.Connection, secret: bytes, deltas: list[tuple[int, str]]) -> dict[str, str]:
    previous = db.execute("SELECT * FROM custody_total").fetchone()
    total = _total(secret, previous[0], previous[1], deltas)
    db.execute("UPDATE custody_total SET n=?, digest=?", total)
    db.execute("DELETE FROM custody_delta")
    return {"custody": _stamp(secret, total)}


def latest(db: sqlite3.Connection, columns: str) -> tuple[object, ...] | None:
    row = db.execute(f"SELECT {columns} FROM events WHERE {_LAST} ORDER BY sequence DESC LIMIT 1"
                     ).fetchone()
    return row if row else None


def check(db: sqlite3.Connection, secret: bytes, expected: str | None, *, rebuild: bool) -> None:
    totals = db.execute("SELECT * FROM custody_total").fetchall()
    if len(totals) != 1:
        raise EvidenceChainBroken("custody: missing count: restore a complete backup")
    total = totals[0]
    if rebuild:
        rows = ((1, body) for table, fields in _TABLES.items() for body, in db.execute(
            f"SELECT json_array('{table}', {', '.join(fields.split())}) FROM {table}"
            + (" WHERE name != 'action_row_key'" if table == "settings" else "")
        ))
        if _total(secret, 0, "0", rows) != total:
            raise EvidenceChainBroken("custody: rows differ: restore a complete backup")
    if pending(db) or _stamp(secret, total) != (expected or _stamp(secret, (0, "0"))):
        raise EvidenceChainBroken("custody: commitment differs: restore a complete backup")

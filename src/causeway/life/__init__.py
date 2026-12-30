"""Finite tables. The caller supplies the facts, never a destination."""
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, NamedTuple

if TYPE_CHECKING:
    from .action import Next


class Row(NamedTuple):
    sources: str
    event: str
    target: str
    requires: str
    sentence: str
    changes: Mapping[str, Any]
    advice: "Next | None" = None


def checked(rows: tuple[Row, ...], states: set[str],
            guards: set[str]) -> dict[tuple[str, str], Row]:
    index: dict[tuple[str, str], Row] = {}
    for row in rows:
        if (not all(s.strip() for s in row[:5]) or row.requires not in guards
                or row.target not in states | {"="}):
            raise ValueError(f"table: incomplete row: supply a known state, guard and text {row}")
        for source in row.sources.split():
            pair = source, row.event
            if source not in states or pair in index:
                raise ValueError(f"table: invalid or repeated pair: give one row for {pair}")
            index[pair] = row
    seen = {"empty"}
    while more := {r.target for (s, _), r in index.items() if s in seen} - seen - {"="}:
        seen |= more
    if not index or seen != states:
        raise ValueError(f"table: unreachable state: connect {states - seen} to empty")
    return index

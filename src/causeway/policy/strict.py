"""Strict reading of JSON artifacts.

Policy is data, so a typing mistake in it is a security event. In 0.1 a rule with
``"purposez"`` loaded without complaint and matched *every* purpose. Everything
here fails instead, and names the place in the file, such as
``$.rules[3].purposez``.

What is refused: unknown keys, repeated keys, wrong types, empty lists, repeated
list members, and names that look like patterns. ``"*"`` in particular is refused,
because a reader would take it for a wildcard and the engine would not.
"""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Callable, Mapping
from datetime import date
from decimal import Decimal, InvalidOperation
from enum import Enum
from pathlib import Path
from typing import Any, NoReturn, TypeVar

from ..errors import ConfigurationError

T = TypeVar("T")
D = TypeVar("D")
E = TypeVar("E", bound=Enum)

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]*")

Parser = Callable[[Any, str], T]


def fail(path: str, problem: str) -> NoReturn:
    """Refuse an artifact, saying where the problem is."""
    raise ConfigurationError(f"{path}: {problem}")


def parse_json(text: str, origin: str) -> Any:
    """Parse JSON, refusing repeated keys, ``NaN`` and ``Infinity``.

    The standard parser keeps the last of two equal keys, so a reviewer could read
    ``"effect": "deny"`` while the engine loads the ``"allow"`` further down.
    """

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        seen: dict[str, Any] = {}
        for key, value in items:
            if key in seen:
                fail(origin, f"key {key!r} appears twice in one object")
            seen[key] = value
        return seen

    def constant(name: str) -> NoReturn:
        fail(origin, f"{name} is not a number a policy may use")

    try:
        return json.loads(
            text, object_pairs_hook=pairs, parse_constant=constant, parse_float=Decimal
        )
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ConfigurationError(f"{origin}: not valid JSON: {exc}") from exc


def read_json(path: Path) -> Any:
    """Read and parse one JSON file."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigurationError(f"{path}: cannot be read: {exc}") from exc
    return parse_json(text, str(path))


class StrictObject:
    """One JSON object whose every key must be asked for.

    Use as a context manager: leaving the block fails if a key was never read.
    """

    def __init__(self, raw: Any, path: str) -> None:
        if not isinstance(raw, Mapping):
            fail(path, f"expected an object, got {type(raw).__name__}")
        for key in raw:
            if not isinstance(key, str):
                fail(path, f"keys must be strings, got {key!r}")
        self.path = path
        self._raw: Mapping[str, Any] = raw
        self._known: list[str] = []

    def __enter__(self) -> StrictObject:
        return self

    def __exit__(self, kind: type[BaseException] | None, *_: object) -> None:
        # A misspelt required key surfaces as "missing"; the hint there covers it.
        if kind is None:
            for key in self._raw:
                if key not in self._known:
                    fail(f"{self.path}.{key}", f"unknown key{self._hint(key, self._known)}")

    def has(self, key: str) -> bool:
        """Whether the key is present. Does not count as reading it."""
        return key in self._raw

    def need(self, key: str, parser: Parser[T]) -> T:
        """Read a key that must be there."""
        self._known.append(key)
        if key not in self._raw:
            unread = [name for name in self._raw if name not in self._known]
            fail(f"{self.path}.{key}", f"required key is missing{self._hint(key, unread)}")
        return parser(self._raw[key], f"{self.path}.{key}")

    def get(self, key: str, parser: Parser[T], default: D) -> T | D:
        """Read a key that may be absent. ``null`` is not the same as absent."""
        self._known.append(key)
        if key not in self._raw:
            return default
        return parser(self._raw[key], f"{self.path}.{key}")

    @staticmethod
    def _hint(key: str, candidates: list[str]) -> str:
        close = difflib.get_close_matches(key, candidates, n=1)
        return f"; did you mean {close[0]!r}?" if close else ""


def text(value: Any, path: str) -> str:
    """A string with something in it."""
    if not isinstance(value, str) or not value.strip():
        fail(path, "expected non-empty text")
    return value


def optional_text(value: Any, path: str) -> str:
    """A string that may be empty."""
    if not isinstance(value, str):
        fail(path, f"expected text, got {type(value).__name__}")
    return value


def name(value: Any, path: str) -> str:
    """An identifier. Spaces, ``*`` and other pattern characters are refused."""
    if not isinstance(value, str) or _NAME.fullmatch(value) is None:
        fail(path, f"{value!r} is not a plain name")
    return value


def boolean(value: Any, path: str) -> bool:
    """A real true or false. ``"false"`` is a truthy string, so it is refused."""
    if not isinstance(value, bool):
        fail(path, f"expected true or false, got {value!r}")
    return value


def integer(minimum: int) -> Parser[int]:
    """A whole number of at least ``minimum``."""

    def parse(value: Any, path: str) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            fail(path, f"expected a whole number of at least {minimum}, got {value!r}")
        return value

    return parse


def probability(value: Any, path: str) -> float:
    """A number in (0, 1]. Zero is refused: as a deny threshold it stops everything."""
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        fail(path, f"expected a number, got {value!r}")
    if not 0 < value <= 1:  # also false for NaN
        fail(path, f"expected a number above 0 and at most 1, got {value}")
    return float(value)


def amount(value: Any, path: str) -> Decimal:
    """Money as text, such as ``"10000.00"``, or a whole number."""
    if isinstance(value, bool) or not isinstance(value, (int, str, Decimal)):
        fail(path, f"write an amount as text, got {value!r}")
    try:
        parsed = Decimal(value)
    except InvalidOperation:
        fail(path, f"{value!r} is not an amount")
    if not parsed.is_finite() or parsed < 0:
        fail(path, f"expected a finite amount of zero or more, got {value!r}")
    return parsed


def enumeration(kind: type[E]) -> Parser[E]:
    """One member of a closed list, by its value."""

    def parse(value: Any, path: str) -> E:
        if isinstance(value, str):
            for member in kind:
                if member.value == value:
                    return member
        fail(path, f"{value!r} is not one of {[member.value for member in kind]}")

    return parse


def list_of(parser: Parser[T], *, allow_empty: bool = False) -> Parser[tuple[T, ...]]:
    """A list. An empty one is refused unless empty has a clear meaning.

    ``"purposes": []`` could mean "any purpose" or "no purpose". A rule that means
    "any" leaves the key out.
    """

    def parse(value: Any, path: str) -> tuple[T, ...]:
        if not isinstance(value, (list, tuple)):
            fail(path, f"expected a list, got {type(value).__name__}")
        if not value and not allow_empty:
            fail(path, "an empty list is ambiguous; leave the key out instead")
        return tuple(parser(item, f"{path}[{index}]") for index, item in enumerate(value))

    return parse


def set_of(parser: Parser[T], *, allow_empty: bool = False) -> Parser[frozenset[T]]:
    """A list without repeats, as a set."""
    many = list_of(parser, allow_empty=allow_empty)

    def parse(value: Any, path: str) -> frozenset[T]:
        items = many(value, path)
        if len(set(items)) != len(items):
            fail(path, "the list repeats a member")
        return frozenset(items)

    return parse


def map_of(parser: Parser[T]) -> Parser[dict[str, T]]:
    """An object with free keys, each a plain name, and values of one kind."""

    def parse(value: Any, path: str) -> dict[str, T]:
        if not isinstance(value, Mapping):
            fail(path, f"expected an object, got {type(value).__name__}")
        return {name(key, path): parser(item, f"{path}.{key}") for key, item in value.items()}

    return parse


def optional(parser: Parser[T]) -> Parser[T | None]:
    """A value that may be ``null``, where ``null`` has a stated meaning."""
    return lambda value, path: None if value is None else parser(value, path)


def day(value: Any, path: str) -> date:
    """A calendar date as ``YYYY-MM-DD``."""
    if not isinstance(value, str) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is None:
        fail(path, f"expected a date such as 2026-12-22, got {value!r}")
    try:
        return date.fromisoformat(value)
    except ValueError:
        fail(path, f"{value!r} is not a real date")


def build(path: str, make: Callable[[], T]) -> T:
    """Run a constructor that checks its own rules, and add the place to its complaint."""
    try:
        return make()
    except ConfigurationError as exc:
        raise ConfigurationError(f"{path}: {exc}") from exc

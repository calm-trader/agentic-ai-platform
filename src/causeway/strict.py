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
import functools
import inspect
import json
import math
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from enum import Enum
from pathlib import Path
from typing import Any, Final, NewType, NoReturn, TypeVar

from .canonical import canonical_json, one_spelling, utc
from .errors import ConfigurationError, ContractViolation

T = TypeVar("T")
D = TypeVar("D")
E = TypeVar("E", bound=Enum)

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]*")

Parser = Callable[[Any, str], T]


def fail(path: str, problem: str) -> NoReturn:
    """Refuse an artifact, saying where the problem is."""
    raise ConfigurationError(f"{path}: {problem}")


def read(parser: Parser[T], value: object, path: str) -> T:
    """Keep conversion errors at the field that asked for the value."""
    try:
        return parser(value, path)
    except json.JSONDecodeError as exc:
        fail(path, f"not valid JSON at line {exc.lineno}: give one JSON value")
    except (TypeError, ValueError, ArithmeticError, RecursionError) as exc:
        raise ConfigurationError(f"{path}: invalid value: use a smaller or simpler value") from exc


def parse_json(text: str | bytes, origin: str, *, number: type[Decimal] | type[float] = Decimal,
               envelope: bool = False) -> Any:
    """Parse JSON, refusing repeated keys, ``NaN`` and ``Infinity``.

    The standard parser keeps the last of two equal keys, so a reviewer could read
    ``"effect": "deny"`` while the engine loads the ``"allow"`` further down.
    """

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        seen: dict[str, Any] = {}
        for key, value in items:
            if key in seen:
                fail(origin, "key appears twice in one object: give each key once")
            seen[key] = value
        return seen

    def constant(name: str) -> NoReturn:
        fail(origin, f"{name} is not a number a policy may use: give a finite number")

    def validate(item: Any) -> None:
        if type(item) is str:
            item.encode("utf-8")
        elif type(item) is list:
            for member in item:
                validate(member)
        elif type(item) is dict:
            for key, member in item.items():
                # JSON keys are always strings. Escapes can still give a lone surrogate.
                key.encode("utf-8")
                validate(member)
        elif isinstance(item, float) and not math.isfinite(item):
            fail(origin, "number out of range: use a finite number")

    def parse(raw: str | bytes, path: str) -> Any:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        value = json.loads(
            optional_text(raw, path), object_pairs_hook=pairs,
            parse_constant=constant, parse_float=number
        )
        # An RPC call has a second door. Its tool must reject bad fields with
        # the call id and the session's own refusal, not a JSON syntax error.
        if envelope and isinstance(value, dict) and value.get("method") == "tools/call":
            validate({k: v for k, v in value.items() if k != "params"})
        else:
            validate(value)
        return value

    return read(parse, text, origin)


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
        self.path = path
        self._raw: dict[str, Any] = mapping(raw, path)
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
        return read(parser, self._raw[key], f"{self.path}.{key}")

    def get(self, key: str, parser: Parser[T], default: D) -> T | D:
        """Read a key that may be absent. ``null`` is not the same as absent."""
        self._known.append(key)
        if key not in self._raw:
            return default
        return read(parser, self._raw[key], f"{self.path}.{key}")

    @staticmethod
    def _hint(key: str, candidates: list[str]) -> str:
        close = difflib.get_close_matches(key, candidates, n=1)
        return f"; did you mean {close[0]!r}?" if close else ""


def text(value: Any, path: str) -> str:
    """A string with something in it."""
    if not issubclass(type(value), str) or not str.strip(value):
        fail(path, "expected non-empty text: supply a word or phrase")
    return optional_text(str.__str__(value), path)


def optional_text(value: Any, path: str) -> str:
    """A string that may be empty."""
    if not isinstance(value, str):
        fail(path, "expected text: use a string")
    word = str.__str__(value)
    try:
        word.encode("utf-8")
    except UnicodeError:
        fail(path, "broken character: use Unicode text")
    return word


def name(value: Any, path: str) -> str:
    """An identifier. Spaces, ``*`` and other pattern characters are refused."""
    word = optional_text(value, path)
    if _NAME.fullmatch(word) is None:
        fail(path, "value is not a plain name: start with a letter or digit and use A-Z, "
             "a-z, 0-9 or _.:/-")
    return word


_INVISIBLE: Final = frozenset(
    "\u034f\u115f\u1160\u17b4\u17b5\u180b\u180c\u180d\u180f\u2800\u3164\uffa0"
) | frozenset(chr(code) for code in (*range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0)))
"""Characters that show nothing and that Unicode counts as letters, marks or symbols."""


_PUNCTUATION = "\u2018\u2019\u201b\u02bc\uff07"
Id = NewType("Id", str)


def _spelling(raw: str) -> str:
    if raw.isascii() and raw.isprintable():
        if "  " not in raw:
            return raw.strip(" ")
        return " ".join(raw.split())

    def visible(char: str) -> str:
        if char.isspace():
            return " "
        category = unicodedata.category(char)
        if char in _INVISIBLE or category.startswith("C"):
            return ""
        if category == "Pd" or char == "\u2212":
            return "-"
        return "'" if char in _PUNCTUATION else char

    return " ".join(one_spelling("".join(map(visible, raw))).split())


def identifier(value: object, path: str, *, public: bool = False) -> Id:
    """At an identity boundary only. Keep the exact spelling for access."""
    raw = str.__str__(value) if isinstance(value, str) else ""
    canonical = _spelling(raw)
    if canonical != raw or not canonical:
        advice = ("use NFC, single spaces between words, visible characters, "
                  "plain - and straight '")
        if public and canonical and len(canonical) <= 200:
            advice = f"use {canonical!r}"
        raise ContractViolation(f"{path}: invalid permanent id: {advice}")
    return Id(canonical)


def comparison(value: str, *, party: bool = False) -> str:
    """Text for exclusion and counting. A typed party can also be a record number."""
    text = _spelling(str.__str__(value))
    if text.isascii():
        return text.casefold()
    if party:
        # Preserve distinct record names such as maß and mass.
        key = "".join(f if len(f := c.casefold()) == 1 else c.lower() for c in text)
    else:
        key = unicodedata.normalize("NFKC", text).casefold()
    key = key.replace("\u0131", "i").replace("i\u0307", "i")
    return unicodedata.normalize("NFC" if party else "NFKC", key)


def whole(value: Any, path: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        fail(path, "invalid count: expected a whole number")
    return int.__int__(value)


def plain(value: Any, path: str = "value") -> Any:
    """Discard overrides before any comparison or serialization."""
    if isinstance(value, str):
        return str.__str__(value)
    if isinstance(value, int) and not isinstance(value, bool):
        return whole(value, path)
    if isinstance(value, float):
        return float.__float__(value)
    if isinstance(value, Decimal):
        return Decimal(value)
    return value


def output(value: Any, path: str) -> Any:
    """One returned field. The guard may still need the other fields after an effect."""
    def copy(item: Any, here: str) -> Any:
        if isinstance(item, Mapping):
            return {text(k, here): v for k, v in mapping(item, here, copy).items()}
        for kind in (list, tuple, set, frozenset):
            if isinstance(item, kind):
                return kind(copy(member, here) for member in item)
        raw = plain(item)
        if isinstance(raw, datetime):
            return moment(raw, here)
        if raw is None or type(raw) in (str, int, bool, float, Decimal):
            canonical_json(raw)
            return raw
        fail(here, "unsupported result: supply plain text or numbers")

    return read(copy, value, path)


def record(value: object, kind: type[T], path: str) -> T:
    if not isinstance(value, kind):
        fail(path, f"invalid record: return a {kind.__name__}")
    return value


def mapping(value: object, path: str, item: Parser[T] = plain) -> dict[str, T]:
    if not isinstance(value, Mapping):
        fail(path, "expected an object: give a mapping with text keys")
    result: dict[str, T] = {}
    for key, member in value.items():
        word = optional_text(key, path)
        if word in result:
            fail(path, "key appears twice: supply each key once")
        result[word] = read(item, member, path)
    return result


def choice(value: object, path: str, options: Iterable[str]) -> str:
    word = optional_text(value, path)
    if word not in options:
        fail(path, "option not offered: choose a listed option")
    return word


def moment(value: Any, path: str) -> datetime:
    try:
        when = utc(datetime.fromisoformat(value) if isinstance(value, str) else value)
        return datetime(when.year, when.month, when.day, when.hour, when.minute,
                        when.second, when.microsecond, UTC)
    except (TypeError, ValueError, OverflowError):
        fail(path, "invalid instant: use an ISO date and time with a time zone")


def digest(value: Any, path: str) -> str:
    word = text(value, path)
    if not re.fullmatch("sha256:[0-9a-f]{64}", word):
        fail(path, "invalid digest: supply sha256 and a colon followed by 64 lowercase hex digits")
    return word


def boolean(value: Any, path: str) -> bool:
    """A real true or false. ``"false"`` is a truthy string, so it is refused."""
    if type(value) is not bool:
        fail(path, "invalid switch: expected true or false")
    return value


def integer(minimum: int) -> Parser[int]:
    """A whole number of at least ``minimum``."""

    def parse(value: Any, path: str) -> int:
        number = whole(value, path)
        if number < minimum:
            fail(path, f"invalid count: expected a whole number of at least {minimum}")
        return number

    return parse


def finite(value: object, path: str, *, low: float, high: float | None, open_low: bool) -> float:
    """Check both the supplied value and its float representation."""
    boolean(open_low, f"{path}.open_low")

    def inside(n: Any) -> bool:
        return bool((low < n if open_low else low <= n) and (high is None or n <= high))

    value = plain(value)
    try:
        if (isinstance(value, bool) or not isinstance(value, int | float | Decimal)
                or not inside(value)):
            raise ValueError
        number = float(value)
        if not math.isfinite(number) or not inside(number):
            raise ValueError
        return number
    except (ArithmeticError, ValueError):
        end = "" if high is None else f" and at most {high}"
        start = "above" if open_low else "at least"
        fail(path, f"out of range: expected a number {start} {low}{end}")


def share(value: Any, path: str) -> float:
    return finite(value, path, low=0, high=1, open_low=False)


def probability(value: Any, path: str) -> float:
    return finite(value, path, low=0, high=1, open_low=True)


def duration(value: object, path: str, *, maximum: timedelta | None = None,
             zero: bool = False) -> timedelta:
    boolean(zero, f"{path}.zero")
    if maximum is not None and not isinstance(maximum, timedelta):
        fail(path, "invalid maximum: give a timedelta")
    if (not isinstance(value, timedelta) or value < timedelta(0)
            or (not zero and not value) or (maximum is not None and value > maximum)):
        end = "" if maximum is None else f" up to {maximum}"
        start = "nonnegative" if zero else "positive"
        fail(path, f"invalid duration: use a {start} timedelta{end}")
    return timedelta(days=value.days, seconds=value.seconds, microseconds=value.microseconds)


def sync(fn: object, path: str) -> Callable[..., Any]:
    """Check the declaration and each return, including disguised coroutines."""
    target = fn
    while isinstance(target, functools.partial):
        target = target.func
    if (not callable(fn) or inspect.iscoroutinefunction(target)
            or inspect.iscoroutinefunction(type(target).__call__)
            or inspect.isasyncgenfunction(target)
            or inspect.isasyncgenfunction(type(target).__call__)):
        fail(path, "invalid callback: use a synchronous function")

    def call(*args: Any, **kwargs: Any) -> Any:
        result = fn(*args, **kwargs)
        if inspect.isawaitable(result) or inspect.isasyncgen(result):
            if inspect.iscoroutine(result):
                result.close()
            fail(path, "callback returned an awaitable: return a value directly")
        return result

    return call


MAX_DECIMAL_PLACES = 64


def fits_decimal(value: Decimal) -> bool:
    """Bound the plain spelling on both sides of the point before expanding it."""
    exponent = value.as_tuple().exponent
    return (isinstance(exponent, int) and exponent >= -MAX_DECIMAL_PLACES
            and (value.adjusted() < MAX_DECIMAL_PLACES
                 or (value.is_zero() and exponent == MAX_DECIMAL_PLACES)))


def decimal(value: Any, path: str, *, keep_places: bool = False) -> Decimal:
    value = plain(value)
    if isinstance(value, bool) or not isinstance(value, (int, str, Decimal)):
        fail(path, "invalid decimal: write an amount as text or a whole number")
    if isinstance(value, str) and not re.fullmatch(
        r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?", value
    ):
        fail(path, "invalid amount: write ASCII digits such as 12.50")
    try:
        parsed = Decimal(value)
    except InvalidOperation:
        fail(path, "invalid amount: write a decimal number")
    if not parsed.is_finite():
        fail(path, "invalid number: use a finite amount of zero or more")
    if not fits_decimal(parsed):
        fail(path, "amount out of range: use at most 64 places on either side of the point")
    if keep_places:
        return parsed
    if not parsed:
        return Decimal(0)
    written = f"{parsed:f}"
    return Decimal(written.rstrip("0").rstrip(".") if "." in written else written)


def amount(value: Any, path: str, currency: str | None = None) -> Decimal:
    parsed = decimal(value, path, keep_places=currency is None)
    if parsed < 0:
        fail(path, "negative amount: use a finite amount of zero or more")
    return parsed if currency is None else minor_units(parsed, path, currency)


def minor_units(parsed: Decimal, path: str, currency: str) -> Decimal:
    """Check the scale of a canonical decimal. Policy decides the direction of a payment."""
    from .registry.currency import places

    scale = places(text(currency, "currency"))
    if scale is not None and int(parsed.as_tuple().exponent) < -scale:
        fail(path, f"too many decimal places: write at most {scale} without rounding")
    return parsed


def enumeration(kind: type[E]) -> Parser[E]:
    """One member of a closed list, by its value."""

    def parse(value: Any, path: str) -> E:
        value = plain(value)
        if isinstance(value, str):
            for member in kind:
                if member.value == value:
                    return member
        fail(path, f"value is not one of these: use one of {[member.value for member in kind]}")

    return parse


def list_of(parser: Parser[T], *, allow_empty: bool = False) -> Parser[tuple[T, ...]]:
    """A list. An empty one is refused unless empty has a clear meaning.

    ``"purposes": []`` could mean "any purpose" or "no purpose". A rule that means
    "any" leaves the key out.
    """

    def parse(value: Any, path: str) -> tuple[T, ...]:
        if not isinstance(value, (list, tuple)):
            fail(path, "expected a list: supply an array")
        if not value and not allow_empty:
            fail(path, "an empty list is ambiguous; leave the key out instead")
        return tuple(read(parser, item, f"{path}[{index}]") for index, item in enumerate(value))

    return parse


def required(value: T | None, missing: Exception) -> T:
    """Require a value even if the operation called below has an optional mode."""
    if value is None:
        raise missing
    return value


def freeze_names(owner: object, path: str, *fields: str) -> None:
    """Take a private copy of each collection of names on a frozen declaration."""
    for field in fields:
        values = getattr(owner, field)
        here = f"{path}.{field}"
        if not isinstance(values, Iterable) or isinstance(
                values, (str, bytes, bytearray, memoryview, Mapping)):
            fail(here, f'expected a collection of names: use {field}=frozenset({{"read"}})')
        names = frozenset(text(value, here) for value in values)
        object.__setattr__(owner, field, names)


def members(value: object, path: str, item: Parser[T], *, kind: type,
            empty: bool) -> tuple[T, ...] | frozenset[T]:
    """A declared collection with distinct parsed members."""
    boolean(empty, f"{path}.empty")
    if kind not in (tuple, frozenset, list) or type(value) is not kind:
        fail(path, f"wrong collection: use a {kind.__name__}")
    if not value and not empty:
        fail(path, "an empty list is ambiguous: leave the key out instead")
    parsed = tuple(read(item, v, f"{path}[{i}]") for i, v in enumerate(value))
    try:
        unique = frozenset(parsed)
    except TypeError:
        fail(path, "unhashable member: use immutable values")
    if len(unique) != len(parsed):
        fail(path, "the list repeats a member: use each value once")
    return unique if kind is frozenset else parsed


def set_of(parser: Parser[T], *, allow_empty: bool = False) -> Parser[frozenset[T]]:
    """A list without repeats, as a set."""
    def parse(value: Any, path: str) -> frozenset[T]:
        kind = tuple if isinstance(value, tuple) else list
        return frozenset(members(value, path, parser, kind=kind, empty=allow_empty))

    return parse


def map_of(parser: Parser[T]) -> Parser[dict[str, T]]:
    """An object with free keys, each a plain name, and values of one kind."""

    def parse(value: Any, path: str) -> dict[str, T]:
        pairs: dict[str, Any] = mapping(value, path)
        return {name(k, path): read(parser, v, f"{path}.{k}") for k, v in pairs.items()}

    return parse


def optional(parser: Parser[T]) -> Parser[T | None]:
    """A value that may be ``null``, where ``null`` has a stated meaning."""
    return lambda value, path: None if value is None else parser(value, path)


def day(value: Any, path: str) -> date:
    """A calendar date as ``YYYY-MM-DD``."""
    if not isinstance(value, str) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is None:
        fail(path, "expected a date such as 2026-12-22: use YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError:
        fail(path, "value is not a real date: use a calendar date")


def build(path: str, make: Callable[[], T]) -> T:
    """Run a constructor that checks its own rules, and add the place to its complaint."""
    try:
        return make()
    except ConfigurationError as exc:
        raise ConfigurationError(f"{path}: {exc}") from exc

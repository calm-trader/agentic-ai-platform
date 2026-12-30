"""Turning records into JSON text and back, exactly.

The canonical encoder is one-way: it writes ``Decimal("5")`` and ``"5"`` the same.
That is right for a digest and wrong for storage, because the handler must get the
number back. So every value JSON cannot express is written with its type in a tag,
and what comes back is equal to what went in. Digests and signatures therefore still
verify.

It is not pickle. A tag can only name a dataclass or enum defined in
``causeway.contracts``, so reading a tampered file can at worst build a wrong
record. It can never run code.

Strings are kept as they came, letter for letter, and a digest covers them the same way.
"""

from __future__ import annotations

import dataclasses
import json
import math
from collections.abc import Mapping, Set
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from functools import cache
from types import ModuleType, NoneType, UnionType
from typing import Any, Final, TypeVar, Union, get_args, get_origin, get_type_hints

from ..canonical import CanonicalEncodingError, to_rfc3339
from ..contracts import (
    action,
    delegation,
    evidence,
    facts,
    human,
    identity,
    judgment,
    labels,
    limits,
    operations,
    policy,
    purpose,
    risk,
    store,
)
from ..errors import CausewayError, ContractViolation
from ..life import action as life
from ..strict import day, moment, parse_json

T = TypeVar("T")

_MODULES: Final[tuple[ModuleType, ...]] = (
    action,
    delegation,
    evidence,
    facts,
    human,
    identity,
    judgment,
    labels,
    limits,
    operations,
    policy,
    purpose,
    risk,
    store,
)


def _storable_types() -> dict[str, type[Any]]:
    found: dict[str, type[Any]] = {}
    for module in _MODULES:
        for name, item in vars(module).items():
            if not isinstance(item, type) or item.__module__ != module.__name__:
                continue
            if dataclasses.is_dataclass(item) or issubclass(item, Enum):
                if name in found:  # pragma: no cover - a naming mistake in contracts
                    raise RuntimeError(f"two contract types are called {name}")
                found[name] = item
    found.update(State=life.State, ActionStatus=life.ActionStatus)
    return found


STORABLE: Final[Mapping[str, type[Any]]] = _storable_types()
"""The closed list of types a stored record may contain."""


def dumps(value: Any) -> str:
    """Encode ``value`` with sorted keys and no spaces. Refuses unknown types."""
    try:
        text = json.dumps(_encode(value), sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False)
        text.encode("utf-8")
    except (ValueError, ArithmeticError, RecursionError) as exc:
        raise CanonicalEncodingError("storage: invalid value: use finite, UTF-8 data") from exc
    return text


def loads(text: str, expected: type[T]) -> T:
    """Decode ``text``, which must hold an ``expected``."""
    value, fault = None, ""
    try:
        value = _decode(parse_json(text, "record", number=float))
    except (ValueError, TypeError, LookupError, AttributeError, ArithmeticError,
            CausewayError, RecursionError) as exc:
        fault = type(exc).__name__
    if fault:
        # Not chained: the original carries the text it failed on.
        raise ContractViolation(
            f"record: a stored {expected.__name__} cannot be read ({fault}): restore the row"
        )
    if not isinstance(value, expected) or (expected in (int, str) and type(value) is not expected):
        raise ContractViolation(f"record: wrong type: expected a stored {expected.__name__}")
    return value


def _encode(value: Any) -> Any:
    if value is None or isinstance(value, bool):
        return value
    # Enums come first: StrEnum is also a str, and IntEnum is also an int.
    if isinstance(value, Enum):
        return {"$enum": [_registered(type(value)), value.name]}
    if isinstance(value, (str, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CanonicalEncodingError("a non-finite float cannot be stored")
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise CanonicalEncodingError("a non-finite Decimal cannot be stored")
        return {"$decimal": str(value)}
    if isinstance(value, datetime):
        return {"$datetime": to_rfc3339(value)}
    if isinstance(value, date):
        return {"$day": value.isoformat()}
    if isinstance(value, timedelta):
        return {"$duration_us": value // timedelta(microseconds=1)}
    if isinstance(value, bytes):
        return {"$bytes": value.hex()}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {"$type": _registered(type(value)), "fields": {
            f.name: _encode(getattr(value, f.name)) for f in dataclasses.fields(value)
        }}
    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value):
            raise CanonicalEncodingError("object keys must be strings")
        encoded = {key: _encode(item) for key, item in value.items()}
        # Data that happens to use a tag as a key must not be read back as a tag.
        if any(key.startswith("$") for key in encoded):
            return {"$map": encoded}
        return encoded
    if isinstance(value, Set):
        members = [_encode(item) for item in value]
        return {"$set": sorted(members, key=lambda item: json.dumps(item, sort_keys=True))}
    if isinstance(value, tuple):
        return {"$tuple": [_encode(item) for item in value]}
    if isinstance(value, list):
        return [_encode(item) for item in value]
    raise CanonicalEncodingError(f"cannot store a {type(value).__name__}")


def _registered(kind: type[Any]) -> str:
    if STORABLE.get(kind.__name__) is not kind:
        raise CanonicalEncodingError(f"{kind.__name__} is not a contract type")
    return kind.__name__


@cache
def _enum_hints(kind: type[Any]) -> Mapping[str, Any]:
    """Only the fields that ``_fits`` can refuse."""
    return {name: hint for name, hint in get_type_hints(kind).items() if _names_an_enum(hint)}


def _names_an_enum(hint: Any) -> bool:
    if isinstance(hint, type) and issubclass(hint, Enum):
        return True
    return hint is NoneType or any(
        _names_an_enum(one) for one in get_args(hint) if one is not NoneType
    )


def _fits(hint: Any, value: Any) -> bool:
    """Whether ``value`` is an enum where the record asks for one. A digest writes an enum and
    its text the same, so a signed "denied" that came back as text would still verify, and
    every ``is DENIED`` would miss it."""
    if isinstance(hint, type) and issubclass(hint, Enum):
        return isinstance(value, hint)
    inner = get_args(hint)
    if isinstance(hint, UnionType) or get_origin(hint) is Union:
        return any(_fits(one, value) for one in inner if one is not NoneType or value is None)
    if hint is NoneType:
        return value is None
    if get_origin(hint) in (tuple, frozenset):
        return type(value) is get_origin(hint) and all(_fits(inner[0], item) for item in value)
    return False


def _decode(value: Any) -> Any:
    if isinstance(value, list):
        return [_decode(item) for item in value]
    if not isinstance(value, dict):
        return value
    if "$type" in value:
        if set(value) != {"$type", "fields"}:
            raise ValueError("extra or missing record key")
        kind = STORABLE[value["$type"]]
        if not dataclasses.is_dataclass(kind):
            raise ValueError("not a record type")
        fields = {key: _decode(item) for key, item in value["fields"].items()}
        if fields.keys() - {f.name for f in dataclasses.fields(kind)}:
            raise ValueError("unknown record field")
        for name, hint in _enum_hints(kind).items():
            if name in fields and not _fits(hint, fields[name]):
                raise TypeError("not the enum it should be")
        if kind is action.ActionIntent:
            fields["_stored_party"] = fields.pop("party")
        if kind is life.State and len(fields) != len(dataclasses.fields(kind)):
            raise ValueError("incomplete action facts")
        if kind is store.ActionRecord:
            if "facts" not in fields:
                raise ValueError("missing action facts")
            return life.validate(kind(**fields))
        return kind(**fields)
    tag = next((key for key in value if key.startswith("$")), None)
    if tag is None:
        return {key: _decode(item) for key, item in value.items()}
    if len(value) != 1:
        raise ValueError("a tagged value has extra keys")
    body = value[tag]
    match tag:
        case "$map":
            return {key: _decode(item) for key, item in body.items()}
        case "$enum" if isinstance(body, list) and len(body) == 2:
            kind = STORABLE[body[0]]
            if not issubclass(kind, Enum):
                raise ValueError("not an enum")
            return kind[body[1]]
        case "$decimal" if isinstance(body, str):
            amount = Decimal(body)
            if not amount.is_finite():
                raise ValueError("non-finite decimal")
            return amount
        case "$duration_us":
            if type(body) is not int:
                raise ValueError("invalid duration")
            return timedelta(microseconds=body)
        case "$day":
            return day(body, "record.day")
        case "$datetime":
            return moment(body, "record.time")
        case "$bytes":
            return bytes.fromhex(body)
        case "$set" if isinstance(body, list):
            members = frozenset(_decode(item) for item in body)
            if len(members) != len(body):
                raise ValueError("duplicate set member")
            return members
        case "$tuple" if isinstance(body, list):
            return tuple(_decode(item) for item in body)
    raise ValueError("unknown or malformed tag")

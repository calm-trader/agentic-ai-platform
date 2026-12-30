"""Canonical encoding and digests.

Everything the platform signs, approves, caches or audits is identified by the
digest of its *canonical* encoding, never by the bytes that happened to arrive
on the wire. Two structurally identical payloads must produce the same digest
whatever order their keys arrived in, or an attacker could re-order a dict and
present an approved action as a new one (and a reviewer could approve one
rendering of an action while a different rendering executes).

The rules, which the whole platform depends on:

* objects are encoded with sorted keys and no insignificant whitespace;
* text is encoded letter for letter. An accent can be written in two ways that look the
  same, and every access check here tells the two apart, so a digest has to as well.
  Where two spellings must count as one, ask for ``one_spelling`` first;
* ``Decimal`` is encoded as a string, never a float, because money must not
  round-trip through binary floating point;
* ``datetime`` is encoded as a UTC RFC 3339 string with a ``Z`` suffix;
* sets are encoded as sorted arrays;
* floats that are not finite are rejected rather than encoded as ``NaN``.

``digest()`` returns a prefixed, self-describing string ("sha256:...") so that
stored evidence records which algorithm produced them and the platform can
migrate without ambiguity.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import unicodedata
from collections.abc import Callable, Mapping, Sequence, Set
from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Final

DIGEST_ALGORITHM: Final = "sha256"
_DIGEST_PREFIX: Final = f"{DIGEST_ALGORITHM}:"
PLAIN_TYPES: Final = frozenset({str, int, bool, type(None)})
"""Exactly these types, not their subclasses: an enum that is also a string is not plain."""


class CanonicalEncodingError(TypeError):
    """A value cannot be canonically encoded, so it must not be signed."""


def _record_fields(value: Any) -> dict[str, Any]:
    # A new optional mapping can keep older records byte for byte when it is empty.
    return {
        item.name: getattr(value, item.name) for item in dataclasses.fields(value)
        if (not item.metadata.get("omit_empty_map")
            or getattr(value, item.name) not in ({}, (), frozenset()))
    }


def _normalise(value: Any) -> Any:
    """Reduce ``value`` to the JSON subset the canonical encoder accepts."""
    if type(value) in PLAIN_TYPES:  # nearly every value, so it is asked first
        return value
    if isinstance(value, str | int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CanonicalEncodingError(f"non-finite float cannot be canonicalised: {value!r}")
        # Floats are accepted but discouraged: use Decimal for anything that is
        # compared, summed or bounded by policy.
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise CanonicalEncodingError(f"non-finite Decimal cannot be canonicalised: {value!r}")
        return str(value)
    if isinstance(value, datetime):
        return to_rfc3339(value)
    if isinstance(value, Enum):
        return _normalise(value.value)
    if isinstance(value, bytes):
        return value.hex()
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _normalise(_record_fields(value))
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise CanonicalEncodingError(f"object keys must be strings, got {type(key)!r}")
            out[key] = item if type(item) in PLAIN_TYPES else _normalise(item)
        return out  # both writers below sort the keys
    if isinstance(value, Set):
        # Sets have no inherent order, so sort their canonical renderings.
        return sorted((_normalise(item) for item in value), key=_sort_key)
    if isinstance(value, Sequence):
        return [_normalise(item) for item in value]
    raise CanonicalEncodingError(f"cannot canonicalise {type(value)!r}")


def _sort_key(value: Any) -> str:
    """Stable ordering key for set members of mixed type."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def one_spelling(text: str) -> str:
    """``text`` with each accent joined to its letter (Unicode NFC).

    For a tag that has to find the same person, key or thing again however it was typed.
    Never for what is signed: a signature is for the exact text.
    """
    return unicodedata.normalize("NFC", text)


def utc(value: datetime) -> datetime:
    """Read an instant before comparing times or computing a duration."""
    try:
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise CanonicalEncodingError("time: naive datetimes are ambiguous: attach a timezone")
        return value.astimezone(UTC)
    except CanonicalEncodingError:
        raise
    except (ValueError, TypeError, OverflowError) as exc:
        raise CanonicalEncodingError("time: outside UTC range: use a valid instant") from exc


class UtcClock:
    """Adding minutes to local time is wrong when the clocks change. In UTC it is not.

    It equals the clock it was made from, so two parts can still be seen to share one."""

    def __init__(self, given: Callable[[], datetime]) -> None:
        self.given: Callable[[], datetime] = given.given if isinstance(given, UtcClock) else given

    def __call__(self) -> datetime:
        return utc(self.given())

    def __eq__(self, other: object) -> bool:
        return self.given is (other.given if isinstance(other, UtcClock) else other)

    __hash__ = None  # type: ignore[assignment]


def readable(text: str) -> str:
    """Keep a message from outside, with what no encoding can write spelt out."""
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def to_rfc3339(moment: datetime) -> str:
    """Render an instant with a UTC suffix."""
    return utc(moment).isoformat(timespec="microseconds").replace("+00:00", "Z")


def canonical_json(value: Any) -> str:
    """Return canonical JSON that can be written as UTF-8."""
    try:
        result = _sort_key(_normalise(value))
        result.encode("utf-8")
        return result
    except UnicodeError as exc:
        raise CanonicalEncodingError("text: broken character: use Unicode text") from exc
    except (ValueError, RecursionError) as exc:
        raise CanonicalEncodingError("value: too large or deep: use shorter input") from exc


def canonical_bytes(value: Any) -> bytes:
    """Return the canonical encoding of ``value`` as UTF-8 bytes."""
    return canonical_json(value).encode("utf-8")


def digest(value: Any) -> str:
    """Return the self-describing digest of ``value``'s canonical encoding."""
    return _DIGEST_PREFIX + hashlib.sha256(canonical_bytes(value)).hexdigest()


def digest_of_bytes(payload: bytes) -> str:
    """Return the self-describing digest of raw ``payload`` bytes."""
    return _DIGEST_PREFIX + hashlib.sha256(payload).hexdigest()


def short(value: str, length: int = 12) -> str:
    """Shorten a digest for human-readable logs and CLI output.

    Never use the result for comparison; it is display only.
    """
    body = value.removeprefix(_DIGEST_PREFIX)
    return body[:length]

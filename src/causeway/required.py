"""Explain a missing choice at the point of declaration."""

from __future__ import annotations

from enum import Enum
from typing import Any, Final

from .errors import ConfigurationError


class _Missing(Enum):
    WORD = "UNSET"

    def __bool__(self) -> bool:
        raise TypeError("test for a missing word with 'is UNSET'")

    def __repr__(self) -> str:
        return "UNSET"


# A constructor takes the declared type. Only omission supplies the sentinel.
UNSET: Final[Any] = _Missing.WORD


def missing(thing: str, sentence: str) -> ConfigurationError:
    """Name what needs a choice and how to write it."""
    return ConfigurationError(f"{thing}: {sentence}")

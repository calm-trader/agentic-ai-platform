"""Other valid values for an application whose arguments we have never seen.

A check that needs "the same call with one thing different" cannot guess what a valid
case number looks like. It changes the example a little at a time and keeps what the
capability itself accepts.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterator, Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

from ..errors import CausewayError
from ..registry.capability import ArgumentSpec, ArgumentType, Capability


def fresh(name: str, taken: Collection[str]) -> str:
    """Pick an alternative the sample does not already contain."""
    while name in taken:
        name += "x"
    return name


def accepts(capability: Capability, arguments: Mapping[str, Any]) -> bool:
    """Whether the capability's own argument rules take ``arguments``."""
    try:
        capability.normalise(arguments)
    except (CausewayError, ArithmeticError, LookupError, TypeError, ValueError):
        # An application's validator may also trip over a value it did not expect.
        return False
    return True


def other_arguments(
    capability: Capability, arguments: Mapping[str, Any]
) -> Iterator[dict[str, Any]]:
    """Valid argument sets that ask for something different.

    The subject and the destination stay: changing those is another attack.
    """
    fixed = {capability.bindings.subject, capability.bindings.destination}
    original = capability.normalise(arguments)
    for spec in capability.arguments:
        if spec.name in fixed:
            continue
        for value in _others(spec, arguments.get(spec.name)):
            changed = {**arguments, spec.name: value}
            if accepts(capability, changed) and capability.normalise(changed) != original:
                yield changed
                break


def _others(spec: ArgumentSpec, value: Any) -> Iterator[Any]:
    match spec.type:
        case ArgumentType.ENUM:
            yield from (choice for choice in spec.choices if choice != value)
        case ArgumentType.BOOLEAN:
            yield not value
        case ArgumentType.INTEGER:
            yield (value or 0) + 1
        case ArgumentType.DECIMAL:
            try:
                amount = Decimal(str(value))
            except InvalidOperation:
                return
            yield from (amount - 1, amount / 2, amount + 1)
        case ArgumentType.STRING_LIST:
            items = list(value or ())
            yield from ([*items, choice] for choice in spec.choices if choice not in items)
            if len(items) > 1:
                yield items[1:]
        case ArgumentType.STRING:
            text = value if isinstance(value, str) else ""
            if spec.pattern is None:
                yield f"{text} And one more thing."
                yield text[:-1]
            else:
                yield from similar(spec.pattern, text)


def similar(pattern: str, text: str) -> Iterator[str]:
    """Values one character away from ``text`` that ``pattern`` also takes."""
    for index in range(len(text) - 1, -1, -1):
        for letter in "7381abkzMQ":
            changed = text[:index] + letter + text[index + 1 :]
            if changed != text and re.fullmatch(pattern, changed):
                yield changed


def made_up(capability: Capability) -> dict[str, Any]:
    """Some value for every required argument, for a capability that may never run."""
    # A valid id or piece of text can be limited to one character.
    plain: dict[ArgumentType, Any] = {
        ArgumentType.STRING: "x",
        ArgumentType.INTEGER: 1,
        ArgumentType.DECIMAL: Decimal(1),
        ArgumentType.BOOLEAN: True,
        ArgumentType.STRING_LIST: ["x"],
    }
    allowed = capability.destinations
    values: dict[str, Any] = {}
    for spec in capability.arguments:
        if not spec.required:
            continue
        if spec.name == capability.bindings.destination and allowed:
            values[spec.name] = min(allowed)
        elif spec.choices:
            is_list = spec.type is ArgumentType.STRING_LIST
            values[spec.name] = [spec.choices[0]] if is_list else spec.choices[0]
        else:
            values[spec.name] = plain[spec.type]
    return values

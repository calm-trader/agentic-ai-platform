"""Purpose of use, as a closed list with one legal move: narrowing.

"Why are you using this data?" decides what is allowed in every regulated
industry. So a purpose is a registered value, not free text, and a run may only
move from a purpose to one declared underneath it. Siblings are not narrower: in
healthcare, treatment does not narrow to payment.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from ..errors import ConfigurationError


@dataclass(frozen=True, slots=True)
class Purpose:
    """One registered reason for using data or acting."""

    id: str
    title: str
    parent: str | None = None
    basis: str = ""
    """The legal or business basis, as text for a reviewer. Whether that basis
    actually holds for this person today is a fact, not a property of the purpose."""


class PurposeRegistry:
    """The purposes a deployment recognises, and how they nest."""

    def __init__(self, purposes: Iterable[Purpose] = ()) -> None:
        self._purposes: dict[str, Purpose] = {}
        for purpose in purposes:
            if purpose.id in self._purposes:
                raise ConfigurationError(f"purpose {purpose.id!r} is declared twice")
            self._purposes[purpose.id] = purpose
        for purpose in self._purposes.values():
            self._lineage(purpose.id)

    def require(self, purpose_id: str) -> Purpose:
        """Look a purpose up, refusing one nobody registered."""
        try:
            return self._purposes[purpose_id]
        except KeyError:
            choices = ", ".join(self._purposes)
            advice = f"choose one of {choices}" if choices else "register a purpose first"
            raise ConfigurationError(f"unknown purpose {purpose_id!r}: {advice}") from None

    def all(self) -> tuple[Purpose, ...]:
        """Every registered purpose, in declaration order."""
        return tuple(self._purposes.values())

    def extended(self, purposes: Iterable[Purpose]) -> PurposeRegistry:
        """This registry plus an application's own, narrower purposes.

        Each must sit under one that exists. A new top-level purpose would be a purpose
        the profile's rules never considered.
        """
        added = tuple(purposes)
        for purpose in added:
            if purpose.parent is None:
                raise ConfigurationError(f"purpose {purpose.id!r} needs a parent in the profile")
        return PurposeRegistry((*self.all(), *added))

    def may_narrow(self, held: str, wanted: str) -> bool:
        """Whether ``wanted`` is ``held`` itself or sits underneath it."""
        self.require(held)
        return held in self._lineage(wanted)

    def _lineage(self, purpose_id: str) -> tuple[str, ...]:
        """``purpose_id`` and its ancestors. Rejects cycles and missing parents."""
        chain: list[str] = []
        current: str | None = purpose_id
        while current is not None:
            if current in chain:
                raise ConfigurationError(f"purpose {purpose_id!r} is its own ancestor")
            chain.append(current)
            current = self.require(current).parent
        return tuple(chain)

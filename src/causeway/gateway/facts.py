"""Asking systems of record, and refusing answers that do not fit the question."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from ..contracts.action import ActionIntent
from ..contracts.facts import Fact, FactCondition, FactProvider, FactRequest
from ..errors import ConfigurationError, FactUnavailable
from ..policy.engine import fact_request


class FactDirectory:
    """Routes each fact name to the one provider that owns it."""

    def __init__(self, providers: Iterable[FactProvider] = ()) -> None:
        self._by_name: dict[str, FactProvider] = {}
        for provider in providers:
            for name in provider.names:
                if name in self._by_name:
                    raise ConfigurationError(f"two providers answer fact {name!r}")
                self._by_name[name] = provider

    def names(self) -> frozenset[str]:
        """Every fact some provider can answer."""
        return frozenset(self._by_name)

    def gather(
        self,
        conditions: Iterable[FactCondition],
        intent: ActionIntent,
        *,
        fields: frozenset[str],
        now: datetime,
    ) -> dict[str, Fact]:
        """Fetch what the conditions need, for an action that may release ``fields``.

        A provider with no record leaves the fact out, and policy then denies. A
        provider that fails raises ``FactUnavailable``, which also denies but tells
        the caller that trying later may help.
        """
        found: dict[str, Fact] = {}
        for name in sorted({condition.name for condition in conditions}):
            provider = self._by_name.get(name)
            if provider is None:
                raise FactUnavailable(f"no provider answers fact {name!r}")
            request = fact_request(name, intent, fields=fields, now=now)
            fact, fault = None, ""
            try:
                fact = provider.fetch(request)
            except Exception as exc:
                fault = type(exc).__name__
            if fault:
                # Not chained: a system of record often quotes the record in its error.
                raise FactUnavailable(f"fact {name!r} could not be read ({fault})")
            if fact is not None:
                found[name] = fact
        return found


def answer(request: FactRequest, *, holds: bool, source: str, ref: str) -> Fact:
    """Build a well-formed answer to ``request``. A helper for provider authors."""
    return Fact(
        name=request.name,
        holds=holds,
        source=source,
        ref=ref,
        observed_at=request.at,
        request_digest=request.digest,
    )

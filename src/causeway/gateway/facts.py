"""Asking systems of record, and refusing answers that do not fit the question."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime

from .. import strict
from ..contracts.action import ActionIntent
from ..contracts.facts import Fact, FactCondition, FactProvider, FactRequest
from ..errors import ConfigurationError, FactUnavailable
from ..policy.engine import fact_request, selected
from ..policy.grounds import Conditional, exceptions


class FactDirectory:
    """Routes each fact name to the one provider that owns it."""

    def __init__(self, providers: Iterable[FactProvider] = ()) -> None:
        self._by_name: dict[str, FactProvider] = {}
        self._general: set[str] = set()
        self._covers_amount: set[str] = set()
        for provider in providers:
            strict.sync(getattr(provider, "fetch", None), "provider.fetch")
            names = provider.names
            for field, known in (
                ("general", self._general), ("covers_amount", self._covers_amount)
            ):
                stated: object = getattr(provider, field, frozenset())
                if not isinstance(stated, frozenset) or not stated <= names:
                    raise ConfigurationError(
                        f"provider {field}: invalid names: list only facts this provider answers "
                        "in a frozenset"
                    )
                known.update(stated)
            for name in names:
                if name in self._by_name:
                    raise ConfigurationError(f"two providers answer fact {name!r}")
                self._by_name[name] = provider

    def general_facts(self, profile: frozenset[str]) -> frozenset[str]:
        """Facts that say nothing about the case at hand, so they ground no effect."""
        return profile | self._general

    def covers_amount(self) -> frozenset[str]:
        """Facts whose provider checks the amount it is asked about."""
        return frozenset(self._covers_amount)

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
        parent_resource: str | None = None,
    ) -> dict[str, Fact]:
        """Fetch what the conditions need, for an action that may release ``fields``.

        A provider with no record leaves the fact out, and policy then denies. A
        provider that fails raises ``FactUnavailable``, which also denies but tells
        the caller that trying later may help.
        """
        found: dict[str, Fact] = {}
        needed = tuple(conditions)
        first = {c.name for c in exceptions(needed)}
        for name in sorted(first):
            self._fetch(name, intent, fields, now, found, parent_resource, optional=True)
        for condition in selected(needed, found, intent, fields, now):
            if condition.name not in first:
                self._fetch(condition.name, intent, fields, now, found, parent_resource,
                            optional=isinstance(condition, Conditional))
                first.add(condition.name)
        return found

    def _fetch(
        self, name: str, intent: ActionIntent, fields: frozenset[str], now: datetime,
        found: dict[str, Fact], parent_resource: str | None = None, *, optional: bool,
    ) -> None:
        provider = self._by_name.get(name)
        if provider is None and optional:
            return
        if provider is None:
            raise FactUnavailable(f"no provider answers fact {name!r}")
        request = fact_request(name, intent, fields=fields, now=now,
                               parent_resource=parent_resource)
        fact, fault = None, ""
        try:
            fact = provider.fetch(request)
            if fact is not None:
                strict.record(fact, Fact, "provider")
                found[name] = replace(
                    fact, observed_at=strict.moment(fact.observed_at, "fact.observed_at"),
                    expires_at=strict.optional(strict.moment)(fact.expires_at, "fact.expires_at"),
                )
        except Exception as exc:
            fault = type(exc).__name__
        if fault:
            # Not chained: a system of record often quotes the record in its error.
            raise FactUnavailable(f"fact {name!r}: could not be read ({fault}): return a Fact")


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

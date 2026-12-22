"""Where each check keeps its attacks.

A check is a function that gets one :class:`~.bench.Case` and returns a sentence about
what it tried. It raises ``Failed`` when the control did not hold and ``NotApplicable``
when the application has nothing for it to act on. The runner has made the ordinary call
work before any check starts, so refusing everything cannot pass.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final, Literal

from ..contracts.labels import DataLabel, Fallback
from ..policy.pack import Rule, RuleEffect
from .bench import Case
from .catalogue import CHECKS

Scope = Literal["capability", "app", "prohibited"]
"""``capability``: once per capability with a sample. ``app``: once, on the first of them.
``prohibited``: once per capability that no agent may run."""

Attack = Callable[[Case], str]

ATTACKS: Final[dict[str, list[tuple[Scope, Attack]]]] = {}
"""Check id to its attacks."""


def check(check_id: str, scope: Scope = "capability") -> Callable[[Attack], Attack]:
    """Register an attack under a check id from the catalogue."""
    if check_id not in CHECKS:
        raise KeyError(f"{check_id} is not in the catalogue")

    def add(attack: Attack) -> Attack:
        ATTACKS.setdefault(check_id, []).append((scope, attack))
        return attack

    return add


def demand(case: Case, **demands: object) -> Rule:
    """A rule that adds ``demands`` to the capability under test."""
    return Rule(
        id="conformance-demand",
        effect=RuleEffect.REQUIRE,
        capabilities=frozenset({case.capability.id}),
        **demands,  # type: ignore[arg-type]
    )


def prohibition(case: Case) -> Rule:
    """A rule that forbids the capability under test, for a reason nobody may be told."""
    return Rule(
        id="conformance-prohibition",
        effect=RuleEffect.DENY,
        capabilities=frozenset({case.capability.id}),
        reason_code="conformance_secret_reason",
    )


def token_labels(case: Case) -> list[DataLabel]:
    """The application's labels whose values travel as tokens."""
    return [
        label
        for label in case.spec.profile.labels.all()
        if label.storable and label.fallback is Fallback.TOKEN
    ]

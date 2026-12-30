"""Reads that policy asks for an idempotency key, which a read never has.

The guard gives a read no key. Answering a repeated read from memory would return what
consent no longer allows. So a read under this duty is refused every time, and that is
better found before the app starts than by its first user.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence

from ..contracts.identity import DataClass
from ..contracts.labels import LabelScheme
from ..contracts.policy import Obligation
from ..contracts.risk import RiskTier
from ..protect import accepted_labels, is_prose
from ..registry.capability import Capability, OutputSpec
from . import people
from .pack import PolicyPack, Rule, RuleEffect

_KEY = Obligation.REQUIRE_IDEMPOTENCY_KEY


def _outputs(cap: Capability) -> tuple[OutputSpec, ...]:
    """A required selection cannot release a column outside its menu."""
    if cap.risk_tier is RiskTier.R1_INTERNAL_READ:
        for arg in cap.arguments:
            if arg.name == cap.bindings.fields and arg.required:
                return tuple(out for out in cap.outputs if out.name in arg.choices)
    return cap.outputs


def _labels(capability: Capability, scheme: LabelScheme | None = None) -> frozenset[str]:
    """Every label a call can bring: its own, and with a text of its own any the run has read."""
    if scheme and capability.risk_tier.has_side_effect and any(map(is_prose, capability.arguments)):
        return scheme.ids()
    return capability.labels.union(
        (output.label for output in _outputs(capability) if output.label),
        *(argument.accepts_labels for argument in capability.arguments),
    )


def protected_public_read(cap: Capability, scheme: LabelScheme) -> bool:
    """R0 is for public data, even if a caller can select just one column."""
    return cap.risk_tier is RiskTier.R0_INFORMATIONAL and (
        scheme.data_class(_labels(cap, scheme) & scheme.ids()) is not DataClass.PUBLIC
    )


def fixed_labels(cap: Capability) -> frozenset[str]:
    """The call always includes these labels, even before any prior read."""
    labels = {out.label for out in _outputs(cap)}
    if cap.bindings.fields is not None and (len(labels) != 1 or cap.risk_tier.has_side_effect):
        return cap.labels
    return cap.labels.union(label for label in labels if label)


def grant_labels(
    allow: Rule, rule: Rule, stops: list[Rule], possible: frozenset[str], fixed: frozenset[str],
) -> frozenset[str] | None:
    """Labels a grant can see. None means it cannot cover even one request."""
    def blocked(label: str = "") -> bool:
        # For this label a caller needs a surviving role on each side.
        # They can hold both. No need to enumerate pairs of roles.
        denied: set[str] = set()
        for stop in stops:
            if stop.labels and stop.labels.isdisjoint(fixed) and label not in stop.labels:
                continue
            if not stop.principal_roles:
                return True
            denied.update(stop.principal_roles)
        return any(
            roles and roles <= denied
            for roles in (allow.principal_roles, rule.principal_roles)
        )

    if blocked():
        return None
    seen = frozenset(label for label in possible if not blocked(label))
    if not allow.labels:
        return seen
    seen &= allow.labels
    return seen if seen and fixed <= allow.labels else None


def reachable(
    cap: Capability, rules: list[Rule], labels: LabelScheme, lines: dict[str, frozenset[str]],
    about: Capability | None,
) -> Iterator[tuple[Rule, frozenset[str]]]:
    """A demand needs a possible grant for the same call. Roles may be held together."""
    possible = _labels(cap, labels)
    outputs = frozenset(out.label for out in _outputs(cap) if out.label)
    if cap.destinations is not None and not cap.compiled:
        # Egress refuses a run carrying any other label before policy asks for facts.
        possible = accepted_labels(cap) | outputs
    fixed = fixed_labels(cap)
    denials = [r for r in rules
               if r.effect is RuleEffect.DENY and people.any_amount(r, about or cap)]
    demands = [r for r in rules if r.effect is RuleEffect.REQUIRE]
    for allow in rules:
        if allow.effect is not RuleEffect.ALLOW:
            continue
        for purpose in allow.purposes or lines or ("",):
            line = lines.get(purpose, frozenset({purpose}))
            stops = [r for r in denials if not r.purposes or r.purposes & line]
            for rule in (allow, *demands):
                if rule.purposes and line.isdisjoint(rule.purposes):
                    continue

                grant = grant_labels(allow, rule, stops, possible, fixed)
                if grant is not None and (not rule.labels or rule.labels & grant):
                    yield rule, grant


def reads_asked_for_a_key(
    capabilities: Iterable[Capability], packs: Sequence[PolicyPack], scheme: LabelScheme,
    lines: dict[str, frozenset[str]] | None = None,
) -> Iterator[tuple[str, str]]:
    """Each read that can never pass, with what to change."""
    for capability in capabilities:
        tier = capability.risk_tier
        if tier.has_side_effect:
            continue
        if any(capability.id in pack.hard_deny_capabilities for pack in packs):
            continue
        rules = [r for p in packs for r in p.rules if people.reaches(r, capability)]
        paths = list(reachable(capability, rules, scheme, lines or {}, None))
        if not paths:
            continue
        labels = frozenset().union(*(seen for _, seen in paths))
        for pack in packs:
            if _KEY in pack.posture_for(tier).obligations:
                yield capability.id, f"take it out of the {tier.label} tier in pack {pack.name!r}"
            for rule in pack.rules:
                if _KEY in rule.obligations and any(r is rule for r, _ in paths):
                    yield (
                        capability.id,
                        f"limit rule {rule.id!r} in pack {pack.name!r} to writes, "
                        "with risk_tier_at_least 2 or by naming capabilities",
                    )
        for label in sorted(labels & scheme.ids()):
            if _KEY in scheme.obligations(frozenset({label})):
                yield capability.id, f"take it off label {label!r}"

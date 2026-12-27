"""Find ways an effect could start without a person or a fact."""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import product

from ..contracts.action import ActionIntent
from ..contracts.facts import FactCondition
from ..contracts.labels import LabelScheme
from ..contracts.purpose import PurposeRegistry
from ..contracts.risk import RiskTier, Touches
from ..protect import accepted_labels
from ..registry.capability import Capability
from .pack import ASKS, PolicyPack, Rule, RuleEffect, RuleQuery
from .people import any_amount, built_in_reasons, minimum_amount, reaches
from .reviews import _labels


def _needs_ground(cap: Capability) -> bool:
    return cap.risk_tier.has_side_effect and not cap.compiled


def problem(
    capability: Capability, allow: Rule,
    conditions: Iterable[FactCondition], general: frozenset[str], covers_amount: frozenset[str],
    *, intent: ActionIntent | None = None,
) -> str | None:
    """What an effect without a person still needs, at start and at each call."""
    if not _needs_ground(capability):
        return None
    bindings = capability.bindings
    if (bindings.subject is None and bindings.resource is None) or (
        intent is not None and not (intent.subject or intent.resource)
    ):
        return (
            f"{capability.id}: no subject or resource: bind the argument that names the record: "
            "bindings=ArgumentBindings(resource='case_id'), or ask a person"
        )
    # A conditional demand counts only if either answer grounds the effect.
    specific = {
        item.name for item in conditions
        if not isinstance(item, Conditional) or (
            item.unless.name not in general
            and (Touches.MONEY not in capability.touches or item.unless.name in covers_amount)
        )
    } - general
    if Touches.MONEY in capability.touches:
        if not specific & covers_amount:
            return (
                f"{capability.id} pays without a person, so name a fact whose provider "
                "lists it in covers_amount"
            )
    elif not specific:
        return (
            f"{capability.id} can change something on the agent's word alone under rule "
            f"{allow.id!r}: name a fact your records can answer "
            '("facts": [{"name": ...}]) or ask a person '
            '("obligations": ["require_human_approval"])'
        )
    return None


def purpose_lines(purposes: PurposeRegistry) -> dict[str, frozenset[str]]:
    """Each purpose and its ancestors, for both start and run time."""
    names = [purpose.id for purpose in purposes.all()]
    return {
        name: frozenset(above for above in names if purposes.may_narrow(above, name))
        for name in names
    }


def _reachable(
    cap: Capability, rules: list[Rule], labels: LabelScheme, lines: dict[str, frozenset[str]],
    about: Capability | None,
) -> Iterator[Rule]:
    """A demand needs a possible grant for the same call. Roles may be held together."""
    possible = _labels(cap, labels)
    outputs = frozenset(out.label for out in cap.outputs if out.label)
    if cap.destinations is not None and not cap.compiled:
        # Egress refuses a run carrying any other label before policy asks for facts.
        possible = accepted_labels(cap) | outputs
    fixed = cap.labels if cap.bindings.fields else cap.labels | outputs
    for allow in rules:
        if allow.effect is not RuleEffect.ALLOW:
            continue
        if allow.labels and (not fixed <= allow.labels or not possible & allow.labels):
            continue
        seen = possible & allow.labels if allow.labels else possible
        for purpose in allow.purposes or lines:
            line = lines.get(purpose, frozenset({purpose}))
            if any(
                r.effect is RuleEffect.DENY and not r.principal_roles
                and any_amount(r, about or cap)
                and (not r.purposes or r.purposes & line) and (not r.labels or r.labels & fixed)
                for r in rules
            ):
                continue
            yield allow
            for rule in rules:
                if rule.effect is not RuleEffect.REQUIRE or not rule.facts:
                    continue
                if rule.purposes and not rule.purposes & line:
                    continue
                if rule.labels and not rule.labels & seen:
                    continue
                yield rule


@dataclass(frozen=True, slots=True, kw_only=True)
class Conditional(FactCondition):
    """Keep each rule's exception with its demand until the record answers."""

    unless: FactCondition


def demands(
    rules: Iterable[Rule], *, emergency: bool = False,
) -> tuple[tuple[FactCondition, ...], frozenset[str]]:
    """Combine unconditional demands at the tightest age. Waive only a rule's own facts."""
    ages: dict[str, list[timedelta]] = {}
    pending: list[Conditional] = []
    skipped: set[str] = set()
    for rule in rules:
        for fact in rule.facts:
            if emergency and fact.name in rule.waivable_facts:
                skipped.add(fact.name)
            elif rule.unless:
                pending.append(Conditional(fact.name, fact.max_age, unless=rule.unless))
            else:
                known = ages.setdefault(fact.name, [])
                if fact.max_age is not None:
                    known.append(fact.max_age)
    fixed = tuple(FactCondition(name, min(ages[name], default=None)) for name in sorted(ages))
    needed = (*fixed, *pending)
    return needed, frozenset(skipped - {f.name for f in needed})


def exceptions(conditions: Iterable[FactCondition]) -> tuple[FactCondition, ...]:
    return tuple(dict.fromkeys(c.unless for c in conditions if isinstance(c, Conditional)))


def reachable_facts(
    capabilities: Iterable[Capability], packs: Iterable[PolicyPack],
    labels: LabelScheme, purposes: PurposeRegistry, supplied: frozenset[str],
    *, cited: dict[str, Capability] | None = None,
) -> tuple[frozenset[str], dict[str, str]]:
    """All reachable questions, and the missing providers that prevent a start."""
    lines = purpose_lines(purposes)
    sources = tuple(packs)
    wanted: set[str] = set()
    missing: dict[str, str] = {}
    for cap in capabilities:
        if cap.risk_tier is RiskTier.R5_PROHIBITED or any(
            cap.id in pack.hard_deny_capabilities for pack in sources
        ):
            continue
        about = (cited or {}).get(cap.id)
        rules = [r for p in sources for r in p.rules if reaches(r, cap, about=about)]
        for rule in _reachable(cap, rules, labels, lines, about):
            wanted.update(f.name for f in rule.questions)
            if rule.unless and rule.unless.name in supplied:
                continue
            absent = sorted({f.name for f in rule.facts} - supplied)
            if absent:
                choice = f" or for {rule.unless.name!r}" if rule.unless else ""
                missing[rule.id] = (
                    f"rule {rule.id!r}: no provider answers {', '.join(absent)}: "
                    f"register a fact provider for {', '.join(absent)}{choice} in fact_providers"
                )
    return frozenset(wanted), missing


def _queries(
    cap: Capability, allow: Rule, lines: dict[str, frozenset[str]],
) -> Iterator[RuleQuery]:
    """Try the least a call can carry and still match this allow.

    More roles, more labels and a higher amount can add demands. A second allow
    with a label limit can also fall away, so only rely on it when its limit
    covers every label the first one permits.
    """
    fixed = cap.labels
    if cap.bindings.fields is None:
        fixed |= frozenset(out.label for out in cap.outputs if out.label)
    if allow.labels and not fixed <= allow.labels:
        return
    labels = [fixed] if fixed or not allow.labels else [frozenset({i}) for i in allow.labels]
    for role, purpose, seen in product(
        allow.principal_roles or ("",), allow.purposes or lines or ("",), labels
    ):
        yield RuleQuery(
            capability=cap.id, domain=cap.domain, risk_tier=cap.risk_tier, touches=cap.touches,
            roles=frozenset({role}) if role else frozenset(),
            purpose=purpose, purpose_line=lines.get(purpose, frozenset({purpose})),
            labels=seen, amount=minimum_amount(cap),
        )


def blocked_statements(
    capabilities: Iterable[Capability], pack: PolicyPack, purposes: PurposeRegistry,
) -> Iterator[str]:
    """Report a contradiction only if every grant rules out returning the words."""
    lines = purpose_lines(purposes)
    for cap in capabilities:
        if not cap.compiled:
            continue
        rules = [r for r in pack.rules if reaches(r, cap)]
        blocked = [r for r in rules if r.permitted_fields is not None
                   and "text" not in r.permitted_fields]
        if not blocked:
            continue
        paths = [query for rule in rules if rule.effect is RuleEffect.ALLOW
                 for query in _queries(cap, rule, lines)]
        if paths and all(any(rule.matches(query) for rule in blocked) for query in paths):
            yield (
                f"{cap.id}: policy excludes the reply on every path: "
                "permit 'text' in permitted_fields or narrow the statement to a permitted purpose"
            )


def _gap(
    cap: Capability, allow: Rule, rules: list[Rule], labels: LabelScheme,
    general: frozenset[str], covers_amount: frozenset[str], lines: dict[str, frozenset[str]],
) -> str | None:
    for query in _queries(cap, allow, lines):
        matched = [
            rule for rule in rules
            if rule.matches(query) and (
                rule.effect is not RuleEffect.ALLOW or not rule.labels
                or (allow.labels and allow.labels <= rule.labels)
            )
        ]
        if any(r.effect is RuleEffect.DENY or r.obligations & ASKS for r in matched):
            continue
        if labels.obligations(query.labels & labels.ids()) & ASKS:
            continue
        conditions, _ = demands(matched)
        if missing := problem(cap, allow, conditions, general, covers_amount):
            return missing
    return None


def ungrounded(
    capabilities: Iterable[Capability],
    packs: Iterable[PolicyPack],
    labels: LabelScheme,
    *,
    general: frozenset[str],
    covers_amount: frozenset[str] = frozenset(),
    purposes: PurposeRegistry | None = None,
) -> list[str]:
    """Explain which effects could be allowed on the agent's word alone.

    ``general`` and ``covers_amount`` come from the fact directory, and the engine gets the
    same two. Without ``covers_amount`` no fact can vouch for a payment.
    Without the registry we can only count demands on the exact purpose or on all purposes.
    """
    return _ungrounded_at(
        datetime.now(UTC), capabilities, packs, labels,
        general=general, covers_amount=covers_amount, purposes=purposes,
    )


def _ungrounded_at(
    now: datetime,
    capabilities: Iterable[Capability],
    packs: Iterable[PolicyPack],
    labels: LabelScheme,
    *,
    general: frozenset[str],
    covers_amount: frozenset[str],
    purposes: PurposeRegistry | None,
) -> list[str]:
    """At start, waivers must use the same clock as the decision."""
    lines = purpose_lines(purposes) if purposes is not None else {}
    sources = tuple(packs)
    problems = []
    for cap in capabilities:
        if not _needs_ground(cap):
            continue
        if cap.risk_tier is RiskTier.R5_PROHIBITED or any(
            cap.id in pack.hard_deny_capabilities for pack in sources
        ):
            continue
        if built_in_reasons(cap, labels, sources, now=now):
            continue
        rules = [r for p in sources for r in p.rules if reaches(r, cap)]
        for allow in rules:
            if allow.effect is not RuleEffect.ALLOW:
                continue
            if missing := _gap(cap, allow, rules, labels, general, covers_amount, lines):
                problems.append(missing)
    return problems

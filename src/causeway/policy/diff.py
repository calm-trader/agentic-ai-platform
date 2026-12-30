"""What changed between two versions of a pack, and in which direction.

A reviewer should not have to work out from two JSON files whether a change lets
more through. ``diff`` labels every change:

* **widening**: some action could now be allowed, or need less, than before, or a caller
  could learn why it was refused where that was private;
* **tightening**: some action could now be refused, or need more;
* **neutral**: no decision changes.

It is deliberately one-sided. When it cannot tell, it says widening. So "no
widening" can be trusted, and "widening" means a person must look. The test suite
checks the first half against thousands of generated packs and requests.

``diff`` compares two packs. Only the gate compares the order across several. A change
to labels, purposes, retention lengths or a capability's registration can also change a
decision and is not shown here.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass, fields
from datetime import timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from ..contracts.risk import RiskTier
from .pack import FLOORS, PolicyPack, Rule, RuleEffect, Thresholds, rule_document

if TYPE_CHECKING:
    from ..profiles import Profile


class ChangeKind(StrEnum):
    """Which way a change moves access."""

    WIDENING = "widening"
    TIGHTENING = "tightening"
    NEUTRAL = "neutral"


@dataclass(frozen=True, slots=True)
class PolicyChange:
    """One difference between two packs."""

    kind: ChangeKind
    path: str
    """Where, such as ``rules[wire-approval].facts``."""
    before: Any
    after: Any
    why: str


_W, _T, _N = ChangeKind.WIDENING, ChangeKind.TIGHTENING, ChangeKind.NEUTRAL

_CONDITION_SETS = ("capabilities", "principal_roles", "purposes", "domains", "labels", "touches")
_CONDITIONS = (*_CONDITION_SETS, "amount_over", "risk_tier_at_least")
_TEXT = ("reason_code", "description", "source")

Changes = Iterator[PolicyChange]


def widens(changes: Collection[PolicyChange]) -> bool:
    """Whether any change could let more through."""
    return any(change.kind is _W for change in changes)


def diff(
    old: PolicyPack, new: PolicyPack, *, profile: Profile | None = None
) -> tuple[PolicyChange, ...]:
    """Every change from ``old`` to ``new``, widening ones first.

    This assumes the old policy passes ``ungrounded`` for the capabilities in use.
    Adding a required fact tightens a policy but can let a bare allow start for
    the first time. Supply the shared profile to compare retention periods.
    Without it, a change that may shorten retention needs a review.
    """
    found = [
        *_identity(old, new),
        *_postures(old, new),
        *_thresholds(old.thresholds, new.thresholds),
        *_rules(old, new, profile),
    ]
    order = {_W: 0, _T: 1, _N: 2}
    return tuple(sorted(found, key=lambda change: order[change.kind]))


def _identity(old: PolicyPack, new: PolicyPack) -> Changes:
    for name in ("name", "version", "description"):
        before, after = getattr(old, name), getattr(new, name)
        if before != after:
            yield PolicyChange(_N, name, before, after, "identifies the pack, decides nothing")
    previous = {item.id: item for item in old.no_person}
    current = {item.id: item for item in new.no_person}
    for key in sorted(previous.keys() | current.keys()):
        was, now = previous.get(key), current.get(key)
        if was == now:
            continue
        if now is None:
            kind, why = _T, "the waiver is gone"
        elif was is None or was.capability != now.capability or was.until < now.until:
            kind, why = _W, f"{now.capability} may run without a person through {now.until}"
        elif was.until > now.until:
            kind, why = _T, "the waiver ends sooner"
        else:
            kind, why = _N, "the owner or reason changed"
        yield PolicyChange(
            kind, f"no_person[{key}]", was and was.to_document(), now and now.to_document(), why
        )
    if old.parts != new.parts:
        yield PolicyChange(
            _N, "parts", [p.artifact_digest for p in old.parts],
            [p.artifact_digest for p in new.parts],
            "the source packs changed, their combined rules are compared separately",
        )
    if old.kind is not new.kind:
        yield PolicyChange(
            _W, "kind", old.kind, new.kind, "packs of different kinds cannot be compared"
        )
    yield from _members(
        "owns_domains",
        old.owns_domains,
        new.owns_domains,
        added=(_W, "the pack may now allow in this domain"),
        removed=(_T, "this pack allows nothing in this domain any more"),
    )
    yield from _members(
        "hard_deny_capabilities",
        old.hard_deny_capabilities,
        new.hard_deny_capabilities,
        added=(_T, "now prohibited for agents"),
        removed=(_W, "no longer prohibited for agents"),
    )


def _postures(old: PolicyPack, new: PolicyPack) -> Changes:
    """Compare what each tier really carries, including what it inherits."""
    for tier in RiskTier:
        was, now = old.posture_for(tier), new.posture_for(tier)
        path = f"tier_posture[{int(tier)}]"
        yield from _members(
            f"{path}.obligations",
            was.obligations,
            now.obligations,
            added=(_T, f"{tier.label} now demands this"),
            removed=(_W, f"{tier.label} no longer demands this"),
        )
        for name in ("min_auth_strength", "requires_attested_workload"):
            before, after = getattr(was, name), getattr(now, name)
            if before != after:
                kind = _T if after > before else _W
                yield PolicyChange(kind, f"{path}.{name}", before, after, f"for all {tier.label}")
        if was.review_queue != now.review_queue:
            yield PolicyChange(
                _N,
                f"{path}.review_queue",
                was.review_queue,
                now.review_queue,
                "queue advice only. The capability sets the approval queue",
            )


def _thresholds(old: Thresholds | None, new: Thresholds | None) -> Changes:
    if old is None or new is None:
        return  # a domain pack has none, and a change of kind is reported already
    for item in fields(Thresholds):
        before, after = getattr(old, item.name), getattr(new, item.name)
        if before != after:
            stricter = (after > before) == (item.name in FLOORS)
            yield PolicyChange(
                _T if stricter else _W,
                f"thresholds.{item.name}",
                before,
                after,
                "stricter" if stricter else "looser",
            )


def _rules(old: PolicyPack, new: PolicyPack, profile: Profile | None) -> Changes:
    before = {rule.id: rule for rule in old.rules}
    after = {rule.id: rule for rule in new.rules}
    for rule_id in sorted(before.keys() | after.keys()):
        was, now = before.get(rule_id), after.get(rule_id)
        path = f"rules[{rule_id}]"
        if was is None and now is not None:
            yield _added(now, path)
        elif was is not None and now is None:
            yield _removed(was, path)
        elif was is not None and now is not None and was != now:
            yield from _changed(was, now, path)
        if now is not None and was != now:
            yield from _retention(was, now, path, profile)
    if [i for i in before if i in after] != [i for i in after if i in before]:
        yield PolicyChange(
            _N, "rules", None, None, "the order changed; it only picks which denial is reported"
        )
    yield from _overheard(old, new)


def _grows(old: Rule, new: Rule) -> bool:
    return any(
        _reach(name, getattr(old, name), getattr(new, name))[0]
        for name in _CONDITIONS
        if getattr(old, name) != getattr(new, name)
    )


def _retention(old: Rule | None, new: Rule, path: str, profile: Profile | None) -> Changes:
    """A named class replaces the default, even when that default was longer.

    Other matching classes can only raise the maximum. A wider rule may also
    reach actions that used the default, so check both previous periods.
    """
    was, now = old and old.retention_class, new.retention_class
    grows = old is None or _grows(old, new)
    if was == now and (now is None or not grows):
        return
    path += ".retention_class"
    if now is None:
        yield PolicyChange(_W, path, was, now, "the duty to keep a record is gone")
        return
    days = profile.retention_days if profile else {}
    prior = {was} if was else set()
    if profile and (grows or not was):
        prior.add(profile.default_retention)
    if now not in days or not prior <= days.keys():
        yield PolicyChange(_W, path, was, now, "cannot compare periods without the schedule")
        return

    def period(name: str) -> float:
        value = days[name]
        return float("inf") if value is None else value

    before, after = max(map(period, prior)), period(now)
    if after < before:
        yield PolicyChange(_W, path, was, now, "may be kept for less time")
    elif was != now:
        yield PolicyChange(_T, path, was, now, "kept at least as long")


def _overheard(old: PolicyPack, new: PolicyPack) -> Changes:
    """Deny rules that tell their reason, and now answer where a private one did.

    The first deny rule that matches is the one a caller hears about. So the order, a new
    rule in front and a wider rule in front can each end a silence. A new fact
    can also come first when sorted by name.
    """
    for rule, silent in overheard(old.rules, new.rules):
        yield PolicyChange(_W, f"rules[{rule}]", None, ", ".join(silent), TELLS)


TELLS = "tells its reason, and now comes before a rule that keeps its own private"


def overheard(old: Sequence[Rule], new: Sequence[Rule]) -> Iterator[tuple[str, list[str]]]:
    """Each rule that tells, with the private ones it now answers for. The rules may come
    from several packs, in the order in which the engine reads them."""
    yield from _fact_reasons(old, new)
    was = {r.id: (n, r) for n, r in enumerate(old) if r.effect is RuleEffect.DENY}
    now = [r for r in new if r.effect is RuleEffect.DENY]
    for place, rule in enumerate(now):
        if not rule.disclose_reason:
            continue
        silent = [r.id for r in now[place + 1 :] if not r.disclose_reason and r.id in was]
        silent = [name for name in silent if not was[name][1].disclose_reason]
        latest = {r.id: r for r in now}
        silent = [n for n in silent if _meet(rule, was[n][1]) or _meet(rule, latest[n])]
        if rule.id in was:
            stood, before = was[rule.id]
            if before.disclose_reason and not _grows(before, rule):
                silent = [name for name in silent if was[name][0] < stood]
        if silent:
            yield rule.id, silent


def _fact_reasons(old: Sequence[Rule], new: Sequence[Rule]) -> Iterator[tuple[str, list[str]]]:
    """A deny comes before any fact. Equal names share the stricter privacy rule."""
    previous = {r.id: r for r in old}
    private = [r for r in old if r.facts and not r.disclose_reason]
    for rule in new:
        if not rule.disclose_reason:
            continue
        was = previous.get(rule.id)
        if (was and was.disclose_reason and was.effect == rule.effect and not _grows(was, rule)
                and was.facts == rule.facts and was.unless == rule.unless
                and was.waivable_facts == rule.waivable_facts):
            continue
        silent = [
            r.id for r in private if _meet(rule, r) and (
                rule.effect is RuleEffect.DENY
                or any(a.name < b.name for a in rule.facts for b in r.facts)
            )
        ]
        if silent:
            yield rule.id, silent


def _meet(one: Rule, other: Rule) -> bool:
    """Whether one action could match both rules. An action has one capability and one
    domain. It can have several roles and labels, and a purpose counts for its parents."""
    return all(
        not mine or not theirs or bool(mine & theirs)
        for mine, theirs in (
            (one.capabilities, other.capabilities),
            (one.domains, other.domains),
        )
    )


def _added(rule: Rule, path: str) -> PolicyChange:
    if rule.effect is RuleEffect.ALLOW:
        return PolicyChange(_W, path, None, rule_document(rule), "a new permission")
    return PolicyChange(_T, path, None, rule_document(rule), f"a new {rule.effect.value} rule")


def _removed(rule: Rule, path: str) -> PolicyChange:
    if rule.effect is not RuleEffect.ALLOW:
        return PolicyChange(
            _W, path, rule_document(rule), None, f"a {rule.effect.value} rule is gone"
        )
    if rule.has_demands:
        return PolicyChange(
            _W, path, rule_document(rule), None,
            "its demands are gone too, and another rule may still allow the action",
        )
    return PolicyChange(_T, path, rule_document(rule), None, "a permission is gone")


def _changed(old: Rule, new: Rule, path: str) -> Changes:
    if old.effect is not new.effect:
        same_reach = all(getattr(old, name) == getattr(new, name) for name in _CONDITIONS)
        if new.effect is RuleEffect.DENY and same_reach:
            yield PolicyChange(
                _T, f"{path}.effect", old.effect, new.effect, "refuses what it used to govern"
            )
        else:
            yield _removed(old, path)
            yield _added(new, path)
        return
    for name in _CONDITIONS:
        before, after = getattr(old, name), getattr(new, name)
        if before != after:
            grows, shrinks = _reach(name, before, after)
            yield _reach_change(old, f"{path}.{name}", before, after, grows, shrinks)
    yield from _demands(old, new, path)
    if old.disclose_reason != new.disclose_reason:
        yield PolicyChange(
            _W if new.disclose_reason else _T,
            f"{path}.disclose_reason",
            old.disclose_reason,
            new.disclose_reason,
            "decides whether the caller learns why",
        )
    for name in _TEXT:
        before, after = getattr(old, name), getattr(new, name)
        if before != after:
            yield PolicyChange(_N, f"{path}.{name}", before, after, "wording only")


def _reach(name: str, before: Any, after: Any) -> tuple[bool, bool]:
    """Whether a condition now matches more actions, and whether it now misses some."""
    if name in _CONDITION_SETS:  # an empty set matches everything
        grows = bool(before) and (not after or bool(after - before))
        shrinks = bool(after) and (not before or bool(before - after))
        return grows, shrinks
    grows = before is not None and (after is None or after < before)
    return grows, not grows


def _reach_change(
    rule: Rule, path: str, before: Any, after: Any, grows: bool, shrinks: bool
) -> PolicyChange:
    if rule.effect is RuleEffect.ALLOW:
        if grows:
            return PolicyChange(_W, path, before, after, "allows in more cases")
        if rule.has_demands:
            return PolicyChange(
                _W, path, before, after,
                "its demands reach fewer cases, and another rule may still allow those",
            )
        return PolicyChange(_T, path, before, after, "allows in fewer cases")
    if shrinks:
        return PolicyChange(_W, path, before, after, "applies in fewer cases")
    return PolicyChange(_T, path, before, after, "applies in more cases")


def _demands(old: Rule, new: Rule, path: str) -> Changes:
    if old.min_auth_strength != new.min_auth_strength:
        stricter = (new.min_auth_strength or 0) > (old.min_auth_strength or 0)
        yield PolicyChange(
            _T if stricter else _W,
            f"{path}.min_auth_strength",
            old.min_auth_strength,
            new.min_auth_strength,
            "a stronger login" if stricter else "a weaker login is enough",
        )
    yield from _members(
        f"{path}.obligations", old.obligations, new.obligations,
        added=(_T, "one more duty"), removed=(_W, "one duty fewer"),
    )
    yield from _members(
        f"{path}.waivable_facts", old.waivable_facts, new.waivable_facts,
        added=(_W, "an emergency may now skip it"),
        removed=(_T, "an emergency may no longer skip it"),
    )
    if old.unless != new.unless:
        tighter = new.unless is None or (
            old.unless is not None and old.unless.name == new.unless.name
            and (new.unless.max_age or timedelta.max) < (old.unless.max_age or timedelta.max)
        )
        yield PolicyChange(
            _T if tighter else _W, f"{path}.unless",
            rule_document(old).get("unless"), rule_document(new).get("unless"),
            "when the record lets this rule skip its facts",
        )
    was = {condition.name: condition.max_age for condition in old.facts}
    now = {condition.name: condition.max_age for condition in new.facts}
    yield from _members(
        f"{path}.facts", frozenset(was), frozenset(now),
        added=(_T, "one more fact must hold"), removed=(_W, "this fact is no longer checked"),
    )
    for name in sorted(was.keys() & now.keys()):
        if was[name] != now[name]:
            fresher = (now[name] or timedelta.max) < (was[name] or timedelta.max)
            yield PolicyChange(
                _T if fresher else _W,
                f"{path}.facts[{name}].max_age",
                was[name],
                now[name],
                "must be fresher" if fresher else "may be older",
            )
    fields_before, fields_after = old.permitted_fields, new.permitted_fields
    if fields_before != fields_after:
        fewer = fields_after is not None and (
            fields_before is None or fields_after <= fields_before
        )
        yield PolicyChange(
            _T if fewer else _W, f"{path}.permitted_fields", fields_before, fields_after,
            "fewer output fields" if fewer else "output fields become visible",
        )


def _members(
    path: str,
    before: frozenset[Any],
    after: frozenset[Any],
    *,
    added: tuple[ChangeKind, str],
    removed: tuple[ChangeKind, str],
) -> Changes:
    for item in sorted(after - before):
        yield PolicyChange(added[0], path, None, item, added[1])
    for item in sorted(before - after):
        yield PolicyChange(removed[0], path, item, None, removed[1])

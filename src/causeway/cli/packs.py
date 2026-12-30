"""Policy packs as files, now and at an earlier git commit.

This compares files and never runs the old code. So it sees packs written as JSON, and
nothing else that can change a decision: not a new profile, not a purpose or label, not
a capability registered with a higher ceiling. Review those in the code.
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from itertools import chain
from pathlib import Path

from ..errors import CausewayError
from ..policy import PackKind, PolicyChange, PolicyPack, RuleEffect, diff, load_pack, strict
from ..policy.diff import TELLS, ChangeKind, overheard
from ..profiles import available_profiles, load_profile
from ..sdk.app import AppSpec
from .loading import CannotRun


@dataclass(slots=True)
class Comparison:
    """What the gate has to know about a policy change."""

    widening: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    """Reasons the comparison cannot be relied on. No one can accept these away."""


def compare_files(old: str, new: str) -> tuple[PolicyChange, ...]:
    """Compare two packs. Each is a file, or ``REF:path`` for a file in git.

    A place with a colon is always git, also when a file has that very name. Otherwise
    somebody could add a file called ``main:policy.json`` and be compared with that. A path
    that starts with ``/`` or ``.`` is always a file, because no git reference does.
    """
    return diff(_read(old), _read(new))


def _read(place: str) -> PolicyPack:
    ref, colon, path = place.partition(":")
    if not colon or place.startswith(".") or Path(place).is_absolute():
        if not Path(place).is_file():
            raise CannotRun(f"there is no file {place}")
        return load_pack(Path(place))
    text = _git(Path.cwd(), "show", f"{_commit(Path.cwd(), ref)}:./{path}")
    return load_pack(strict.parse_json(text, place))


def compare_with(ref: str, folders: Sequence[Path], spec: AppSpec) -> Comparison:
    """Compare every pack under ``folders`` with itself at ``ref``, matched by name."""
    places = {(folder if folder.is_dir() else folder.parent).resolve() for folder in folders}
    # A folder inside another one was asked for twice.
    roots = sorted(p for p in places if not any(up in places for up in p.parents))
    result = Comparison()
    now = dict(_index(chain.from_iterable(map(_on_disk, roots)), result, "now"))
    old = chain.from_iterable(_in_git(root, _commit(root, ref)) for root in roots)
    then = dict(_index(old, result, f"at {ref}"))
    _account_for(spec, now, result)
    for name in sorted(now.keys() | then.keys()):
        for change in _changes(then.get(name), now.get(name)):
            if change.kind is ChangeKind.WIDENING:
                result.widening.append(f"{name} {change.path}: {change.why}")
    result.widening += _across(spec, then, now)
    return result


def _across(
    spec: AppSpec, then: dict[str, PolicyPack], now: dict[str, PolicyPack]
) -> Iterator[str]:
    """A rule in one pack that now answers before a private one in another. The caller
    hears the first denial of all packs together, and each file alone looks tighter."""
    guardrails = spec.profile.guardrails
    used = [now.get(guardrails.name, guardrails), *spec.domain_packs]
    # Guardrails that are in no file are the packaged ones. They change with Causeway only.
    before = [then.get(p.name) if p.name in now.keys() | then.keys() else p for p in used]
    home = {rule.id: pack.name for pack in used for rule in pack.rules}
    old = [rule for pack in before if pack is not None for rule in pack.rules]
    warnings: dict[str, dict[str, None]] = {}
    for rule, silent in overheard(old, [rule for pack in used for rule in pack.rules]):
        for name in silent:
            if home.get(name) != home[rule]:
                warnings.setdefault(rule, {})[name] = None
    previous = {r.id: p.name for p in then.values() for r in p.rules}
    for rule, names in warnings.items():
        named = ", ".join(f"{name} in {home.get(name, previous.get(name))}" for name in names)
        yield f"{home[rule]} rules[{rule}]: {TELLS}: {named}"


def _changes(then: PolicyPack | None, now: PolicyPack | None) -> tuple[PolicyChange, ...]:
    if now is None:
        assert then is not None
        empty = replace(then, rules=(), no_person=(), hard_deny_capabilities=frozenset())
        changes = diff(then, empty)
        only_allows = all(r.effect is RuleEffect.ALLOW for r in then.rules)
        if then.kind is PackKind.DOMAIN and only_allows and not then.hard_deny_capabilities:
            return changes
        why = "the pack is gone, and with it everything it refused or demanded"
        return (*changes, PolicyChange(ChangeKind.WIDENING, "pack", then.label, None, why))
    if then is None:
        then = replace(now, rules=(), no_person=(), hard_deny_capabilities=frozenset())
    return diff(then, now)


def _account_for(spec: AppSpec, now: dict[str, PolicyPack], result: Comparison) -> None:
    """The files compared must be the packs in use, or the comparison is about nothing."""
    used = {pack.name: pack for pack in spec.domain_packs}
    for name, pack in used.items():
        if now.get(name) != pack:
            result.problems.append(
                f"pack {name!r} in use matches no file that was compared; keep it as JSON "
                "beside the app, or point --source at it"
            )
    guardrails = spec.profile.guardrails
    if now.get(guardrails.name) != guardrails:
        packaged = spec.profile.id in available_profiles()
        if not packaged or load_profile(spec.profile.id).guardrails != guardrails:
            result.problems.append(f"the guardrails of {spec.profile.id!r} match no file compared")
    for name in sorted(now.keys() - used.keys() - {guardrails.name}):
        # Otherwise a loose pack could be merged unused, and switched on later unseen.
        result.problems.append(f"pack {name!r} is in the folder and the app does not use it")


def _index(
    found: Iterable[tuple[str, str]], result: Comparison, when: str
) -> Iterator[tuple[str, PolicyPack]]:
    seen: dict[str, str] = {}
    for path, text in found:
        declared = Path(path).name in {"policy.json", "guardrails.json"}
        try:
            raw = strict.parse_json(text, path)
        except CausewayError as exc:
            if declared:
                result.problems.append(f"{path} {when} cannot be read, so not compared: {exc}")
            continue
        known = isinstance(raw, dict) and raw.get("kind") in tuple(PackKind)
        if not declared and not known:
            continue
        try:
            pack = load_pack(raw)
        except CausewayError as exc:
            result.problems.append(f"{path} {when} cannot be read, so not compared: {exc}")
            continue
        if pack.name in seen:
            result.problems.append(f"{path} and {seen[pack.name]} {when} are both {pack.name!r}")
        seen[pack.name] = path
        yield pack.name, pack


def _on_disk(folder: Path) -> Iterator[tuple[str, str]]:
    for path in sorted(folder.rglob("*.json")):
        if not any(part.startswith(".") for part in path.relative_to(folder).parts):
            yield str(path), path.read_text(encoding="utf-8", errors="replace")


def _in_git(folder: Path, commit: str) -> Iterator[tuple[str, str]]:
    listed = _git(folder, "ls-tree", "-r", "-z", "--name-only", commit, "--", ".")
    for path in filter(None, listed.split("\0")):
        if path.endswith(".json") and not any(p.startswith(".") for p in path.split("/")):
            yield path, _git(folder, "show", f"{commit}:./{path}")


def _commit(folder: Path, ref: str) -> str:
    """A full commit id, so what a person typed never reaches git as an option."""
    if ref.startswith("-") or not ref:
        raise CannotRun(f"{ref!r} is not a git reference")
    return _git(folder, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").strip()


def _git(folder: Path, *arguments: str) -> str:
    try:
        done = subprocess.run(
            ["git", "-C", str(folder), *arguments], capture_output=True, check=False
        )
    except OSError as exc:
        raise CannotRun("git is not installed") from exc
    if done.returncode != 0:
        said = done.stderr.decode(errors="replace").strip() or "no such commit"
        raise CannotRun(f"git {arguments[0]} failed in {folder}: {said}")
    return done.stdout.decode("utf-8", errors="replace")

"""Only a previously unseen build can replace the active one."""
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from ..contracts.evidence import EvidenceEvent
from ..contracts.store import EventDraft
from ..errors import PolicyDenied
from . import Row, checked


@dataclass(frozen=True, slots=True)
class Release:
    rules: str
    known: Mapping[str, str]


TABLE = (
    Row("empty current", "install", "current", "fresh", "Install the new build.", {"take": True}),
    Row("current", "restart", "=", "seen", "Keep the active build.", {"take": False}),
)
_INDEX = checked(TABLE, {"empty", "current"}, {"fresh", "seen"})


def apply(now: Release | None, start: Mapping[str, Any]) -> Release:
    rules = start.get("release") or start.get("registry_digest", "")
    version = start.get("agent_version", "")
    event = "install"
    if now and (rules in now.known
                or (version != now.known[now.rules] and version in now.known.values())):
        event = "restart"
    row = _INDEX["current" if now else "empty", event]
    if now and not row.changes["take"]:
        return now
    return Release(rules, {**(now.known if now else {}), rules: version})


def derive(starts: Iterable[Mapping[str, Any]],
           prefix: Mapping[str, Release] | None = None) -> dict[str, Release]:
    current = dict(prefix or {})
    for start in starts:
        app = start.get("app", "")
        current[app] = apply(current.get(app), start)
    return current


def work(active: Release | None, rules: str) -> str:
    return "serve" if active and active.rules == rules else "settle"


def require(active: Release | None, rules: str) -> None:
    if work(active, rules) != "serve":
        raise PolicyDenied("denied", reason_code="stale_code")


def version(active: Release | None, rules: str) -> str:
    return active.known.get(rules, "unknown") if active else "unknown"


def families(starts: Iterable[Mapping[str, Any]]) -> dict[str, set[str]]:
    """Keep links through names no longer in the current registry."""
    linked: dict[str, set[str]] = {}
    for start in starts:
        for old, new in zip(start.get("formerly", ()), start.get("successors", ()), strict=False):
            family = linked.get(old, {old}) | linked.get(new, {new})
            linked.update(dict.fromkeys(family, family))
    return linked

def activation(event: EventDraft) -> tuple[str, str]:
    """Ordinary evidence, standalone start or a build with its own schedule."""
    if event.event_type != "platform.started":
        return "record", ""
    rules = event.payload.get("release")
    return ("install", rules) if rules else ("start", "")


def starts(events: Iterable[EvidenceEvent]) -> Iterable[Mapping[str, Any]]:
    return (e.payload for e in events if e.event_type == "platform.started")


def review(earlier: Iterable[Mapping[str, Any]], today: Mapping[str, Any]
           ) -> list[Mapping[str, Any]] | None:
    history = [s for s in earlier if s.get("app") == today.get("app")]
    if "capability_ids" not in today or any(
        today.get("release") and s.get("release") == today["release"] for s in history
    ):
        return None
    return history

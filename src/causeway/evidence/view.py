"""What an application gets when it asks for the store.

A workflow step can reach ``run.platform.store``. With the whole store it could append
``tool.action_succeeded``, move an action or replace the state of a run, and the record
would then tell what never happened. So it gets this: everything that reads, and the acts
of an operator, which are each recorded with who and why. To write an event of its own it
has ``AgentRun.record``, and that one takes names under ``app.`` only.

Python cannot keep a determined program out. What this does is that there is no such
method to call by mistake or by a short cut, and ``causeway lint`` reports the private
name behind it.
"""

from __future__ import annotations

from typing import Any, Final, cast

from ..contracts.store import Snapshot, Store
from ..errors import StoreUnavailable
from .chain import check_links

OFFERED: Final = frozenset(
    {
        "durable",
        "action",
        "action_by_key",
        "actions",
        "action_history",
        "overview",
        "alone",
        "people_behind",
        "approval",
        "approvals",
        "events",
        "head",
        "verify",
        "protected",
        "load_run",
        "switched_off",
        "spend",
        # These two only make a run stricter. They never take a mark away.
        "add_run_labels",
        "raise_run_class",
        # The acts of an operator. The store itself writes the event for each.
        "dispose",
        "set_hold",
        "set_switch",
    }
)
"""A list of what is there, not of what is missing: a method that a store gets later is out
until somebody puts it here."""


class StoreView:
    """A store without the methods that only the platform may call."""

    __slots__ = ("_store",)

    def __init__(self, store: Store) -> None:
        self._store = store

    def __getattr__(self, name: str) -> Any:
        if name in OFFERED:
            return getattr(self._store, name)
        raise AttributeError(
            f"an application's store has no {name!r}: only the platform writes there. Record an "
            "event of your own with AgentRun.record"
        )


def view(store: Store) -> Store:
    """``store`` as an application sees it."""
    return cast(Store, StoreView(store))


def whole(store: Store) -> Store:
    """The store behind a view, for the framework's own readers. They write down who read."""
    return store._store if isinstance(store, StoreView) else store


def snapshot(store: Store, *, forensic: bool = False, records: bool = False) -> Snapshot:
    """Keep verification and every read it vouches for in one transaction."""
    store = whole(store)
    if hasattr(store, "snapshot"):
        return store.snapshot(forensic=forensic, records=records)
    # External stores without snapshots must show a stable, matching head.
    head = store.head()
    chain = store.events()
    store.verify()
    if store.head() != head or check_links((e, e.event_hash) for e in chain) != head:
        raise StoreUnavailable("evidence: changed while reading: run the check again")
    return Snapshot(head, chain)

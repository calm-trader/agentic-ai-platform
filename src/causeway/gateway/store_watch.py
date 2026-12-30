"""The one signal that does not depend on the store.

Causeway keeps its record in the store. So when the store itself fails, the record is what
is missing, and nobody would hear of it. The guard therefore works through ``watched``: a
write that fails, or that takes long, becomes one line on the logger ``causeway.store``.

The line says which action, which event was not written, what kind of error it was, and for
a slow write how many seconds it took. It never repeats an argument, a reason, a run id or
the text of an error, because a log is read by more people than the evidence. What does not
have the exact form of one of our own names is written as ``?``.

Connect the logger to whatever wakes somebody. Without any set-up Python prints it on the
standard error stream. ``ERROR`` means that something is not on file. ``WARNING`` means a
write that was slow, or one the store refused. ``INFO`` is a refusal that lost a race: two
calls wanted the same action, one of them had it, and nothing ran for the other.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from typing import Any, Final, cast

from ..contracts.store import ActionRecord, EventDraft, Store
from ..errors import (
    ApprovalRequired,
    CausewayError,
    CredentialUnavailable,
    DelegationExpired,
    FactUnavailable,
    KeyConflict,
    LimitReached,
    PolicyDenied,
    ReplayDetected,
    StoreUnavailable,
    ValidationFailed,
)
from ..evidence.events import OPEN_FIELDS
from ..ids import ACTION_PATTERN
from ..life import action as life

LOGGER_NAME: Final = "causeway.store"
SLOW_SECONDS: Final = 1.0
"""A write that takes longer has most likely waited for somebody else's lock."""

_WRITES: Final = frozenset(
    {
        "create_action",
        "move_action",
        "observe",
        "begin_action",
        "save_review",
        "append",
        "add_run_labels",
        "swap_run",
    }
)
"""Every write the guard makes. A test holds this against the guard's own code."""

_ANSWERS: Final = (
    ApprovalRequired,
    CredentialUnavailable,
    DelegationExpired,
    FactUnavailable,
    KeyConflict,
    LimitReached,
    PolicyDenied,
    ReplayDetected,
    ValidationFailed,
)
"""What a store that works says when something may not start. The guard writes these down."""

_ACTION_ID: Final = re.compile(ACTION_PATTERN)
_log: Final = logging.getLogger(LOGGER_NAME)


class _Watched:
    """Passes everything on, and reports the writes that go wrong."""

    def __init__(self, store: Store) -> None:
        self._store = store

    def __getattr__(self, name: str) -> Any:
        # Looked up each time, so that this never holds an older method than the store has.
        found = getattr(self._store, name)
        return _reported(found) if name in _WRITES else found


def watched(store: Store) -> Store:
    """The same store, with a line in the log for each write that fails or is slow."""
    return cast(Store, _Watched(store))


def behind(store: object) -> object:
    """The store that a watched one passes everything on to. Any other object is itself."""
    return store._store if type(store) is _Watched else store


def _reported(write: Callable[..., Any]) -> Callable[..., Any]:
    def call(*args: Any, **how: Any) -> Any:
        begun = time.monotonic()
        try:
            result = write(*args, **how)
        except _ANSWERS:
            raise
        except BaseException as exc:
            given = (*args, *how.values())
            refused = isinstance(exc, CausewayError) and not isinstance(exc, StoreUnavailable)
            level = logging.ERROR
            if refused:
                level = logging.INFO if life.routine_refusal(_drafts(given)) else logging.WARNING
            _say(
                level,
                "store write %s" % ("refused" if refused else "failed"),
                given,
                f"error={_plain_name(type(exc).__name__)}",
            )
            raise
        if (took := time.monotonic() - begun) > SLOW_SECONDS:
            _say(logging.WARNING, "store write slow", (*args, *how.values()), f"seconds={took:.1f}")
        return result

    return call


def _say(level: int, what: str, given: tuple[Any, ...], why: str) -> None:
    drafts = list(_drafts(given))
    action = next((draft.action_id for draft in drafts if draft.action_id), None)
    if action is None:
        action = next((r.intent.action_id for r in given if isinstance(r, ActionRecord)), None)
    known = action if type(action) is str and _ACTION_ID.fullmatch(action) else "?"
    types = ",".join(d.event_type if d.event_type in OPEN_FIELDS else "?" for d in drafts) or "-"
    # A log handler that fails must not turn an effect that happened into an error.
    with suppress(Exception):
        _log.log(level, "%s action=%s event=%s %s", what, known, types, why)


def _drafts(given: tuple[Any, ...]) -> Iterator[EventDraft]:
    for value in given:
        for item in value if isinstance(value, list | tuple) else (value,):
            if isinstance(item, EventDraft):
                yield item


def _plain_name(name: str) -> str:
    return name if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,60}", name) else "?"

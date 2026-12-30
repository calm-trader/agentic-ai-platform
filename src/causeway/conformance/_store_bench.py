"""What the store checks are built from: connections, refusals and races.

A race is run in two ways. ``winners`` lets two calls go at the same moment, some rounds
long. That finds a missing lock often, but not always. ``meanwhile`` finds it every time:
``begin_action`` reads a clock inside its transaction, so the clock is a place from which
somebody else can act on another connection while the start is under way.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from datetime import datetime
from typing import Any, Final, TypeVar

from ..contracts.store import ActionRecord, Store
from ..errors import CausewayError, ConfigurationError, EvidenceChainBroken, StoreUnavailable
from ..evidence.chain import check_links
from . import _store_records as make
from .bench import NotApplicable, _plain, fail

_Result = TypeVar("_Result")

OpenStore = Callable[[str], Store]
"""Opens the store of that name: empty the first time, the same data every time after."""

ROUNDS: Final = 8
"""How often each race is run. One lucky round proves nothing."""


class Place:
    """One set of data, and the connections a check has open to it."""

    def __init__(self, open_store: OpenStore, kinds: set[type]) -> None:
        self._open = open_store
        self._kinds = kinds  # of every store this function has opened, for any check
        self._name = f"cw_{secrets.token_hex(8)}"
        self._opened: list[Store] = []
        try:
            self.store = self.connect()
        except BaseException:
            self.close()  # it may be open already, and nobody else holds it
            raise
        self.durable = self.store.durable

    def connect(self) -> Store:
        """One more connection to the same data."""
        store = self._open(self._name)
        self._opened.append(store)
        self._kinds.add(type(store))
        if len(self._kinds) > 1:
            fail("the function returns stores of different classes, so none of them was tested")
        return store

    def fresh(self) -> Store:
        """Independent data for a different retention schedule."""
        place = Place(self._open, self._kinds)
        self._opened.append(place.store)
        return place.store

    def set_time(self, store: Store, instant: datetime) -> None:
        """Age only the contract fixture. A wrapper may forward the whole call."""
        from ..stores._sql import SqlStore

        adjust = getattr(self._open, "set_time", None)
        if callable(adjust):
            adjust(store, instant)
            return
        target = getattr(store.dispose, "__self__", None)
        if not isinstance(target, SqlStore):
            fail("disposal: no test clock: provide open_store.set_time(store, instant)")
        target._clock = lambda: instant

    def second(self) -> Store:
        """What another server would hold. A store in memory has only itself."""
        if not self.durable:
            return self.store
        other = self.connect()
        if other is self.store:
            fail("the function returned the same object twice, so there is no second connection")
        return other

    def restart(self) -> Store:
        """Close everything, as a stopped server does, and open it again."""
        if not self.durable:
            raise NotApplicable("the store says that it is not durable")
        if error := self.close():
            fail(error)
        self.store = self.second()
        return self.store

    def close(self) -> str:
        """Attempt every offered close, keeping the first error for the report."""
        error = ""
        while self._opened:
            store = self._opened.pop()
            try:
                if (close := getattr(store, "close", None)) is not None:
                    close()
            except Exception as exc:
                error = error or f"store: close failed ({type(exc).__name__}): check the opener"
        return error

    def patience(self) -> float:
        """How long a rival gets to finish before it counts as waiting for a lock.

        Measured, because a write to a database across a network takes longer than one to
        a file.
        """
        begun = time.perf_counter()
        make.proposed(self.second(), run_id="run-timing")
        return min(max(20 * (time.perf_counter() - begun), 0.15), 2.0)


StoreAttack = Callable[[Place], str]
STORE_CHECKS: Final[dict[str, tuple[str, StoreAttack]]] = {}
"""Every promise that is tested: id, what holds, and the attack on it."""


def promise(check_id: str, title: str) -> Callable[[StoreAttack], StoreAttack]:
    def add(attack: StoreAttack) -> StoreAttack:
        if check_id in STORE_CHECKS:
            raise ConfigurationError(f"{check_id}: duplicate store check: give each check one id")
        STORE_CHECKS[check_id] = (title, attack)
        return attack

    return add


# -- tools for the checks -------------------------------------------------------


def state_of(store: Store, *records: ActionRecord) -> tuple[Any, ...]:
    """Everything a refused call must leave as it was, read through the contract."""
    known = {item.intent.action_id for item in store.actions()}
    ids = [record.intent.action_id for record in records if record.intent.action_id in known]
    return (
        store.head(),
        store.events(),
        tuple(store.action(action_id) for action_id in ids),
        len(known),
        tuple((item, *store.approval(item.approval_id)[1:]) for item in store.approvals()),
    )


def refused(
    store: Store,
    what: str,
    call: Callable[[], object],
    *kinds: type[CausewayError],
    about: Sequence[ActionRecord] = (),
    code: str | None = None,
) -> None:
    """``call`` is refused for the right reason, and nothing is different afterwards.

    ``code`` is the reason a ``PolicyDenied`` must carry. The guard goes by it when it
    decides whether an action is closed as denied or as stale.
    """
    before = state_of(store, *about)
    try:
        call()
    except kinds as exc:
        if code is not None and exc.reason_code != code:
            fail(f"{what} was refused as {exc.reason_code!r}, not as {code!r}")
    except Exception as exc:
        names = " or ".join(kind.__name__ for kind in kinds)
        fail(f"{what} raised {type(exc).__name__}, not {names}")
    else:
        fail(f"{what} was accepted")
    if state_of(store, *about) != before:
        fail(f"{what} was refused, but it left something behind")


def allowed(what: str, call: Callable[[], _Result]) -> _Result:
    """``call`` goes through. A store that refuses everything keeps no promise either."""
    try:
        return call()
    except CausewayError as exc:
        fail(f"{what} was refused with {type(exc).__name__}, and nothing stood in its way")


WAIT_SECONDS = 60.0
_worker = threading.local()


def _join(threads: Sequence[threading.Thread], deadline: float) -> None:
    for thread in threads:
        thread.join(max(0, deadline - time.monotonic()))
        if thread.is_alive():
            fail("store race: deadline passed: check the store for a blocked operation")


def together(calls: Sequence[Callable[[], object]]) -> list[BaseException | None]:
    """Start every call at the same moment. ``None`` for each that went through."""
    said: list[BaseException | None] = [None] * len(calls)
    deadline = time.monotonic() + WAIT_SECONDS
    gate = threading.Barrier(len(calls), timeout=WAIT_SECONDS)

    def run(place: int, call: Callable[[], object]) -> None:
        _worker.deadline = deadline
        try:
            gate.wait()
            call()
        except BaseException as exc:
            said[place] = exc

    threads = [threading.Thread(target=run, args=pair, daemon=True) for pair in enumerate(calls)]
    for thread in threads:
        thread.start()
    _join(threads, deadline)
    return said


def winners(what: str, calls: Sequence[Callable[[], object]], *losers: type[CausewayError]) -> int:
    """How many of ``calls`` went through when all started at once.

    A loser may also find the store busy. That is safe: nothing happened, and the caller
    knows it.
    """
    said = together(calls)
    for error in said:
        if error is not None and not isinstance(error, (*losers, StoreUnavailable)):
            fail(f"{what}: one of them raised {type(error).__name__}: {_plain(error)}")
    if None not in said:
        fail(f"{what}: no winner: check why every call was refused")
    return said.count(None)


def chain_length(store: Store) -> int:
    """Recompute the chain from its events, not trusting ``verify``. Return its length."""
    found = store.events()
    try:
        head = check_links((item, item.event_hash) for item in found)
    except EvidenceChainBroken as exc:
        fail(f"the events are not one chain: {_plain(exc)}")
    if store.head() != head:
        fail("head() does not name the last event")
    store.verify()
    return len(found)


def both(place: Place) -> Iterator[tuple[Store, Store]]:
    """Two connections, for as many rounds as a race is run."""
    first, second = place.store, place.second()
    for _ in range(ROUNDS):
        yield first, second


def until_free(call: Callable[[], object]) -> None:
    """Try again while the store says that it is busy."""
    deadline = getattr(_worker, "deadline", time.monotonic() + WAIT_SECONDS)
    while time.monotonic() < deadline:
        with suppress(StoreUnavailable):
            call()
            return
        time.sleep(0.001)
    fail("store race: still busy at the deadline: retry with a free store")


def meanwhile(
    place: Place,
    what: str,
    start: Callable[[Callable[[], datetime]], object],
    rival: Callable[[], object],
    *refusals: type[CausewayError],
    too_late: tuple[type[CausewayError], ...] = (),
) -> CausewayError | None:
    """Let ``rival`` act on another connection while ``start`` is inside its transaction.

    ``start`` gets the clock to give to ``begin_action``. Two things are right: the rival
    waits until the start has committed, or it commits first and the start is refused with
    one of ``refusals``. ``too_late`` is what the rival may hear when it lost. Returns the
    refusal if the rival was first, and ``None`` otherwise.
    """
    wait = place.patience()
    threads: list[threading.Thread] = []
    heard: list[BaseException] = []
    first: list[bool] = []

    deadline = time.monotonic() + WAIT_SECONDS

    def act() -> None:
        _worker.deadline = deadline
        try:
            until_free(rival)
        except BaseException as exc:
            heard.append(exc)

    def clock() -> datetime:
        if not threads:
            threads.append(threading.Thread(target=act, daemon=True))
            threads[0].start()
            threads[0].join(wait)
            first.append(not threads[0].is_alive() and not heard)
        return make.now()

    refusal: CausewayError | None = None
    try:
        start(clock)
    except CausewayError as exc:
        if not isinstance(exc, (*refusals, StoreUnavailable)):
            raise
        refusal = exc
    finally:
        _join(threads, deadline)
    if not threads:
        fail("begin_action never read the clock it was given, so it cannot know the time")
    for error in heard:
        if not isinstance(error, too_late):
            fail(f"{what}, at the same moment, raised {type(error).__name__}: {_plain(error)}")
    if refusal is None and first[0]:
        fail(f"{what} was on file before the start was, and the action started all the same")
    return refusal if first[0] else None

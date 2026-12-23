"""The store contract: attack a ``Store`` of your own and say which promises it keeps.

    from causeway.conformance import run_store_contract

    report = run_store_contract(lambda name: MyStore(database_url, schema=name))
    print(report.as_text())

You give one function. Called with a new name it opens an empty store. Called again with
the same name it opens a *second connection to the same data*. That is how two servers
share one ledger, and how a server finds its data after a restart. Point it at a test
database: the names are random, they begin with ``cw_``, and nothing is cleaned up.

NOT FINISHED: ``begin_action``, the most important promise, is not tested yet. A store that
passes this is not shown to be fit for use, and ``CW-APP-02`` does not accept it.

What this cannot show: that a commit survives losing power, that ``verify`` finds a row
somebody edited behind the store's back, or that two machines are as safe as two
connections. A race that is not lost here in a few rounds can still be lost once a year.
Read how your database isolates transactions; do not only run this.
"""

from __future__ import annotations

import secrets
import textwrap
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from decimal import Decimal
from functools import partial
from typing import Any, Final

from ..contracts.store import ActionRecord, ActionStatus, Store
from ..errors import (
    CausewayError,
    ContractViolation,
    DigestMismatch,
    EvidenceChainBroken,
    ReplayDetected,
    StoreUnavailable,
)
from ..evidence import events
from ..evidence.chain import check_links
from . import _store_records as make
from .bench import Failed, NotApplicable, _plain, fail
from .report import CheckResult, Status

OpenStore = Callable[[str], Store]
"""Opens the store of that name: empty the first time, the same data every time after."""

_ROUNDS: Final = 8
"""How often each race is run. One lucky round proves nothing."""


@dataclass(frozen=True, slots=True)
class StoreReport:
    """What one store was seen to keep and to break."""

    store: str
    kind: type | None
    """The class that was tested. ``None`` if it could not be opened."""
    durable: bool
    results: tuple[CheckResult, ...]

    @property
    def failures(self) -> tuple[CheckResult, ...]:
        """The promises that were broken."""
        return tuple(result for result in self.results if result.status == "fail")

    @property
    def ok(self) -> bool:
        """Whether every check ran and none failed."""
        return {r.check_id for r in self.results} == set(STORE_CHECKS) and not self.failures

    def as_text(self) -> str:
        """The report for a person."""
        lines = [
            f"Store contract of {self.store}",
            "=" * 40,
            f"{len(self.results)} promises tested, {len(self.failures)} broken.",
            "NOT TESTED YET: begin_action, so this does not show that the store is fit for use.",
            "Not tested: power loss, rows edited behind the store's back, more than one machine.",
            "",
        ]
        mark = {"pass": "ok  ", "fail": "FAIL", "not_applicable": "n/a "}
        for result in self.results:
            lines.append(f"{mark[result.status]} {result.check_id}  {result.title}")
            if result.status != "pass":
                lines += textwrap.wrap(
                    result.detail, 96, initial_indent=" " * 16, subsequent_indent=" " * 16
                )
        return "\n".join(lines) + "\n"


class Place:
    """One set of data, and the connections a check has open to it."""

    def __init__(self, open_store: OpenStore) -> None:
        self._open = open_store
        self._name = f"cw_{secrets.token_hex(8)}"
        self._opened: list[Store] = []
        self.store = self.connect()
        self.durable = self.store.durable

    def connect(self) -> Store:
        """One more connection to the same data."""
        store = self._open(self._name)
        self._opened.append(store)
        return store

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
        self.close()
        self.store = self.connect()
        return self.store

    def close(self) -> None:
        """Close what has a ``close``. The ``Store`` protocol does not ask for one."""
        for store in self._opened:
            close = getattr(store, "close", None)
            if close is not None:
                with suppress(Exception):
                    close()
        self._opened.clear()


StoreAttack = Callable[[Place], str]
STORE_CHECKS: Final[dict[str, tuple[str, StoreAttack]]] = {}
"""Every promise that is tested: id, what holds, and the attack on it."""


def _promise(check_id: str, title: str) -> Callable[[StoreAttack], StoreAttack]:
    def add(attack: StoreAttack) -> StoreAttack:
        STORE_CHECKS[check_id] = (title, attack)
        return attack

    return add


def run_store_contract(open_store: OpenStore) -> StoreReport:
    """Run every check, each on data of its own, and say which promises hold.

    A store that raises something unexpected fails that check. It is never a pass.
    """
    kind: type | None = None
    durable = False
    results: list[CheckResult] = []
    for check_id, (title, attack) in STORE_CHECKS.items():
        status: Status
        place: Place | None = None
        try:
            place = Place(open_store)
            kind, durable = type(place.store), place.durable
            status, detail = "pass", attack(place)
        except NotApplicable as exc:
            status, detail = "not_applicable", str(exc)
        except Failed as exc:
            status, detail = "fail", str(exc)
        except Exception as exc:
            status, detail = "fail", f"the check stopped on {type(exc).__name__}: {_plain(exc)}"
        finally:
            if place is not None:
                place.close()
        results.append(CheckResult(check_id, title, None, status, detail))
    name = kind.__name__ if kind else "a store that did not open"
    return StoreReport(name, kind, durable, tuple(results))


# -- tools for the checks -------------------------------------------------------


def _state(store: Store, *records: ActionRecord) -> tuple[Any, ...]:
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


def _refused(
    store: Store,
    what: str,
    call: Callable[[], object],
    *kinds: type[CausewayError],
    about: Sequence[ActionRecord] = (),
) -> None:
    """``call`` is refused for the right reason, and nothing is different afterwards."""
    before = _state(store, *about)
    try:
        call()
    except kinds:
        pass
    except Exception as exc:
        names = " or ".join(kind.__name__ for kind in kinds)
        fail(f"{what} raised {type(exc).__name__}, not {names}")
    else:
        fail(f"{what} was accepted")
    if _state(store, *about) != before:
        fail(f"{what} was refused, but it left something behind")


def _together(calls: Sequence[Callable[[], object]]) -> list[BaseException | None]:
    """Start every call at the same moment. ``None`` for each that went through."""
    said: list[BaseException | None] = [None] * len(calls)
    gate = threading.Barrier(len(calls))

    def run(place: int, call: Callable[[], object]) -> None:
        gate.wait()
        try:
            call()
        except BaseException as exc:
            said[place] = exc

    threads = [threading.Thread(target=run, args=pair) for pair in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return said


def _winners(what: str, calls: Sequence[Callable[[], object]], *losers: type[CausewayError]) -> int:
    """How many of ``calls`` went through when all started at once.

    A loser may also find the store busy. That is safe: nothing happened, and the caller
    knows it.
    """
    said = _together(calls)
    for error in said:
        if error is not None and not isinstance(error, (*losers, StoreUnavailable)):
            fail(f"{what}: one of them raised {type(error).__name__}: {_plain(error)}")
    return said.count(None)


def _chain(store: Store) -> int:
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


def _both(place: Place) -> Iterator[tuple[Store, Store]]:
    """Two connections, for as many rounds as a race is run."""
    first, second = place.store, place.second()
    for _ in range(_ROUNDS):
        yield first, second


# -- the promises ---------------------------------------------------------------


@_promise("CW-STO-01", "an action, its events and its envelope are stored together or not at all")
def _create(place: Place) -> str:
    store = place.store
    first = make.action()
    bad = make.event(events.ACTION_PROPOSED, payload={"amount": "40.10"})
    _refused(
        store,
        "an action whose second event is not allowed",
        lambda: store.create_action(first, [make.proposal(first), bad]),
        ContractViolation,
        about=[first],
    )
    store.create_action(first, [make.proposal(first)])  # so the envelope was not used up
    if store.action(first.intent.action_id) != first:
        fail("an action does not come back as it was stored")
    again = replace(make.action(), delegation=first.delegation)
    _refused(
        store,
        "a second action with the same envelope",
        lambda: store.create_action(again, [make.proposal(again)]),
        ReplayDetected,
        about=[first, again],
    )
    for one, two in _both(place):
        base = make.action()
        rivals = [replace(make.action(), delegation=base.delegation) for _ in range(2)]
        won = _winners(
            "two actions with one envelope",
            [
                partial(one.create_action, rivals[0], []),
                partial(two.create_action, rivals[1], []),
            ],
            ReplayDetected,
        )
        if won > 1:
            fail("two connections stored two actions with one envelope")
    return "a bad event undid the action, and one envelope stored one action"


@_promise("CW-STO-02", "an idempotency key has one holder until it is certain nothing happened")
def _key(place: Place) -> str:
    store = place.store

    def holder(key: str) -> ActionRecord | None:
        return store.action_by_key(
            tenant=make.TENANT, capability=make.CAPABILITY, principal_id=make.PERSON, key=key
        )

    for other in ({"tenant": "tenant-2"}, {"principal_id": "clerk-2"}, {"capability": "refund"}):
        store.create_action(make.action(idempotency_key="k", **other), [])
    mine, rival = (make.action(idempotency_key="k") for _ in range(2))
    store.create_action(mine, [])
    if holder("k") != mine:
        fail("the key of one person, tenant or capability is mixed up with another's")
    _refused(
        store,
        "a second action with a key that is held",
        lambda: store.create_action(rival, []),
        ContractViolation,
        about=[mine, rival],
    )
    store.move_action(mine.intent.action_id, expected=ActionStatus.PROPOSED, to=ActionStatus.DENIED)
    if holder("k") is not None:
        fail("a refused action still holds its key")
    store.create_action(rival, [])
    for number, (one, two) in enumerate(_both(place)):
        pair = [make.action(idempotency_key=f"race-{number}") for _ in range(2)]
        won = _winners(
            "two actions with one key",
            [partial(one.create_action, pair[0], []), partial(two.create_action, pair[1], [])],
            ContractViolation,
        )
        if won > 1:
            fail("two connections stored two live actions with one key")
    return "a held key was refused, also when two connections asked at once"


@_promise("CW-STO-03", "an action moves only from the state the caller saw")
def _move(place: Place) -> str:
    store = place.store
    item = make.action()
    store.create_action(item, [])
    action_id = item.intent.action_id
    wrong: tuple[tuple[str, ActionStatus, ActionStatus, dict[str, Any]], ...] = (
        (
            "a move from a state the action is not in",
            ActionStatus.WAITING,
            ActionStatus.DENIED,
            {},
        ),
        (
            "a move the state machine does not have",
            ActionStatus.PROPOSED,
            ActionStatus.SUCCEEDED,
            {},
        ),
        (
            "a move that swaps what was judged",
            ActionStatus.PROPOSED,
            ActionStatus.WAITING,
            {"intent": make.action().intent},
        ),
    )
    for what, expected, to, changes in wrong:
        _refused(
            store,
            what,
            partial(store.move_action, action_id, expected=expected, to=to, **changes),
            ContractViolation,
            about=[item],
        )
    bad = make.event(events.ACTION_PROPOSED, payload={"amount": "1"})
    _refused(
        store,
        "a move with an event that is not allowed",
        lambda: store.move_action(
            action_id, expected=ActionStatus.PROPOSED, to=ActionStatus.WAITING, events=[bad]
        ),
        ContractViolation,
        about=[item],
    )
    for number, (one, two) in enumerate(_both(place)):
        raced = make.action()
        # A refused action cannot wait, but a waiting one can be refused. A store that
        # compares too early is caught in that order only, so the two take turns.
        ends = (ActionStatus.WAITING, ActionStatus.DENIED)
        first, last = ends if number % 2 else reversed(ends)
        one.create_action(raced, [])

        won = _winners(
            "two moves of one action",
            [
                partial(
                    store.move_action, raced.intent.action_id, expected=ActionStatus.PROPOSED, to=to
                )
                for store, to in ((one, first), (two, last))
            ],
            ContractViolation,
            ReplayDetected,
        )
        if won > 1:
            fail("two connections both moved one action from the same state")
    return "stale, unlisted and rewriting moves were refused, and one of two rivals won"


@_promise("CW-STO-04", "a vote counts once, for exactly what was shown")
def _votes(place: Place) -> str:
    store = place.store
    item = make.action()
    store.create_action(item, [])
    approval = make.approval(item)
    store.save_approval(approval)
    vote = make.vote(approval)
    for other in (replace(vote, action_digest="sha256:0"), replace(vote, packet_digest="sha256:0")):
        _refused(
            store,
            "a vote about something else",
            partial(store.add_vote, other, make.vote_cast(approval)),
            DigestMismatch,
            about=[item],
        )
    store.add_vote(vote, make.vote_cast(approval))
    _refused(
        store,
        "a second vote of the same person",
        lambda: store.add_vote(make.vote(approval), make.vote_cast(approval)),
        ContractViolation,
        about=[item],
    )
    back, votes, spent = place.second().approval(approval.approval_id)
    if (back, votes, spent) != (approval, (vote,), False):
        fail("an approval and its votes do not come back as they were stored")
    return "one vote per person was kept, with its signature, and a vote on other text refused"


@_promise("CW-STO-05", "all connections write one chain of events")
def _one_chain(place: Place) -> str:
    one, two = place.store, place.second()
    each = 12

    def write(store: Store, run_id: str) -> None:
        done = 0
        while done < each:
            with suppress(StoreUnavailable):  # busy; nothing was written
                store.append(make.event(events.RUN_STARTED, run_id=run_id))
                done += 1

    for error in _together([lambda: write(one, "run-a"), lambda: write(two, "run-b")]):
        if error is not None:
            fail(f"writing at the same time raised {type(error).__name__}: {_plain(error)}")
    for store in (one, two):
        if (length := _chain(store)) != 2 * each:
            fail(f"{2 * each} events were written and {length} are in the chain")
        for run_id in ("run-a", "run-b"):
            if store.events(run_id=run_id) != tuple(
                item for item in store.events() if item.run_id == run_id
            ):
                fail("events(run_id=...) is not what the chain holds for that run")
    return f"{2 * each} events from two writers form one chain, recomputed here"


@_promise("CW-STO-06", "protected detail is kept apart, and each read of it is an event")
def _protected(place: Place) -> str:
    store = place.store
    draft = make.event(
        events.MODEL_CALLED, protected={"note": "synthetic-detail"}, subject_ref=make.SUBJECT
    )
    first, second = store.append(draft), store.append(draft)
    if "synthetic-detail" in repr(store.events()):
        fail("protected detail can be read in the open events")
    if first.protected_digest == second.protected_digest:
        fail("equal details have equal digests, so a short value can be guessed")
    ref = first.protected_ref or fail("an event with protected detail has no reference to it")
    for reader, reason in (("", "audit"), ("auditor-1", " ")):
        _refused(
            store,
            "a read without a name or a reason",
            partial(store.protected, ref, reader=reader, reason=reason),
            ContractViolation,
        )
    if store.protected(ref, reader="auditor-1", reason="case 7") != {"note": "synthetic-detail"}:
        fail("protected detail does not come back as it was stored")
    read = store.events()[-1]
    if (read.event_type, read.actor, read.subject_ref) != (
        events.PROTECTED_READ,
        "auditor-1",
        make.SUBJECT,
    ):
        fail("a read of protected detail left no event with the reader and the person")
    return "detail stayed out of the open events, and the read was recorded"


@_promise("CW-STO-07", "a switch and a run's labels are seen by every connection")
def _shared_state(place: Place) -> str:
    one, two = place.store, place.second()
    scopes = ["all", f"capability:{make.CAPABILITY}"]
    if two.switched_off(scopes) is not None:
        fail("a new store has something switched off")
    one.set_switch(scopes[1], off=True, by="on-call", reason="drill")
    if two.switched_off(scopes) != scopes[1]:
        fail("a switch set on one connection does not stop another")
    two.set_switch(scopes[1], off=False, by="on-call", reason="drill over")
    if one.switched_off(scopes) is not None:
        fail("a switch lifted on one connection still stops another")
    for number, (left, right) in enumerate(_both(place)):
        run_id = f"run-{number}"
        # A lost update here would let a run send what it has read.
        _winners(
            "two labels for one run",
            [
                partial(_until_free, partial(left.add_run_labels, run_id, frozenset({"a"}))),
                partial(_until_free, partial(right.add_run_labels, run_id, frozenset({"b"}))),
            ],
        )
        if left.add_run_labels(run_id, frozenset()) != {"a", "b"}:
            fail("a label added at the same moment as another was lost")
    return "a switch worked across connections, and no label was lost"


def _until_free(call: Callable[[], object]) -> None:
    for _ in range(1000):
        with suppress(StoreUnavailable):
            call()
            return
    fail("the store stayed busy for a thousand tries")


@_promise("CW-STO-08", "everything is still there after a restart")
def _restart(place: Place) -> str:
    store = place.store
    item, other = make.action(idempotency_key="k"), make.action()
    store.create_action(item, [make.proposal(item)])
    approval = make.approval(item)
    store.save_approval(approval)
    vote = make.vote(approval)
    store.add_vote(vote, make.vote_cast(approval))
    store.set_switch("all", off=True, by="on-call", reason="drill")
    state = {"step": 3, "total": Decimal("1.10"), "at": item.created_at}
    store.save_run(make.RUN, state)
    store.add_run_labels(make.RUN, frozenset({"account"}))
    before = store.events()
    store = place.restart()
    kept = {
        "an action": store.action(item.intent.action_id) == item,
        "an approval and its vote": store.approval(approval.approval_id)
        == (approval, (vote,), False),
        "a switch": store.switched_off(["all"]) == "all",
        "a checkpoint with its types": store.load_run(make.RUN) == state,
        "the labels of a run": store.add_run_labels(make.RUN, frozenset()) == {"account"},
        "the events": store.events() == before,
    }
    if lost := [what for what, there in kept.items() if not there]:
        fail(f"after a restart these are gone or changed: {', '.join(lost)}")
    _refused(
        store,
        "a key that was held before the restart",
        lambda: store.create_action(
            replace(other, intent=replace(other.intent, idempotency_key="k")), []
        ),
        ContractViolation,
        about=[item],
    )
    reused = replace(other, delegation=item.delegation)
    _refused(
        store,
        "an envelope that was used before the restart",
        lambda: store.create_action(reused, []),
        ReplayDetected,
        about=[item],
    )
    _chain(store)
    return "actions, votes, keys, switches, runs and the chain survived closing and opening"

"""The promises about telling: a state and its event go together, and both can be watched."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from typing import Any, Final

from ..contracts.evidence import EvidenceEvent
from ..contracts.store import ONLY_WITH_ITS_CHANGE, TOLD_BY, ActionRecord, ActionStatus, Store
from ..errors import ContractViolation
from ..evidence import events
from . import _store_records as make
from ._store_bench import Place, allowed, chain_length, promise, refused, together, until_free
from .bench import _plain, fail

_S = ActionStatus
_TO: Final = {
    _S.PROPOSED: (),
    _S.WAITING: (_S.WAITING,),
    _S.STARTED: (_S.STARTED,),
    _S.UNVERIFIED: (_S.STARTED, _S.UNVERIFIED),
    _S.UNKNOWN: (_S.STARTED, _S.UNKNOWN),
}
"""How an action gets to each state that something can follow."""


def _brought_to(store: Store, status: ActionStatus) -> ActionRecord:
    record = make.proposed(store)
    was = _S.PROPOSED
    for step in _TO[status]:
        if step is _S.STARTED:
            make.start(store, record)
        elif step is _S.WAITING:
            make.move(store, record, step, item=make.approval(record))
        elif step is _S.UNVERIFIED:
            make.move(store, record, step, was=was, reason_code="not_checked")
        else:
            make.move(store, record, step, was=was)
        was = step
    return record


@promise("CW-STO-23", "no action changes its state without the one event that says so")
def _told(place: Place) -> str:
    store, seen = place.store, place.second()
    item = make.action()
    refused(
        store,
        "a new action without its proposal in the evidence",
        lambda: store.create_action(item, []),
        ContractViolation,
        about=[item],
    )
    other = make.proposed(store, run_id="run-other")
    for (was, to), kind in TOLD_BY.items():
        if to is _S.STARTED:
            continue  # CW-STO-09 looks at that one
        record = _brought_to(store, was)
        asked = make.approval(record) if to is _S.WAITING else None
        right = make.told(record, was, to, asked)
        move: Callable[..., Any] = partial(
            store.move_action, record.intent.action_id, expected=was, to=to, approval=asked
        )
        wrong: list[tuple[str, list[Any]]] = [
            ("no event", []),
            ("an event that tells something else", [replace(right, event_type="app.note")]),
            ("its event twice", [right, right]),
            ("the event of another action", [replace(right, action_id=other.intent.action_id)]),
            ("an event in another run", [replace(right, run_id="run-other")]),
            ("an event of another tenant", [replace(right, tenant="tenant-2")]),
        ]
        wrong += [
            (f"the event {name}", [replace(right, event_type=name, payload={})])
            for name in sorted(set(TOLD_BY.values()) - {kind})
        ]
        if kind == events.ACTION_RECONCILED:
            lie = {"landed": to is not _S.SUCCEEDED}
            wrong.append(("an event that says the opposite", [replace(right, payload=lie)]))
        for what, drafts in wrong:
            refused(
                store,
                f"a move from {was} to {to} with {what}",
                partial(move, events=drafts),
                ContractViolation,
                about=[record],
            )
        allowed(f"a move from {was} to {to} with its event", partial(move, events=[right]))
        found = seen.action(record.intent.action_id)
        last = seen.events()[-1]
        if (found.status, last.event_type, last.action_id) != (to, kind, found.intent.action_id):
            fail(f"after a move from {was} to {to} the state and the evidence differ")
    waits = make.proposed(store)
    refused(
        store,
        "an action that waits for a question nobody was asked",
        lambda: store.move_action(
            waits.intent.action_id,
            expected=_S.PROPOSED,
            to=_S.WAITING,
            events=[make.told(waits, _S.PROPOSED, _S.WAITING)],
        ),
        ContractViolation,
        about=[waits],
    )
    refused(
        store,
        "a question that is opened by a move to something else",
        lambda: make.move(store, waits, _S.DENIED, item=make.approval(waits)),
        ContractViolation,
        about=[waits],
    )
    review = make.approval(waits, after_the_fact=True)
    refused(
        store,
        "a review with the event of another action",
        lambda: store.save_review(
            review, replace(make.review_opened(review), action_id=other.intent.action_id)
        ),
        ContractViolation,
        about=[waits],
    )
    for name in sorted(ONLY_WITH_ITS_CHANGE):
        refused(
            store,
            f"{name} alone, with no change behind it,",
            partial(store.append, make.event(name, action_id=waits.intent.action_id)),
            ContractViolation,
            about=[waits],
        )
    chain_length(store)
    return "each move was refused without its own event, and went through with it"


@promise("CW-STO-24", "whoever reads the events page by page sees each one once, in order")
def _pages(place: Place) -> str:
    one, two = place.store, place.second()
    total = 30
    for limit, after in ((0, None), (-1, None), (None, -1), (True, None)):
        refused(
            one,
            f"a page with limit={limit} and after={after}",
            partial(one.events, limit=limit, after=after),
            ContractViolation,
        )
    if one.events(after=0, limit=5) != ():
        fail("a page of an empty chain holds something")

    written = threading.Event()

    def write() -> None:
        try:
            for number in range(total):
                draft = make.event(events.RUN_STARTED, run_id=f"run-{number % 2}")
                until_free(partial(one.append, draft))
        finally:
            written.set()

    got: list[EvidenceEvent] = []

    def read() -> None:
        # Every broken store has to come to an end here: one that loses an event as well as
        # one that never gives an empty page.
        while len(got) <= total:
            last = written.is_set()
            page = two.events(after=got[-1].sequence if got else 0, limit=4)
            got.extend(page)
            if last and not page:
                return

    for error in together([write, read]):
        if error is not None:
            fail(f"reading while another writes raised {type(error).__name__}: {_plain(error)}")
    if tuple(got) != one.events():
        fail("the pages together are not the chain: an event is missing, double or out of order")
    if len(one.events(after=0, limit=4)) != 4:
        fail("a page does not hold as many events as its limit allows")
    middle = got[total // 2].sequence
    if one.events(after=middle) != tuple(got[total // 2 + 1 :]):
        fail("after=N does not give everything after N, and only that")
    if one.events(after=got[-1].sequence) != ():
        fail("after the last event there is still something")
    mine = tuple(event for event in got if event.run_id == "run-1" and event.sequence > middle)
    if one.events(run_id="run-1", after=middle, limit=3) != mine[:3]:
        fail("a page of one run is not the next events of that run")
    return f"{total} events came in pages while they were written, each once and in order"


@promise("CW-STO-25", "what is open can be listed, with its age, and who else is there is known")
def _open_actions(place: Place) -> str:
    store = place.store
    if place.durable and not store.alone():
        fail("the only connection to its data is told that somebody else is there")
    seen = place.second()
    if place.durable and (store.alone() or seen.alone()):
        fail("two connections are open and one was told that it is alone, so it may recover")
    records = {status: _brought_to(store, status) for status in _TO}
    again = _brought_to(store, _S.STARTED)
    lines = seen.overview({_S.STARTED})
    if [line.action_id for line in lines] != [
        records[_S.STARTED].intent.action_id,
        again.intent.action_id,
    ]:
        fail("overview() does not list every action of a state, the longest in it first")
    for line in seen.overview(set(ActionStatus)):
        full = seen.action(line.action_id)
        intent = full.intent
        if (line.run_id, line.tenant, line.capability, line.capability_version) != (
            intent.run_id,
            intent.tenant,
            intent.capability,
            intent.capability_version,
        ) or (line.status, line.since) != (full.status, full.updated_at):
            fail("a line of overview() is not what is stored about that action")
    wanted = {records[_S.UNKNOWN].intent.action_id, records[_S.UNVERIFIED].intent.action_id}
    if {line.action_id for line in seen.overview([_S.UNKNOWN, _S.UNVERIFIED])} != wanted:
        fail("overview() of two states is not the actions of both")
    if seen.overview(()) != ():
        fail("overview() of no state lists something")
    return "open actions were listed by age, and a second connection was noticed"

"""The promises about telling: a state and its event go together, and both can be watched."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from typing import Any

from ..contracts.action import ResultClass
from ..contracts.evidence import EventDomain, EvidenceEvent
from ..contracts.risk import RiskTier
from ..contracts.store import ONLY_WITH_ITS_CHANGE, ActionRecord, Store, queued, report
from ..errors import ContractViolation
from ..evidence import events
from ..life import action as life
from . import _store_records as make
from ._store_bench import Place, allowed, chain_length, promise, refused, together, until_free
from .bench import _plain, fail


def _attempt(store: Store, *path: str) -> ActionRecord:
    record = make.proposed(store)
    for kind in path:
        if kind == events.ACTION_STARTED:
            record = make.start(store, record)
        elif kind == events.APPROVAL_REQUESTED:
            record = make.move(store, record, kind, item=make.approval(record))
        else:
            record = make.move(store, record, kind, payload={"verified": None}
                               if kind == events.ACTION_UNVERIFIED else {})
    return record


def _single_delivery(store: Store, seen: Store) -> None:
    """A person's answer settles delivery. Verification still needs the original reply."""
    record = replace(make.action(), tier=RiskTier.R3_CUSTOMER_IMPACT)
    store.create_action(record, [make.proposal(record)])
    make.move(store, make.start(store, record), events.ACTION_UNKNOWN)
    action_id = record.intent.action_id
    pending = seen.action(action_id)
    reply = report(store, pending, given_ref=0)
    if reply.given_ref != 0 or reply != seen.action(action_id):
        fail("observe lost the receipt reference")
    vote = make.event(events.SETTLEMENT, domain=EventDomain.HUMAN, actor="supervisor-1",
                      action_id=action_id, payload={"happened": True})
    store.settle_action(reply, vote, reply.make_receipt(ResultClass.UNKNOWN, None), 1)
    settled = seen.action(action_id)
    if (not settled.accepted_by_person or not settled.verification_pending
            or settled.given_ref != 0):
        fail("settle_action lost the delivery or its pending check")


@promise("CW-STO-23", "no action changes its state without the one event that says so")
def _told(place: Place) -> str:
    store, seen = place.store, place.second()
    _single_delivery(store, seen)
    item = make.action()
    refused(
        store,
        "a new action without its proposal in the evidence",
        lambda: store.create_action(item, []),
        ContractViolation,
        about=[item],
    )
    other = make.proposed(store, run_id="run-other")
    ask, start = events.APPROVAL_REQUESTED, events.ACTION_STARTED
    lost, report = events.ACTION_UNKNOWN, events.ACTION_UNVERIFIED
    cases: list[tuple[tuple[str, ...], str, str, dict[str, Any]]] = [
        ((), ask, "ask", {}), ((), events.POLICY_DENIED, "deny", {}),
        ((ask,), events.ACTION_STALE, "expire", {}),
        ((ask,), events.POLICY_DENIED, "deny", {}),
        ((start,), events.ACTION_SUCCEEDED, "read", {}),
        ((start,), report, "unanswered", {"verified": None}),
        ((start,), lost, "interrupt", {}),
        ((start,), events.ACTION_NOT_EXECUTED, "absent", {}),
    ]
    for reply in lost, report:
        for word, payload in (
            ("pass", {"landed": True, "verified": True}),
            ("delivered_fail", {"landed": True, "verified": False}),
            ("absent", {"landed": False}),
        ):
            cases.append(((start, reply), events.ACTION_RECONCILED, word, payload))
    for path, kind, word, data in cases:
        record = _attempt(store, *path)
        asked = make.approval(record) if kind == ask else None
        right = make.event(kind, action_id=record.intent.action_id,
                           payload={"approval_id": asked.approval_id} if asked else data)
        move: Callable[..., Any] = partial(
            store.move_action, record.intent.action_id, approval=asked, revision=record.revision,
        )
        wrong: list[tuple[str, list[Any]]] = [
            ("no event", []),
            ("an event that tells something else", [replace(right, event_type="app.note")]),
            ("its event twice", [right, right]),
            ("the event of another action", [replace(right, action_id=other.intent.action_id)]),
            ("an event in another run", [replace(right, run_id="run-other")]),
            ("an event of another tenant", [replace(right, tenant="tenant-2")]),
        ]
        if kind == events.ACTION_RECONCILED:
            lie = {"landed": False, "verified": True}
            wrong.append(("an event that says the opposite", [replace(right, payload=lie)]))
        for what, drafts in wrong:
            refused(
                store,
                f"a move after {path} with {word} with {what}",
                partial(move, events=drafts),
                ContractViolation,
                about=[record],
            )
        if report in path and word == "absent":
            # A lookup cannot cancel a report. A signed settlement can.
            refused(store, "a no over a report", partial(move, events=[right]),
                    ContractViolation, about=[record])
            continue
        allowed(f"a move after {path} with {word} with its event", partial(move, events=[right]))
        found = seen.action(record.intent.action_id)
        last = seen.events()[-1]
        if not life.follows(found, word) or (last.event_type, last.action_id) != (
            kind, found.intent.action_id,
        ):
            fail(f"after a move after {path} with {word} the state and the evidence differ")
    waits = make.proposed(store)
    refused(
        store,
        "an action that waits for a question nobody was asked",
        lambda: store.move_action(
            waits.intent.action_id,
            revision=waits.revision,
            events=[make.event(ask, action_id=waits.intent.action_id)],
        ),
        ContractViolation,
        about=[waits],
    )
    refused(
        store,
        "a question that is opened by a move to something else",
        lambda: make.move(store, waits, events.POLICY_DENIED, item=make.approval(waits)),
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

    expected = [
        (n + 1, f"run-{n % 2}", f"clerk-{n}", events.RUN_STARTED) for n in range(total)
    ]
    written = threading.Event()

    def write() -> None:
        try:
            for _, run_id, actor, kind in expected:
                draft = make.event(kind, run_id=run_id, actor=actor)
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
            if len(page) > 4:
                fail("a page does not hold as many events as its limit allows")
            got.extend(page)
            if last and not page:
                return

    for error in together([write, read]):
        if error is not None:
            fail(f"reading while another writes raised {type(error).__name__}: {_plain(error)}")
    observed = [(e.sequence, e.run_id, e.actor, e.event_type) for e in got]
    if observed != expected or tuple(got) != one.events():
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
    start = events.ACTION_STARTED
    records = [_attempt(store, *path) for path in (
        (), (events.APPROVAL_REQUESTED,), (start,), (start, events.ACTION_UNKNOWN),
        (start, events.ACTION_UNVERIFIED),
    )]
    again = _attempt(store, start)
    lines = queued(seen, "dispatch")
    if [line.action_id for line in lines] != [
        records[2].intent.action_id,
        again.intent.action_id,
    ]:
        fail("overview() does not list every action of a state, the longest in it first")
    all_lines = queued(seen, "all")
    expected = [r.intent.action_id for r in (*records, again)]
    if [line.action_id for line in all_lines] != expected:
        fail("overview() of all states missed, repeated or reordered an action")
    for line in all_lines:
        full = seen.action(line.action_id)
        intent = full.intent
        if (line.run_id, line.tenant, line.capability, line.capability_version, line.since) != (
            intent.run_id,
            intent.tenant,
            intent.capability,
            intent.capability_version,
            full.updated_at,
        ) or not life.same_projection(full, line.status, False, line.verification_pending):
            fail("a line of overview() is not what is stored about that action")
    wanted = [r.intent.action_id for r in records[3:]]
    if [line.action_id for line in queued(seen, "lookup")] != wanted:
        fail("overview() of two states is not the actions of both")
    if seen.overview(()) != ():
        fail("overview() of no state lists something")
    scope = (
        "a second connection was noticed" if place.durable else "one connection was tested"
    )
    return f"open actions were listed by age, and {scope}"

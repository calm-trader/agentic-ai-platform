"""The first promises: records, keys, moves, votes, the chain, and what is shared."""

from __future__ import annotations

from contextlib import suppress
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from functools import partial
from typing import Any

from ..contracts.evidence import EventDomain
from ..contracts.human import DecisionOutcome
from ..contracts.identity import DataClass
from ..contracts.store import ActionRecord, Snapshot, Store
from ..errors import ContractViolation, DigestMismatch, PolicyDenied, ReplayDetected
from ..evidence import events
from ..life import action as life
from . import _store_records as make
from ._store_bench import (
    Place,
    allowed,
    both,
    chain_length,
    promise,
    refused,
    together,
    until_free,
    winners,
)
from .bench import _plain, fail


@promise("CW-STO-01", "an action, its events and its envelope are stored together or not at all")
def _create(place: Place) -> str:
    store = place.store
    first = make.action()
    bad = make.event(events.ACTION_PROPOSED, payload={"amount": "40.10"})
    refused(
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
    refused(
        store,
        "a second action with the same envelope",
        lambda: store.create_action(again, [make.proposal(again)]),
        ReplayDetected,
        about=[first, again],
    )
    for one, two in both(place):
        base = make.action()
        rivals = [replace(make.action(), delegation=base.delegation) for _ in range(2)]
        won = winners(
            "two actions with one envelope",
            [
                partial(one.create_action, rivals[0], [make.proposal(rivals[0])]),
                partial(two.create_action, rivals[1], [make.proposal(rivals[1])]),
            ],
            ReplayDetected,
        )
        if won > 1:
            fail("two connections stored two actions with one envelope")
        ids = {r.intent.action_id for r in rivals}
        if sum(a.intent.action_id in ids for a in two.actions()) != 1:
            fail("the envelope race did not leave one stored winner")
    return "a bad event undid the action, and one envelope stored one action"


@promise("CW-STO-02", "an idempotency key has one holder until it is certain nothing happened")
def _key(place: Place) -> str:
    store = place.store

    def holder(key: str) -> ActionRecord | None:
        return store.action_by_key(
            tenant=make.TENANT, capability=make.CAPABILITY, principal_id=make.PERSON, key=key
        )

    for other in ({"tenant": "tenant-2"}, {"principal_id": "clerk-2"}, {"capability": "refund"}):
        make.proposed(store, idempotency_key="k", **other)
    mine, rival = (make.action(idempotency_key="k") for _ in range(2))
    store.create_action(mine, [make.proposal(mine)])
    if holder("k") != mine:
        fail("the key of one person, tenant or capability is mixed up with another's")
    refused(
        store,
        "a second action with a key that is held",
        lambda: store.create_action(rival, [make.proposal(rival)]),
        ContractViolation,
        about=[mine, rival],
    )
    denied = make.move(store, mine, events.POLICY_DENIED)
    if holder("k") is not None:
        fail("a refused action still holds its key")
    store.create_action(rival, [make.proposal(rival)])
    _retry_history(store, denied, rival)
    for number, (one, two) in enumerate(both(place)):
        pair = [make.action(idempotency_key=f"race-{number}") for _ in range(2)]
        won = winners(
            "two actions with one key",
            [
                partial(one.create_action, pair[0], [make.proposal(pair[0])]),
                partial(two.create_action, pair[1], [make.proposal(pair[1])]),
            ],
            ContractViolation,
        )
        if won > 1:
            fail("two connections stored two live actions with one key")
        if holder(f"race-{number}") not in pair:
            fail("the key race did not leave a stored winner")
    return "a held key was refused, also when two callers asked at once"


def _retry_history(store: Store, denied: ActionRecord, rival: ActionRecord) -> None:
    if not store.action_history(denied).retried or store.action_history(rival).retried:
        fail("action_history confused a denied action with its later retry")


@promise("CW-STO-03", "an action moves only from the state the caller saw")
def _move(place: Place) -> str:
    store = place.store
    item = make.action()
    store.create_action(item, [make.proposal(item)])
    action_id = item.intent.action_id
    asked, denial = make.approval(item), make.event(events.POLICY_DENIED, action_id=action_id)
    waits = [make.event(events.APPROVAL_REQUESTED, action_id=action_id,
                        payload={"approval_id": asked.approval_id})]
    wrong: tuple[tuple[str, int, dict[str, Any]], ...] = (
        ("a move from a state the action is not in", item.revision + 1, {"events": [denial]}),
        ("a move the state machine does not have", item.revision,
         {"events": [make.event(events.ACTION_SUCCEEDED, action_id=action_id)]}),
        ("a move that swaps what was judged", item.revision,
         {"events": waits, "approval": asked, "intent": make.action().intent}),
    )
    for what, revision, changes in wrong:
        refused(
            store,
            what,
            partial(store.move_action, action_id, revision=revision, **changes),
            ContractViolation,
            about=[item],
        )
    bad = make.event(events.POLICY_DENIED, action_id=action_id, payload={"amount": "1"})
    refused(
        store,
        "a move with an event that is not allowed",
        lambda: store.move_action(
            action_id, revision=item.revision, events=[bad]
        ),
        ContractViolation,
        about=[item],
    )
    for number, (one, two) in enumerate(both(place)):
        raced = make.action()
        # A refused action cannot wait, but a waiting one can be refused. A store that
        # compares too early is caught in that order only, so the two take turns.
        ends = (events.APPROVAL_REQUESTED, events.POLICY_DENIED)
        first, last = ends if number % 2 else reversed(ends)
        one.create_action(raced, [make.proposal(raced)])

        won = winners(
            "two moves of one action",
            [
                partial(
                    make.move,
                    store,
                    raced,
                    to,
                    item=make.approval(raced) if to == events.APPROVAL_REQUESTED else None,
                )
                for store, to in ((one, first), (two, last))
            ],
            ContractViolation,
            ReplayDetected,
        )
        if won > 1:
            fail("two connections both moved one action from the same state")
        if not life.follows(two.action(raced.intent.action_id), "ask", "deny"):
            fail("the move race did not leave a stored winner")
    return "stale, unlisted and rewriting moves were refused, and one of two rivals won"


@promise("CW-STO-04", "a vote counts once, for exactly what was shown")
def _votes(place: Place) -> str:
    store = place.store
    item, approval = make.waiting(store)
    vote = make.vote(approval)
    for other in (replace(vote, action_digest="sha256:0"), replace(vote, packet_digest="sha256:0")):
        refused(
            store,
            "a vote about something else",
            partial(store.add_vote, other, make.vote_cast(approval)),
            DigestMismatch,
            about=[item],
        )
    no = DecisionOutcome.DENIED
    for what, event in (
        ("with the event of another person's vote", make.vote_cast(approval, "supervisor-2")),
        ("yes, with an event that says no", make.vote_cast(approval, outcome=no)),
        ("with an event that tells no vote", make.event(events.RUN_STARTED)),
    ):
        refused(
            store,
            f"a vote {what},",
            partial(store.add_vote, vote, event),
            ContractViolation,
            about=[item],
        )
    store.add_vote(vote, make.vote_cast(approval))
    refused(
        store,
        "a second vote of the same person",
        lambda: store.add_vote(make.vote(approval), make.vote_cast(approval)),
        ContractViolation,
        about=[item],
    )
    back, votes, spent = place.second().approval(approval.approval_id)
    if (back, votes, spent) != (approval, (vote,), False):
        fail("an approval and its votes do not come back as they were stored")
    _denial(store, place.second())
    return "one vote per person was kept, with its signature, and a vote on other text refused"


def _denial(store: Store, seen: Store) -> None:
    item, approval = make.waiting(store)
    no = make.cast(store, approval, "supervisor-1", outcome=DecisionOutcome.DENIED)
    denied = seen.action(item.intent.action_id)
    if seen.approval_snapshot(approval.approval_id) != ((approval, (no,), False), denied):
        fail("approval_snapshot did not show the vote and its action together")
    later = make.proposed(store, run_id="run-again", resource=item.intent.resource)
    if seen.denials(later.intent) != ((denied, no),) or seen.denials(make.proposed(store).intent):
        fail("denials missed an earlier no or included one for another resource")
    if (seen.refusal(item.intent, item.request_tag) != denied
            or seen.refusal(later.intent, later.request_tag) is not None):
        fail("refusal did not find the no in its own run alone")


@promise("CW-STO-05", "all connections write one chain of events")
def _one_chain(place: Place) -> str:
    one, two = place.store, place.second()
    each = 12

    def write(store: Store, run_id: str) -> None:
        for number in range(each):
            draft = make.event(events.RUN_STARTED, run_id=run_id, actor=f"writer-{number}")
            until_free(partial(store.append, draft))

    for error in together([lambda: write(one, "run-a"), lambda: write(two, "run-b")]):
        if error is not None:
            fail(f"writing at the same time raised {type(error).__name__}: {_plain(error)}")
    for store in (one, two):
        if (length := chain_length(store)) != 2 * each:
            fail(f"{2 * each} events were written and {length} are in the chain")
        for run_id in ("run-a", "run-b"):
            rows = store.events(run_id=run_id)
            if [item.actor for item in rows] != [f"writer-{n}" for n in range(each)]:
                fail("the chain is missing writes or has them out of order")
            if rows != tuple(item for item in store.events() if item.run_id == run_id):
                fail("events(run_id=...) is not what the chain holds for that run")
        if store.snapshot(records=True) != Snapshot(store.head(), store.events()):
            fail("snapshot differs from the head and events after both writers finished")
    return f"{2 * each} events from two writers form one chain, recomputed here"


@promise("CW-STO-06", "protected detail is kept apart, and each read of it is an event")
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
    refused(
        store,
        "a read without a reason",
        partial(store.protected, ref, reader=make.AUDITOR, reason=" "),
        ContractViolation,
    )
    stranger = replace(make.AUDITOR, id="auditor-2", tenant="tenant-2")
    with suppress(ContractViolation):
        store.protected(ref, reader=stranger, reason="audit")
        fail("a read by somebody of another tenant was accepted")
    tried = store.events()[-1]
    if (tried.event_type, tried.actor, tried.tenant) != (
        events.POLICY_DENIED,
        "auditor-2",
        make.TENANT,
    ):
        fail("a read by somebody of another tenant was refused and left no event")
    if store.protected(ref, reader=make.AUDITOR, reason="case 7") != {"note": "synthetic-detail"}:
        fail("protected detail does not come back as it was stored")
    read = store.events()[-1]
    if (read.event_type, read.actor, read.subject_ref) != (
        events.PROTECTED_READ,
        "auditor-1",
        make.SUBJECT,
    ):
        fail("a read of protected detail left no event with the reader and the person")
    return "detail stayed out of the open events, and the read was recorded"


@promise("CW-STO-07", "a switch and a run's labels are seen by every connection")
def _shared_state(place: Place) -> str:
    one, two = place.store, place.second()
    scopes = ["all", f"capability:{make.CAPABILITY}"]
    if two.switched_off(scopes) is not None:
        fail("a new store has something switched off")
    refused(
        one,
        "a switch with a misspelled scope, which would stop nothing",
        lambda: one.set_switch("capabilty:pay", off=True, by="on-call", reason="drill"),
        ContractViolation,
    )
    one.set_switch(scopes[1], off=True, by="on-call", reason="drill")
    if two.switched_off(scopes) != scopes[1]:
        fail("a switch set on one connection does not stop another")
    change = one.events()[-1:]
    if [(item.event_type, item.actor) for item in change] != [(events.SWITCH_CHANGED, "on-call")]:
        fail("a switch was changed and no event says by whom")
    named = "tenant:Two Words"
    one.set_switch(named, off=True, by="on-call", reason="drill")
    if two.switched_off([named]) != named:
        fail("a tenant whose id has a space cannot be stopped")
    one.set_switch("tenant:Two_Words", off=True, by="on-call", reason="drill")
    shown = [item.payload["scope"] for item in one.events()[-2:]]
    if len(set(shown)) != 2 or named in shown:
        fail("the events of two switches read the same, and their scopes are not")
    for scope in (named, "tenant:Two_Words"):
        two.set_switch(scope, off=False, by="on-call", reason="drill over")
        if one.switched_off([scope]) is not None:
            fail("the switch of a tenant whose id has a space cannot be lifted")
    one.set_switch("all", off=True, by="on-call", reason="drill")
    if [two.switched_off(order) for order in (scopes, scopes[::-1])] != ["all", scopes[1]]:
        fail("switched_off does not name the first of the scopes that is off")
    one.set_switch("all", off=False, by="on-call", reason="drill over")
    two.set_switch(scopes[1], off=False, by="on-call", reason="drill over")
    if one.switched_off(scopes) is not None:
        fail("a switch lifted on one connection still stops another")
    for number, (left, right) in enumerate(both(place)):
        run_id = f"run-{number}"
        # A lost update here would let a run send what it has read.
        winners(
            "two labels for one run",
            [
                partial(until_free, partial(left.add_run_labels, run_id, frozenset({"a"}))),
                partial(until_free, partial(right.add_run_labels, run_id, frozenset({"b"}))),
            ],
        )
        if left.add_run_labels(run_id, frozenset()) != {"a", "b"}:
            fail("a label added at the same moment as another was lost")
    if one.add_run_labels("run-other", frozenset()):
        fail("one run has the labels of another")
    for number, (left, right) in enumerate(both(place)):
        run_id = f"run-{number}"
        low, high = DataClass.CONFIDENTIAL, DataClass.REGULATED
        winners(
            "two classes for one run",
            [
                partial(until_free, partial(left.raise_run_class, run_id, high)),
                partial(until_free, partial(right.raise_run_class, run_id, low)),
            ],
        )
        if {left.raise_run_class(run_id), right.raise_run_class(run_id, low)} != {high}:
            fail("a run forgot the highest class it has read")
    if one.raise_run_class("run-other") is not DataClass.PUBLIC:
        fail("one run has the class of another")
    _read_marks(one, two)
    return "both callers saw the switch, and no label was lost"


def _read_marks(store: Store, seen: Store) -> None:
    caller = make.action(run_id="run-read").delegation
    body = caller.body
    store.use_default_retention("standard", tag=make.SIGNER.tag)
    store.bind_clock(body.audience, lambda: body.issued_at)
    start = make.event(events.DELEGATION_MINTED, run_id=body.run_id,
                       subject_ref=make.SUBJECT, domain=EventDomain.IDENTITY)
    store.begin_run(start, caller, release=None)
    if not seen.events(run_id=body.run_id):
        fail("begin_run did not record the delegation")
    if not seen.owns_run(body.run_id, body.audience) or seen.owns_run(body.run_id, "other"):
        fail("owns_run did not distinguish this app from another")
    read = make.event(events.MEMORY_READ, run_id=body.run_id, domain=EventDomain.MEMORY,
                      subject_ref=make.SUBJECT, payload={"returned_count": 1})
    labels, level = frozenset({"account"}), DataClass.RESTRICTED
    commit = partial(store.commit_read, (caller, None), read, labels=labels,
                     level=level, personal=True, reader=None)
    allowed("a read with a bound clock", commit)
    if [e.event_type for e in seen.events(run_id=body.run_id)] != [
        events.DELEGATION_MINTED, events.MEMORY_READ,
    ]:
        fail("commit_read did not record the read")
    store.bind_clock(body.audience, lambda: body.expires_at)
    tick = timedelta(seconds=1)
    store.bind_clock(body.audience, lambda: body.issued_at + tick)
    refused(store, "a read after expiry on the bound clock", commit, PolicyDenied, code="expired")
    store.swap_run(body.run_id, {}, was=None,
                   event=make.event(events.RUN_FINISHED, run_id=body.run_id))
    another = events.subject_ref(make.SIGNER, tenant=body.tenant, subject="customer-2")
    marks = partial(seen.marks_since, body.tenant, make.PERSON)
    if (marks(make.SUBJECT, body.issued_at) != (labels, level)
            or marks(None, body.issued_at) != (labels, level)
            or marks(another, body.issued_at) != (frozenset(), DataClass.PUBLIC)
            or seen.marks_since(body.tenant, "other", None, body.issued_at)
            != (frozenset(), DataClass.PUBLIC)):
        fail("marks_since lost a completed run's read or gave it to another person")


@promise("CW-STO-08", "everything is still there after a restart")
def _restart(place: Place) -> str:
    store = place.store
    waits, approval = make.waiting(store, idempotency_key="k")
    item, other = store.action(waits.intent.action_id), make.action()
    vote = make.vote(approval)
    store.add_vote(vote, make.vote_cast(approval))
    store.set_switch("all", off=True, by="on-call", reason="drill")
    state = {"step": 3, "total": Decimal("1.10"), "at": item.created_at}
    store.swap_run(make.RUN, state, was=None)
    store.add_run_labels(make.RUN, frozenset({"account"}))
    store.raise_run_class(make.RUN, DataClass.RESTRICTED)
    before = store.events()
    store = place.restart()
    kept = {
        "an action": store.action(item.intent.action_id) == item,
        "an approval and its vote": store.approval(approval.approval_id)
        == (approval, (vote,), False),
        "a switch": store.switched_off(["all"]) == "all",
        "a checkpoint with its types": store.load_run(make.RUN) == state,
        "the labels of a run": store.add_run_labels(make.RUN, frozenset()) == {"account"},
        "the class a run has read": store.raise_run_class(make.RUN) is DataClass.RESTRICTED,
        "the events": store.events() == before,
    }
    if lost := [what for what, there in kept.items() if not there]:
        fail(f"after a restart these are gone or changed: {', '.join(lost)}")
    refused(
        store,
        "a key that was held before the restart",
        lambda: store.create_action(
            replace(other, intent=replace(other.intent, idempotency_key="k")),
            [make.proposal(other)],
        ),
        ContractViolation,
        about=[item],
    )
    reused = replace(other, delegation=item.delegation)
    refused(
        store,
        "an envelope that was used before the restart",
        lambda: store.create_action(reused, [make.proposal(reused)]),
        ReplayDetected,
        about=[item],
    )
    chain_length(store)
    return "a new connection found the actions, votes, keys, switches, runs and chain"

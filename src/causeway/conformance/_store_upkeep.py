"""The promises about runs, open approvals, a platform's start, disposal and lists."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from functools import partial
from typing import Any

from ..contracts.evidence import EventDomain
from ..contracts.human import ApprovalItem, DecisionOutcome
from ..contracts.store import ENDED_RUNS, ActionRecord, ActionStatus, EventDraft, Store
from ..errors import (
    ApprovalRequired,
    ContractViolation,
    DigestMismatch,
    PolicyDenied,
    ReplayDetected,
)
from ..evidence import events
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

CANARY = "account-of-nobody"
"""Text that disposal has to remove."""


@promise("CW-STO-16", "a run that has ended stays ended")
def _ended(place: Place) -> str:
    store, other = place.store, place.second()
    if store.load_run("run-nobody") is not None:
        fail("a run that was never saved has a checkpoint")
    for status in sorted(ENDED_RUNS):
        run_id, end = f"run-{status}", {"status": status, "step": 2}
        store.save_run(run_id, {"status": "running", "step": 1})
        other.save_run(run_id, end)
        for late in ({"status": "running", "step": 3}, {"status": "cancelled", "step": 3}):
            refused(
                store,
                f"a checkpoint of a run that is {status}",
                partial(store.save_run, run_id, late),
                ContractViolation,
            )
        if store.load_run(run_id) != end:
            fail(f"a run that was {status} was written over")
    for number, (one, two) in enumerate(both(place)):
        run_id = f"run-raced-{number}"
        one.save_run(run_id, {"status": "running", "step": 1})
        said = together(
            [
                partial(until_free, partial(one.save_run, run_id, {"status": "running"})),
                partial(until_free, partial(two.save_run, run_id, {"status": "cancelled"})),
            ]
        )
        for error in said:
            if error is not None and not isinstance(error, ContractViolation):
                fail(f"two checkpoints at once raised {type(error).__name__}: {_plain(error)}")
        # A checkpoint may come before the end of the run. It may not undo it.
        if said[1] is not None or (two.load_run(run_id) or {}).get("status") != "cancelled":
            fail("a run was cancelled, and a checkpoint from another process brought it back")
    return "no later checkpoint brought a run back, also when both came at once"


@promise("CW-STO-17", "an approval is open for as long as its action can use it")
def _open_items(place: Place) -> str:
    store, other = place.store, place.second()
    item = make.action()
    unknown = make.approval(item, after_the_fact=True)
    refused(
        store,
        "a review of an action that is not stored",
        lambda: make.review(store, unknown),
        ContractViolation,
    )
    store.create_action(item, [make.proposal(item)])
    wrong = make.approval(item, action_digest="sha256:0")
    refused(
        store,
        "an approval with the digest of another action",
        lambda: make.move(store, item, ActionStatus.WAITING, item=wrong),
        DigestMismatch,
        about=[item],
    )
    first, later = make.approval(item), make.proposed(store)
    second = make.approval(later)
    second = replace(second, requirement=replace(second.requirement, queue="privacy"))
    make.move(store, item, ActionStatus.WAITING, item=first)
    taken = replace(second, approval_id=first.approval_id)
    refused(
        store,
        "a second approval with an id that is taken",
        lambda: make.move(store, later, ActionStatus.WAITING, item=taken),
        ContractViolation,
        about=[later],
    )
    make.move(store, later, ActionStatus.WAITING, item=second)
    refused(
        store,
        "an approval that was opened without its action waiting for it",
        lambda: store.save_review(make.approval(item), make.review_opened(first)),
        ContractViolation,
        about=[item],
    )
    if other.approvals() != (first, second) or other.approvals(queue="privacy") != (second,):
        fail("approvals() does not list the open items, oldest first and by queue")
    make.move(store, item, ActionStatus.DENIED, was=ActionStatus.WAITING)
    begun, spent = make.waiting(store, "supervisor-1")
    make.start(store, begun, spent)
    if other.approvals() != (second,):
        fail("approvals() lists an item whose action is over")
    for closed in (first, spent):
        refused(
            other,
            "a vote on an item that closed with its action",
            partial(make.cast, other, closed, "supervisor-2"),
            ContractViolation,
            ReplayDetected,
            about=[item, begun],
        )
    refused(
        store,
        "a review of an action that was called off",
        lambda: make.review(store, make.approval(item, after_the_fact=True)),
        ContractViolation,
        about=[item],
    )
    make.finish(store, begun, ActionStatus.SUCCEEDED)
    review = make.approval(begun, after_the_fact=True)
    make.review(store, review)
    if other.approvals() != (second, review):
        fail("a review after the fact is not open, and it is about something that is over")
    make.cast(other, review, "supervisor-2")

    # Opened just before a start that then failed. Nothing ran, so nobody has to review it.
    called_off = make.proposed(store)
    nothing = make.approval(called_off, after_the_fact=True)
    make.review(store, nothing)
    make.move(store, called_off, ActionStatus.DENIED)
    if nothing in other.approvals():
        fail("a review is still open, and its action was called off before it started")
    refused(
        other,
        "an answer to a review of an action that never started",
        partial(make.cast, other, nothing, "supervisor-2"),
        ContractViolation,
        about=[called_off],
    )
    return "items closed with their action, and a review after the fact stayed open"


@promise("CW-STO-18", "a platform does not start on rules or keys that contradict the evidence")
def _platform_start(place: Place) -> str:
    store, other = place.store, place.second()

    def begins(*packs: str, tag: str = "tag-1") -> EventDraft:
        return EventDraft(
            domain=EventDomain.POLICY,
            event_type=events.PLATFORM_STARTED,
            run_id=events.PLATFORM,
            tenant=events.PLATFORM,
            actor="platform",
            payload={"policy_packs": list(packs), "tag_key_check": tag},
        )

    store.append(begins("core@1=sha256:a", "pay@1=sha256:b"))
    other.append(begins("core@1=sha256:a", "pay@2=sha256:c"))
    refused(
        store,
        "a start with a policy pack that changed and kept its label",
        lambda: store.append(begins("pay@2=sha256:d")),
        ContractViolation,
    )
    refused(
        store,
        "a start with another tag key, which would recognise no repeat,",
        lambda: store.append(begins("core@1=sha256:a", tag="tag-2")),
        ContractViolation,
    )
    for number, (one, two) in enumerate(both(place)):
        won = winners(
            "two starts with one label for two packs",
            [
                partial(one.append, begins(f"new@{number}=sha256:a")),
                partial(two.append, begins(f"new@{number}=sha256:b")),
            ],
            ContractViolation,
        )
        if won > 1:
            fail("two platforms started with one label for two different policy packs")
    # The start and the retention it brings are one transaction.
    refused(
        store,
        "a start with its retention, on a policy pack that changed and kept its label",
        lambda: store.use_default_retention("seven_years", start=begins("pay@2=sha256:d")),
        ContractViolation,
    )
    before = make.event("app.note", run_id="run-before")
    if store.append(before).retention_class == "seven_years":
        fail("a start that was refused changed the default retention")
    store.use_default_retention("seven_years", days={"seven_years": 2555}, start=begins())
    if other.events()[-1].event_type != events.PLATFORM_STARTED:
        fail("a start that brought its retention is not on record")
    if other.append(before).retention_class != "seven_years":
        fail("a start is on record, and its retention is not in force")
    chain_length(store)
    return "one label kept one meaning, also when two platforms started at once"


@promise("CW-STO-19", "disposal removes what is due, keeps what is not, and leaves its trace")
def _disposal(place: Place) -> str:
    store = place.store
    store.use_default_retention("standard")
    now = make.now()
    person = events.subject_ref(make.SIGNER, tenant=make.TENANT, subject="customer-2")

    def done(run_id: str, *, about: str = make.SUBJECT, **changes: Any) -> ActionRecord:
        """An action that was approved and has succeeded, in a run that is over."""
        last = changes.pop("last", {})
        record = replace(
            make.action(
                run_id=run_id,
                resource=CANARY,
                arguments={"amount": Decimal("40.10"), "to": CANARY},
                **changes,
            ),
            resource_tag="resource-tag",
            written={"to": CANARY},
        )
        store.create_action(record, [make.proposal(record, subject_ref=about)])
        approval = make.approval(record)
        make.move(store, record, ActionStatus.WAITING, item=approval)
        make.cast(store, approval, "supervisor-1", rationale=CANARY)
        make.start(store, record, approval)
        make.finish(store, record, ActionStatus.SUCCEEDED, **last)
        store.save_run(run_id, {"status": "completed", "to": CANARY})
        return record

    due = done("run-due", capability="add_payee", principal_id="clerk-9", idempotency_key="k")
    kept = {
        "kept under another class": done("run-long", last={"retention_class": "long"}),
        "in a run on hold": done("run-held"),
        "about a person on hold": done("run-person", about=person),
        "an emergency nobody reviewed": done("run-emergency"),
        "not settled": make.proposed(store, run_id="run-open", resource=CANARY),
    }
    make.review(store, make.approval(kept["an emergency nobody reviewed"], after_the_fact=True))
    hold = partial(store.set_hold, authority="counsel")
    hold(hold_id="hold-1", active=True, run_id="run-held")
    hold(hold_id="hold-2", active=True, run_id="run-held")
    hold(hold_id="hold-3", active=True, subject_ref=person)
    if [event.event_type for event in store.events()[-3:]] != [events.HOLD_SET] * 3:
        fail("a legal hold was set and no event says so")
    if {event.retention_class for event in store.events()} != {"standard"}:
        fail("an event that no rule gave a class does not have the default one")
    if store.action(due.intent.action_id).retention_class != "standard":
        fail("an action that no rule gave a class does not have the default one")
    turned_down = replace(make.action(run_id="run-refused"), retention_class="long")
    store.create_action(turned_down, [make.proposal(turned_down)])
    make.move(store, turned_down, ActionStatus.DENIED)
    if store.action(turned_down.intent.action_id).retention_class != "long":
        fail("a refused action lost the class that it was stored with")

    before = {what: _content(place, record) for what, record in kept.items()}
    dispose = partial(store.dispose, retention_class="standard", authority="schedule-3")
    head = store.head()
    if dispose(before=now - timedelta(days=1)) or store.head() != head:
        fail("a disposal removed what settled after the date it was given")
    later = now + timedelta(hours=1)
    if dispose(before=later) < 1:
        fail("a disposal of what is due says that it removed nothing")

    if store.action(due.intent.action_id).written:
        fail("a disposed action still has the arguments as the agent wrote them")
    if store.action(due.intent.action_id).request_tag != due.request_tag:
        fail("a disposed action lost the tag of what the agent wrote: keep it with the key")
    text = repr(_content(place, due))
    if CANARY in text:
        fail("the content of an action, its approval, its evidence or its run is still there")
    blank = store.action(due.intent.action_id)
    if (blank.redacted, blank.status, blank.action_digest) != (
        True,
        ActionStatus.SUCCEEDED,
        due.intent.digest,
    ):
        fail("a disposed action does not say so, or lost its status or its digest")
    trace = store.events()[-1]
    if (trace.event_type, trace.actor) != (events.PROTECTED_DISPOSED, "schedule-3"):
        fail("a disposal left no event with the authority behind it")
    for what, record in kept.items():
        if _content(place, record) != before[what]:
            fail(f"a disposal touched an action that is {what}")
    chain_length(store)
    if dispose(before=later):
        fail("a second disposal removed something again")

    # What disposal must not make possible.
    repeat = make.action(**_same_key(due))
    refused(
        store,
        "a repeat of a key whose action was disposed of",
        lambda: store.create_action(repeat, [make.proposal(repeat)]),
        ContractViolation,
        about=[due],
    )
    payment = replace(make.action(resource=CANARY), resource_tag="resource-tag")
    store.create_action(payment, [make.proposal(payment)])
    behind = store.people_behind(payment.intent.action_id, frozenset({"add_payee"}))
    if behind != {"clerk-9", "supervisor-1"}:
        fail("whoever set up a payee is forgotten once that was disposed of")
    hold(hold_id="hold-1", active=False, run_id="run-held")
    if dispose(before=later):
        fail("one of two holds was lifted, and the run was disposed of")
    hold(hold_id="hold-2", active=False, run_id="run-held")
    if not dispose(before=later):
        fail("a run stays on hold after every hold on it was lifted")
    limited = make.proposed(store, principal_id="clerk-limit")
    day = make.limit(limited, max_amount=Decimal(100), window=timedelta(days=1))
    make.start(store, limited, limits=(day,))
    make.finish(store, limited, ActionStatus.SUCCEEDED)
    refused(
        store,
        "a disposal inside the longest limit window, which would make room under the limit,",
        lambda: dispose(before=later),
        ContractViolation,
        about=[limited],
    )
    for days, why in ((2, "before its shortest time"), (None, "that nobody gave a time")):
        store.use_default_retention("standard", days={"standard": days})
        refused(
            store,
            f"a disposal of a class {why}",
            lambda: dispose(before=make.now() - timedelta(days=1, hours=1)),
            ContractViolation,
            about=[limited],
        )
    chain_length(store)
    return "content went and ids stayed, holds and limits were kept, and the chain holds"


def _same_key(record: ActionRecord) -> dict[str, Any]:
    names = ("tenant", "capability", "principal_id", "idempotency_key")
    return {name: getattr(record.intent, name) for name in names}


def _content(place: Place, record: ActionRecord) -> tuple[Any, ...]:
    """All that the store still has about one action, read as everybody else would."""
    store, intent = place.store, record.intent
    details: list[Any] = []
    asked: list[Any] = []
    for event in store.events(run_id=intent.run_id):
        # Reading is recorded too, so what a read left behind is not read again.
        if event.event_type == events.PROTECTED_READ:
            continue
        if event.protected_ref is not None:
            with suppress(ContractViolation):  # disposed of
                details.append(
                    store.protected(event.protected_ref, reader=make.AUDITOR, reason="a check")
                )
        if (approval_id := event.payload.get("approval_id")) is not None:
            asked.append(store.approval(approval_id))
    return store.action(intent.action_id), asked, details, store.load_run(intent.run_id)


@promise("CW-STO-20", "lists are complete and oldest first, and an unknown id is an error")
def _lists(place: Place) -> str:
    store, other = place.store, place.second()
    changes: tuple[dict[str, str], ...] = (
        {"resource": "account-1"},
        {"resource": "account-2"},
        {"resource": "account-1", "tenant": "tenant-2"},
        {"resource": "account-1"},
    )
    items = [make.action(**change) for change in changes]
    for item in items:
        store.create_action(item, [make.proposal(item)])
    begun = make.start(store, items[3])
    asked: tuple[tuple[dict[str, Any], list[ActionRecord]], ...] = (
        ({}, [*items[:3], begun]),
        ({"tenant": "tenant-2"}, [items[2]]),
        ({"resource": "account-1", "tenant": make.TENANT}, [items[0], begun]),
        ({"status": ActionStatus.STARTED}, [begun]),
        ({"status": ActionStatus.UNKNOWN}, []),
    )
    for filters, wanted in asked:
        if list(other.actions(**filters)) != wanted:
            fail(f"actions({', '.join(filters)}) is not every such action, oldest first")
    calls: tuple[tuple[str, Callable[[str], object]], ...] = (
        ("action", other.action),
        ("approval", other.approval),
    )
    for name, call in calls:
        refused(other, f"an unknown {name}", partial(call, "nobody"), ContractViolation)
    one = store.append(make.event(events.RUN_STARTED, run_id="run-2", subject_ref=make.SUBJECT))
    store.append(make.event(events.RUN_STARTED, run_id="run-3"))
    if other.events(subject_ref=make.SUBJECT)[-1:] != (one,) or other.events(run_id="run-2") != (
        one,
    ):
        fail("events() does not find what was recorded about one person, or one run")
    return "every filter found what it should, from another connection"


@promise("CW-STO-21", "of two that save from one checkpoint of a run, one is told to load it again")
def _swap(place: Place) -> str:
    store, other = place.store, place.second()

    def refused_quietly(what: str, state: dict[str, Any], was: dict[str, Any] | None) -> None:
        """``False`` and nothing changed. It is an answer here, and not an error."""
        before = other.load_run("run-1")
        if store.swap_run("run-1", state, was=was) is not False:
            fail(f"{what} was accepted")
        if other.load_run("run-1") != before:
            fail(f"{what} was refused, but it left something behind")

    first = {"status": "running", "spent": Decimal("1.10"), "at": make.now()}
    second = {**first, "spent": Decimal("2.20")}
    refused_quietly("a swap of a checkpoint that does not exist", second, first)
    if store.swap_run("run-1", first, was=None) is not True or other.load_run("run-1") != first:
        fail("the first checkpoint of a run was not saved")
    refused_quietly("a first checkpoint where there is one", second, None)
    # As a caller has it: loaded, with its types, and in whatever order the keys came.
    loaded = dict(reversed(list((other.load_run("run-1") or {}).items())))
    if store.swap_run("run-1", second, was=loaded) is not True or other.load_run("run-1") != second:
        fail("a swap from the checkpoint that is stored was not saved")
    refused_quietly("a swap from an older checkpoint", first, first)

    for status in sorted(ENDED_RUNS):
        run_id, end = f"run-{status}", {"status": status}
        other.save_run(run_id, end)
        for was in (end, None):
            refused(
                store,
                f"a swap in a run that is {status}",
                partial(store.swap_run, run_id, {"status": "running"}, was=was),
                ContractViolation,
            )
        if other.load_run(run_id) != end:
            fail(f"a run that was {status} was written over")

    for number, (one, two) in enumerate(both(place)):
        run_id = f"run-raced-{number}"
        for was in (None, {"by": "nobody"}):
            if was is not None:
                run_id += "-again"
                one.save_run(run_id, was)
            _race(run_id, was, one, two)
    # The end of a run and the event that says why go together.
    going, over = {"status": "running"}, {"status": "completed"}
    store.save_run("run-over", going)
    note = make.event(events.RUN_FINISHED, run_id="run-over")
    if store.swap_run("run-over", over, was=first, event=note) or other.events(run_id="run-over"):
        fail("a swap was refused, and its event is on record")
    unfit = make.event(events.RUN_FINISHED, run_id="run-over", payload={"note": "not allowed"})
    refused(
        store,
        "a swap with an event that cannot be recorded",
        lambda: store.swap_run("run-over", over, was=going, event=unfit),
        ContractViolation,
    )
    if other.load_run("run-over") != going:
        fail("a swap was saved without its event")
    store.swap_run("run-over", over, was=going, event=note)
    if len(other.events(run_id="run-over")) != 1:
        fail("a swap was saved, and its event is not on record")
    return "only the stored checkpoint could be replaced, and one of two rivals did it"


def _race(run_id: str, was: dict[str, str] | None, *stores: Store) -> None:
    """Every store saves from ``was`` at once. The answers must name the one that is stored."""
    told: dict[str, bool] = {}

    def swap(store: Store, name: str) -> None:
        told[name] = store.swap_run(run_id, {"by": name}, was=was)

    calls = [
        partial(until_free, partial(swap, store, f"server-{number}"))
        for number, store in enumerate(stores)
    ]
    for error in together(calls):
        if error is not None:
            fail(f"two swaps at once raised {type(error).__name__}: {_plain(error)}")
    won = [name for name, saved in told.items() if saved]
    if len(won) != 1:
        fail(f"{len(won)} of two connections were told that they saved from the same checkpoint")
    if stores[0].load_run(run_id) != {"by": won[0]}:
        fail("the checkpoint that is stored is not that of the connection told that it saved")


@promise("CW-STO-22", "a yes can be taken back, or renewed once it lapsed, and nothing else")
def _renewed(place: Place) -> str:
    store, other = place.store, place.second()
    hour, tick = timedelta(hours=1), timedelta(microseconds=1)
    who = "supervisor-1"

    def not_again(what: str, item: ApprovalItem, **again: Any) -> None:
        refused(
            store,
            what,
            partial(make.cast, store, item, who, **again),
            ContractViolation,
            ReplayDetected,
        )

    action, item = make.waiting(store, quorum=2)
    lapses = make.now() + hour
    first = make.cast(other, item, who, expires_at=lapses)
    before = {"decided_at": lapses - tick, "expires_at": lapses + hour}
    not_again("a second yes while the first one stands", item, **before)
    second = allowed(
        "a renewal from the moment the first yes lapsed",
        partial(make.cast, store, item, who, decided_at=lapses, expires_at=lapses + hour),
    )
    if other.approval(item.approval_id)[1] != (first, second):
        fail("a renewed yes and the one before it do not both come back, in the order cast")
    not_again(
        "a third yes while the second one stands",
        item,
        decided_at=lapses + tick,
        expires_at=lapses + hour,
    )
    # The second moment is that of a machine whose clock is a little behind. Both are good there.
    for at in (lapses, lapses - tick):
        refused(
            store,
            "a start with one person who renewed, where two people are needed,",
            partial(make.start, store, action, item, at=at),
            ApprovalRequired,
            about=[action],
        )
    make.cast(other, item, "supervisor-2", expires_at=lapses + hour)
    allowed(
        "a start with a renewed yes and one of somebody else",
        lambda: make.start(store, action, item, at=lapses),
    )

    regretted, asked = make.waiting(store, resource="account-7")
    make.cast(store, asked, who, expires_at=lapses)
    allowed(
        "a no that takes back a yes while it stands",
        partial(make.cast, other, asked, who, outcome=DecisionOutcome.DENIED, **before),
    )
    refused(
        store,
        "a start after the yes was taken back",
        partial(make.start, store, regretted, asked, at=lapses - tick),
        PolicyDenied,
        about=[regretted],
    )
    not_again("a yes after the yes was taken back", asked, **before)

    late = {"decided_at": lapses + hour, "expires_at": lapses + 2 * hour}
    _, denied = make.waiting(store, resource="account-8")
    make.cast(other, denied, who, outcome=DecisionOutcome.DENIED, expires_at=lapses)
    not_again("a yes after a no", denied, **late)
    done = make.proposed(store)
    make.start(store, done)
    make.finish(store, done, ActionStatus.SUCCEEDED)
    review = make.approval(done, after_the_fact=True)
    make.review(store, review)
    make.cast(other, review, who, expires_at=lapses)
    not_again("a second answer to a review after the fact", review, **late)

    for one, two in both(place):
        _, raced = make.waiting(one)
        make.cast(one, raced, who, expires_at=lapses)
        said = together(
            [
                partial(until_free, partial(make.cast, each, raced, who, **late))
                for each in (one, two)
            ]
        )
        for error in said:
            if error is not None and not isinstance(error, (ContractViolation, ReplayDetected)):
                fail(f"two renewals at once raised {type(error).__name__}: {_plain(error)}")
        if said.count(None) != 1 or len(one.approval(raced.approval_id)[1]) != 2:
            fail(f"{said.count(None)} of two renewals of one yes were kept, and not one")
    # They looked when no vote was on file, and one came since. A no may follow a yes, but
    # not from somebody who opened the packet once.
    _, item = make.waiting(store, who, quorum=2)
    newer = make.vote(item, who, outcome=DecisionOutcome.DENIED)
    refused(
        store,
        "a vote of a person who voted since the caller looked",
        lambda: store.add_vote(
            newer, make.vote_cast(item, who, DecisionOutcome.DENIED), cast_before=0
        ),
        ReplayDetected,
    )
    return "a yes was renewed from the moment it lapsed, and one person stayed one person"

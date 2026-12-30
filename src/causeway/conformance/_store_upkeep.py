"""The promises about runs, open approvals, a platform's start, disposal and lists."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from functools import partial
from typing import Any

from ..canonical import canonical_json
from ..contracts.evidence import EventDomain
from ..contracts.human import ApprovalItem, DecisionOutcome
from ..contracts.store import ActionRecord, ActionStatus, EventDraft, Store
from ..errors import (
    ApprovalRequired,
    ContractViolation,
    DigestMismatch,
    PolicyDenied,
    ReplayDetected,
)
from ..evidence import events
from ..life import action as life
from ..life.run import RunStatus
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

_END = {RunStatus.COMPLETED.value: events.RUN_FINISHED, RunStatus.CANCELLED.value: "run.cancel",
        RunStatus.FAILED.value: events.RUN_FAILED}

CANARY = "account-of-nobody"
"""Text that disposal has to remove."""


@promise("CW-STO-16", "a run that has ended stays ended")
def _ended(place: Place) -> str:
    store, other = place.store, place.second()
    if store.load_run("run-nobody") is not None:
        fail("a run that was never saved has a checkpoint")
    for status in sorted(_END):
        run_id, end = f"run-{status}", {"status": status, "step": 2}
        if status == "cancelled":
            end["error"] = "cancelled"
        first = {"step": 1}
        store.swap_run(run_id, first, was=None)
        note = make.event(_END[status], run_id=run_id)
        other.swap_run(run_id, {"step": 2}, was=first, event=note)
        refused(
            store, f"a checkpoint of a run that is {status}",
            partial(store.swap_run, run_id, {"step": 3}, was=end), ContractViolation,
        )
        if store.load_run(run_id) != end:
            fail(f"a run that was {status} was written over")
    for number, (one, two) in enumerate(both(place)):
        run_id = f"run-raced-{number}"
        first = {"step": 1}
        one.swap_run(run_id, first, was=None)

        def cancel(two: Store = two, run_id: str = run_id, first: dict[str, int] = first) -> None:
            note = make.event("run.cancel", run_id=run_id)
            if not two.swap_run(run_id, {}, was=first, event=note):
                two.swap_run(run_id, {}, was=two.load_run(run_id), event=note)

        said = together(
            [
                partial(until_free, partial(one.swap_run, run_id, {"step": 2}, was=first)),
                partial(until_free, cancel),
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
        lambda: make.move(store, item, events.APPROVAL_REQUESTED, item=wrong),
        DigestMismatch,
        about=[item],
    )
    first, later = make.approval(item), make.proposed(store)
    second = make.approval(later)
    second = replace(second, requirement=replace(second.requirement, queue="privacy"))
    item = make.move(store, item, events.APPROVAL_REQUESTED, item=first)
    taken = replace(second, approval_id=first.approval_id)
    refused(
        store,
        "a second approval with an id that is taken",
        lambda: make.move(store, later, events.APPROVAL_REQUESTED, item=taken),
        ContractViolation,
        about=[later],
    )
    make.move(store, later, events.APPROVAL_REQUESTED, item=second)
    refused(
        store,
        "an approval that was opened without its action waiting for it",
        lambda: store.save_review(make.approval(item), make.review_opened(first)),
        ContractViolation,
        about=[item],
    )
    if other.approvals() != (first, second) or other.approvals(queue="privacy") != (second,):
        fail("approvals() does not list the open items, oldest first and by queue")
    make.move(store, item, events.POLICY_DENIED)
    begun, spent = make.waiting(store, "supervisor-1")
    begun = make.start(store, begun, spent)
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
    make.move(store, begun, events.ACTION_SUCCEEDED)
    review = make.approval(begun, after_the_fact=True)
    make.review(store, review)
    if other.approvals() != (second, review):
        fail("a review after the fact is not open, and it is about something that is over")
    make.cast(other, review, "supervisor-2")
    if other.approvals() != (second,) or other.approvals(include_answered=True) != (second, review):
        fail("approvals() confused open and answered reviews")

    # Opened just before a start that then failed. Nothing ran, so nobody has to review it.
    called_off = make.proposed(store)
    nothing = make.approval(called_off, after_the_fact=True)
    make.review(store, nothing)
    make.move(store, called_off, events.POLICY_DENIED)
    if nothing in other.approvals():
        fail("a review is still open, and its action was called off before it started")
    refused(
        other,
        "an answer to a review of an action that never started",
        partial(make.cast, other, nothing, "supervisor-2"),
        ContractViolation,
        about=[called_off],
    )
    return "only unanswered reviews of actions that ran stayed open"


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
        count = len(store.events())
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
        added = other.events()[count:]
        if len(added) != 1 or added[0].event_type != events.PLATFORM_STARTED:
            fail("the platform race did not record one winner")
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
    _owner(store, other)
    return "one label kept one meaning, also when two platforms started at once"


def _owner(store: Store, other: Store) -> None:
    store.stamp("desk", "dev", frozenset())
    other.stamp("desk", "dev", frozenset())
    refused(store, "another app", lambda: other.stamp("second", "dev", frozenset()),
            ContractViolation, code=ContractViolation.reason_code)
    other.stamp("second", "dev", frozenset({"desk"}))
    refused(store, "another environment", lambda: other.stamp("desk", "prod", frozenset()),
            ContractViolation, code=ContractViolation.reason_code)


@promise("CW-STO-19", "disposal removes what is due, keeps what is not, and leaves its trace")
def _disposal(place: Place) -> str:
    store = place.store
    store.use_default_retention("standard", days={"standard": 1, "long": 1})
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
        record = make.move(store, record, events.APPROVAL_REQUESTED, item=approval)
        make.cast(store, approval, "supervisor-1", rationale=CANARY)
        record = make.start(store, record, approval)
        make.move(store, record, events.ACTION_SUCCEEDED, **last)
        store.swap_run(run_id, {"to": CANARY}, was=None,
                       event=make.event(events.RUN_FINISHED, run_id=run_id))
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
    make.move(store, turned_down, events.POLICY_DENIED)
    if store.action(turned_down.intent.action_id).retention_class != "long":
        fail("a refused action lost the class that it was stored with")

    before = {what: _content(store, record) for what, record in kept.items()}
    dispose = partial(store.dispose, retention_class="standard", authority="schedule-3")
    head = store.head()
    if dispose(before=now - timedelta(days=1)) or store.head() != head:
        fail("a disposal removed what settled after the date it was given")
    later = now + timedelta(hours=1)
    # Only the private contract store ages. Keep the real one-day floor and
    # exercise a longer limit window independently of the retention refusal.
    place.set_time(store, now + timedelta(days=2))
    if dispose(before=later) < 1:
        fail("a disposal of what is due says that it removed nothing")

    if store.action(due.intent.action_id).written:
        fail("a disposed action still has the arguments as the agent wrote them")
    if store.action(due.intent.action_id).request_tag != due.request_tag:
        fail("a disposed action lost the tag of what the agent wrote: keep it with the key")
    text = repr(_content(store, due))
    if CANARY in text:
        fail("the content of an action, its approval, its evidence or its run is still there")
    blank = store.action(due.intent.action_id)
    if (not life.erased(blank) or not life.follows(blank, "read")
            or blank.action_digest != due.intent.digest):
        fail("a disposed action does not say so, or lost its status or its digest")
    # The file store can also record cleanup before returning.
    traces = [e for e in store.events(after=head.sequence)
              if e.event_type == events.PROTECTED_DISPOSED]
    if not traces or any(e.actor != "schedule-3" for e in traces):
        fail("a disposal left no event with the authority behind it")
    for what, record in kept.items():
        if _content(store, record) != before[what]:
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
    key = kept["in a run on hold"].intent.action_id
    if store.custody(reader=make.AUDITOR, action_id=key)[0].state != "due":
        fail("the custody report did not release the run after the last hold")
    if not dispose(before=later):
        fail("a run stays on hold after every hold on it was lifted")
    # Each schedule has its own settled payment and clock. Only the first has a limit.
    for days, why in (
        (1, "inside the longest limit window"),
        (2, "before its shortest time"),
        (None, "without a retention period"),
    ):
        fresh = place.fresh()
        fresh.use_default_retention("standard", days={"standard": days})
        payment = make.proposed(fresh, principal_id="clerk-limit")
        limit = make.limit(payment, max_amount=Decimal(100), window=timedelta(days=3))
        payment = make.start(fresh, payment, limits=(limit,) if days == 1 else ())
        make.move(fresh, payment, events.ACTION_SUCCEEDED)
        place.set_time(fresh, now + timedelta(days=2))
        saved = _content(fresh, payment)
        _, _, details, _ = saved
        if canonical_json(details) != canonical_json([{"arguments": payment.intent.arguments}]):
            fail("payment detail missing before disposal: keep the protected proposal")
        refused(
            fresh,
            f"a disposal {why}",
            partial(fresh.dispose,
                    before=later, retention_class="standard", authority="schedule-3"),
            ContractViolation,
            about=[payment],
        )
        if _content(fresh, payment) != saved:
            fail(f"a refused disposal {why} changed protected content")
        chain_length(fresh)
    chain_length(store)
    return "content went and ids stayed, holds and limits were kept, and the chain holds"


def _same_key(record: ActionRecord) -> dict[str, Any]:
    names = ("tenant", "capability", "principal_id", "idempotency_key")
    return {name: getattr(record.intent, name) for name in names}


def _content(store: Store, record: ActionRecord) -> tuple[Any, ...]:
    """All that the store still has about one action, read as everybody else would."""
    intent = record.intent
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
    subject = events.subject_ref(make.SIGNER, tenant=make.TENANT, subject="customer-2")
    one = store.append(make.event(events.RUN_STARTED, run_id="run-2", subject_ref=subject))
    store.append(make.event(events.RUN_STARTED, run_id="run-3"))
    two = store.append(make.event(events.RUN_STARTED, run_id="run-4", subject_ref=subject))
    end = store.append(make.event(
        events.RUN_FINISHED, run_id="run-2", payload={"status": "completed"},
    ))
    if (other.events(subject_ref=subject) != (one, two)
            or other.events(run_id="run-2") != (one, end)):
        fail("events() does not find what was recorded about one person, or one run")
    return "every filter found exactly the seeded actions or events"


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

    first = {"spent": Decimal("1.10"), "at": make.now()}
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

    for status in sorted(_END):
        run_id, end = f"run-{status}", {"status": status}
        if status == "cancelled":
            end["error"] = "cancelled"
        allowed("a swap that ends a run", partial(
            other.swap_run, run_id, {}, was=None, event=make.event(_END[status], run_id=run_id)
        ))
        for was in (end, None):
            refused(
                store,
                f"a swap in a run that is {status}",
                partial(store.swap_run, run_id, {}, was=was),
                ContractViolation,
            )
        if other.load_run(run_id) != end:
            fail(f"a run that was {status} was written over")

    for number, (one, two) in enumerate(both(place)):
        run_id = f"run-raced-{number}"
        for was in (None, {"by": "nobody"}):
            if was is not None:
                run_id += "-again"
                one.swap_run(run_id, was, was=None)
            _race(run_id, was, one, two)
    # The end of a run and the event that says why go together.
    going, over = {"step": 1}, {"status": "completed"}
    store.swap_run("run-over", going, was=None)
    note = make.event(events.RUN_FINISHED, run_id="run-over")
    stale = store.swap_run("run-over", {}, was=first, event=note)
    if stale is not False or other.load_run("run-over") != going or other.events(run_id="run-over"):
        fail("a stale swap must return False and leave the checkpoint and events alone")
    unfit = make.event(events.RUN_FINISHED, run_id="run-over", payload={"note": "not allowed"})
    refused(
        store,
        "a swap with an event that cannot be recorded",
        lambda: store.swap_run("run-over", {}, was=going, event=unfit),
        ContractViolation,
    )
    if other.load_run("run-over") != going:
        fail("a swap was saved without its event")
    saved = allowed("a swap that records the end of a run",
                    partial(store.swap_run, "run-over", {}, was=going, event=note))
    if saved is not True or other.load_run("run-over") != over:
        fail("a completed swap must return True and save the final checkpoint")
    found = other.events(run_id="run-over")
    if [(e.event_type, e.actor, e.payload) for e in found] != [
        (note.event_type, note.actor, {"status": "completed"})
    ]:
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
    if any(type(saved) is not bool for saved in told.values()):
        fail("a swap must return True or False")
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
    # On a machine whose clock is a little behind only the first yes counts. At the renewal
    # only the second does. Neither moment has two people.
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
    done = make.start(store, done)
    make.move(store, done, events.ACTION_SUCCEEDED)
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

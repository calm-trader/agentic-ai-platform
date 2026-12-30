"""The promises of ``begin_action``: what must still be true in the moment an action starts.

Each condition is broken on its own, with everything else in order, so a store that
forgets one is caught by that one. Then the same thing happens on another connection
while the start is under way. The change is always made on the second connection, because
a store that remembers what it read before has to be caught as well.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from functools import partial
from typing import Any

from ..contracts.human import DecisionOutcome
from ..contracts.limits import LimitCheck, LimitScope
from ..contracts.store import ActionRecord, Store
from ..errors import (
    ApprovalRequired,
    ContractViolation,
    CredentialUnavailable,
    DelegationExpired,
    DigestMismatch,
    FactUnavailable,
    LimitReached,
    PolicyDenied,
    ReplayDetected,
)
from ..evidence import events
from ..life import action as life
from . import _store_records as make
from ._store_bench import Place, allowed, both, meanwhile, promise, refused, winners
from .bench import fail

TICK = timedelta(microseconds=1)
PAYEE = "add_payee"
"""The step that nobody who pays may also have done."""


@promise(
    "CW-STO-09",
    "a start moves the action, spends its approval and adds its event, or does nothing",
)
def _one_transaction(place: Place) -> str:
    store = place.store
    original = make.proposed(store)
    approval = make.approval(original)
    item = make.move(store, original, events.APPROVAL_REQUESTED, item=approval)
    make.cast(store, approval, "supervisor-1")
    other = make.proposed(store)
    begin = partial(make.start, store, item, approval)
    for what, event in (
        ("a start with an event that is not allowed", {"payload": {"amount": "40.10"}}),
        ("a start with the event of another action", {"action_id": other.intent.action_id}),
    ):
        refused(
            store,
            what,
            partial(begin, event=make.started(item, **event)),
            ContractViolation,
            about=[item, other],
        )
    refused(
        store,
        "a start with an event that says something else",
        partial(begin, event=make.vote_cast(approval)),
        ContractViolation,
        about=[item],
    )
    refused(
        store,
        "a start that swaps what was judged",
        partial(begin, intent=other.intent),
        ContractViolation,
        about=[item],
    )
    refused(
        store,
        "a move to started without begin_action, where nothing is checked,",
        lambda: store.move_action(
            other.intent.action_id,
            revision=other.revision,
            events=[make.started(other)],
        ),
        ContractViolation,
        about=[other],
    )
    refused(
        store,
        "a start that is only written into the evidence",
        lambda: store.append(make.started(other)),
        ContractViolation,
    )
    before, now = store.head().sequence, make.now()
    said = allowed(
        "a start with everything in order",
        partial(
            begin,
            at=now,
            decision_id="decision-1",
            signals={"odd": 0.25},
            released=frozenset({"name"}),
            clear_labels=frozenset({"account"}),
        ),
    )
    seen = place.second().action(item.intent.action_id)
    if said != seen:
        fail("begin_action returns something else than it stored")
    if not life.follows(seen, "start") or (seen.approval_id, seen.updated_at, seen.decision_id,
                                  seen.signals) != (
        approval.approval_id,
        now,
        "decision-1",
        {"odd": 0.25},
    ):
        fail("a started action lacks its status, approval, time or changes")
    if (seen.released is not None or seen.permitted != frozenset({"name"})
            or seen.clear_labels != frozenset({"account"})):
        fail("a started action does not say what it may give out, or what is in clear")
    if (seen.written, seen.request_tag) != (original.written, original.request_tag):
        fail("a started action lost what the agent wrote, or the tag that repeats are compared by")
    if not store.approval(approval.approval_id)[2]:
        fail("the action started and its approval is not spent")
    added = [(event.event_type, event.action_id) for event in store.events()[before:]]
    if added != [(events.ACTION_STARTED, item.intent.action_id)]:
        fail("the action started and the evidence does not say so, exactly once")
    return "a bad event undid the start and kept the approval, and nothing else can start one"


@promise("CW-STO-10", "an approval starts the one action it was given for, once")
def _one_approval(place: Place) -> str:
    store = place.store
    item, approval = make.waiting(store, "supervisor-1")
    begin = partial(make.start, store)
    refused(
        store,
        "a start without the approval that the action waits for",
        lambda: begin(item),
        ContractViolation,
        about=[item],
    )
    refused(
        store,
        "a start from a state the action is not in",
        lambda: begin(item, approval, revision=item.revision - 1),
        ReplayDetected,
        about=[item],
    )
    other = make.proposed(store)
    refused(
        store,
        "an approval of another action",
        lambda: begin(other, approval),
        DigestMismatch,
        about=[item, other],
    )
    _, second = make.waiting(store, "supervisor-1")
    refused(
        store,
        "another approval than the one the action waits for",
        lambda: begin(item, second),
        DigestMismatch,
        about=[item],
    )
    review = make.approval(other, after_the_fact=True)
    make.review(store, review)
    make.cast(store, review, "supervisor-1")
    refused(
        store,
        "a review after the fact, used as an approval,",
        lambda: begin(other, review),
        ContractViolation,
        about=[other],
    )
    allowed("a start with its own approval", lambda: begin(item, approval))
    refused(
        store,
        "a second start with one approval",
        lambda: begin(item, approval),
        ReplayDetected,
        about=[item],
    )
    for one, two in both(place):
        raced, asked = make.waiting(one, "supervisor-1")
        begins = [partial(make.start, each, raced, asked) for each in (one, two)]
        if winners("two starts with one approval", begins, ReplayDetected) > 1:
            fail("two connections started one action with one approval, so it ran twice")
        _started_once(one, raced)
    return "it fitted no other action, and one of two rivals started"


def _started_once(store: Store, record: ActionRecord) -> None:
    starts = [
        event
        for event in store.events(run_id=record.intent.run_id)
        if (event.event_type, event.action_id)
        == (events.ACTION_STARTED, record.intent.action_id)
    ]
    if len(starts) != 1 or not life.follows(store.action(record.intent.action_id), "start"):
        fail("the start race did not leave one stored winner and its event")


@promise("CW-STO-11", "a start needs enough votes that are good now, and nobody who says no")
def _votes_now(place: Place) -> str:
    store, other = place.store, place.second()
    begin = partial(make.start, store)
    none, asked = make.waiting(store)
    refused(store, "a start with no vote", lambda: begin(none, asked), ApprovalRequired)
    make.cast(other, asked, "supervisor-1")
    allowed("a start with its one vote", lambda: begin(none, asked))

    two, asked = make.waiting(store, "supervisor-1", quorum=2)
    refused(
        store, "a start with one vote of two", lambda: begin(two, asked), ApprovalRequired
    )
    short = make.cast(other, asked, "supervisor-2", expires_at=make.now() + timedelta(minutes=5))
    refused(
        store,
        "a start with a vote that has run out",
        lambda: begin(two, asked, at=short.expires_at),
        ApprovalRequired,
        about=[two],
    )
    just = short.expires_at - TICK
    allowed("a start with both votes still good", lambda: begin(two, asked, at=just))

    # A new question cannot repeat one a person turned down in this run.
    denied, asked = make.waiting(store, "supervisor-1", resource="account-7")
    make.cast(other, asked, "supervisor-2", outcome=DecisionOutcome.DENIED)
    refused(
        store,
        "a start that somebody said no to",
        lambda: begin(denied, asked),
        PolicyDenied,
        about=[denied],
        code="approval_denied",
    )
    late, asked = make.waiting(store)
    make.cast(other, asked, "supervisor-1", expires_at=asked.expires_at + timedelta(hours=1))
    refused(
        store,
        "a start after the time to decide",
        lambda: begin(late, asked, at=asked.expires_at),
        PolicyDenied,
        about=[late],
        code="approval_expired",
    )
    just_before = asked.expires_at - TICK
    allowed("a start just in time", lambda: begin(late, asked, at=just_before))

    raced, asked = make.waiting(store, "supervisor-1", resource="account-8")
    meanwhile(
        place,
        "a denial",
        lambda clock: begin(raced, asked, clock=clock),
        lambda: make.cast(other, asked, "supervisor-2", outcome=DecisionOutcome.DENIED),
        PolicyDenied,
        too_late=(ContractViolation, ReplayDetected),
    )
    votes, spent = store.approval(asked.approval_id)[1:]
    if spent and any(vote.outcome is DecisionOutcome.DENIED for vote in votes):
        fail("an action started, and there is a denial on the approval it used")

    renewed, asked = make.waiting(store, "supervisor-2")
    short = make.cast(other, asked, "supervisor-1", expires_at=make.now() + timedelta(minutes=5))
    allowed("a start with one of two votes", lambda: begin(renewed, asked, at=short.expires_at))
    if store.action(renewed.intent.action_id).approvers != ("supervisor-2",):
        fail("a started action does not name exactly those whose yes was good at the start")
    return "votes were counted again at the start, and a denial just before it won"


@promise("CW-STO-12", "a switch or the end of the run stops a start, up to the last moment")
def _stopped(place: Place) -> str:
    store, other = place.store, place.second()
    switches = ("all", f"tenant:{make.TENANT}", "domain:payments", f"capability:{make.CAPABILITY}")
    begin = partial(make.start, store, switches=switches)

    def flip(scope: str, *, off: bool) -> None:
        other.set_switch(scope, off=off, by="on-call", reason="drill")

    flip("capability:refund", off=True)
    for scope in switches:
        item, approval = make.waiting(store, "supervisor-1")
        flip(scope, off=True)
        refused(
            store,
            f"a start while {scope} is switched off",
            partial(begin, item, approval),
            PolicyDenied,
            about=[item],
            code="kill_switch",
        )
        flip(scope, off=False)
        allowed("a start while only another capability is off", partial(begin, item, approval))

    blocked, _ = make.waiting(store, run_id="run-blocked")
    def end(key: str, event: str) -> None:
        if not other.swap_run(key, {}, was=None, event=make.event(event, run_id=key)):
            fail("the end did not take effect")

    refused(store, "completion with a waiting action",
            lambda: end("run-blocked", events.RUN_FINISHED),
            PolicyDenied, about=[blocked], code="work_open")
    end("run-done", events.RUN_FINISHED)
    refused(store, "a new proposal in a completed run",
            lambda: make.proposed(store, run_id="run-done"), PolicyDenied, code="run_ended")
    for status, event in (("cancelled", "run.cancel"), ("failed", events.RUN_FAILED)):
        item, approval = make.waiting(store, "supervisor-1", run_id=f"run-{status}")
        end(item.intent.run_id, event)
        refused(
            store,
            f"a start in a run that is {status}",
            partial(begin, item, approval),
            PolicyDenied,
            about=[item],
            code="run_ended",
        )
    going = make.proposed(store, run_id="run-going")
    other.swap_run("run-going", {"step": 1}, was=None)
    allowed("a start in a run that goes on", lambda: begin(going))

    item, approval = make.waiting(store, "supervisor-1", run_id="run-raced")
    meanwhile(
        place,
        "the end of the run",
        lambda clock: begin(item, approval, clock=clock),
        lambda: end("run-raced", "run.cancel"),
        PolicyDenied,
    )
    item, approval = make.waiting(store, "supervisor-1")
    meanwhile(
        place,
        "a switch",
        lambda clock: begin(item, approval, clock=clock),
        lambda: flip("all", off=True),
        PolicyDenied,
    )
    return "every switch and every end of a run was seen, also when it came just before"


@promise("CW-STO-13", "a start is refused when the envelope, a fact or the credential has run out")
def _fresh(place: Place) -> str:
    store = place.store
    begin = partial(make.start, store)
    item = make.proposed(store)
    ends = item.delegation.body.expires_at
    refused(
        store,
        "a start under an envelope that has run out",
        lambda: begin(item, at=ends),
        DelegationExpired,
        about=[item],
    )
    allowed("a start just before the envelope ends", lambda: begin(item, at=ends - TICK))
    carried, approval = make.waiting(store, "supervisor-1")
    allowed(
        "a start whose approval outlives the envelope",
        lambda: begin(carried, approval, at=carried.delegation.body.expires_at),
    )
    kinds: tuple[tuple[str, type[Any]], ...] = (
        ("facts_expire_at", FactUnavailable),
        ("grant_expires_at", CredentialUnavailable),
    )
    for name, kind in kinds:
        item, approval = make.waiting(store, "supervisor-1")
        now = make.now()
        refused(
            store,
            f"a start with {name} in the past",
            partial(begin, item, approval, at=now, **{name: now}),
            kind,
            about=[item],
        )
        allowed(
            f"a start just before {name}",
            partial(begin, item, approval, at=now, **{name: now + TICK}),
        )
    _clock_after_the_lock(place)
    return "each end counted from its exact moment, by a clock read under the lock"


def _clock_after_the_lock(place: Place) -> None:
    """Find a store that asks for the time first and waits for its lock after that.

    Somebody says no while the clock is being read. If the store had its lock, they wait.
    If it did not and the start still heard the no, then the store read the votes after the
    clock. Whatever it waits for in between makes the time old, and nothing notices.
    """
    item, approval = make.waiting(place.store, "supervisor-1")
    refusal = meanwhile(
        place,
        "a denial",
        lambda clock: make.start(place.store, item, approval, clock=clock),
        lambda: make.cast(
            place.second(), approval, "supervisor-2", outcome=DecisionOutcome.DENIED
        ),
        PolicyDenied,
        too_late=(ContractViolation, ReplayDetected),
    )
    if isinstance(refusal, PolicyDenied):
        fail(
            "begin_action reads the clock before it holds its lock, so after a wait it goes by "
            "a time that has passed"
        )


@promise("CW-STO-14", "nobody behind a conflicting step on the same resource starts or approves")
def _both_halves(place: Place) -> str:
    store, other = place.store, place.second()
    begin = partial(make.start, store, conflicts_with=frozenset({PAYEE}))

    def step(number: str, who: str, **changes: Any) -> ActionRecord:
        """Somebody sets up the payee that is paid later."""
        return make.proposed(
            other,
            **{"capability": PAYEE, "principal_id": who, "resource": number, **changes},
        )

    cases: tuple[tuple[str, str, Callable[[str], object]], ...] = (
        ("the person who asks", "account-1", lambda number: step(number, make.PERSON)),
        ("the person who approves", "account-2", lambda number: step(number, "supervisor-1")),
        (
            "an approver who approved that one too",
            "account-3",
            lambda number: make.waiting(
                other, "supervisor-1", capability=PAYEE, principal_id="clerk-7", resource=number
            ),
        ),
    )
    for who, number, happens in cases:
        item, approval = make.waiting(store, "supervisor-1", resource=number)
        happens(number)
        refused(
            store,
            f"a start when a conflicting step was done by {who}",
            partial(begin, item, approval),
            PolicyDenied,
            about=[item],
            code="separation_of_duties",
        )
        allowed(
            "a start of a capability without conflicts",
            partial(make.start, store, item, approval),
        )

    item, approval = make.waiting(store, "supervisor-1", resource="account-4")
    step("account-other", make.PERSON)
    step("account-4", make.PERSON, tenant="tenant-2")
    undone = step("account-4", make.PERSON)
    behind = partial(store.people_behind, item.intent.action_id, frozenset({PAYEE}))
    if behind() != {make.PERSON}:
        fail("people_behind does not name exactly who did the conflicting step here")
    make.move(other, undone, events.POLICY_DENIED)
    if behind():
        fail("a step in another tenant, on another resource or refused counts against somebody")
    allowed("a start nobody else did a step for", lambda: begin(item, approval))

    item, approval = make.waiting(store, "supervisor-1", resource="account-5")
    meanwhile(
        place,
        "a conflicting step of the approver",
        lambda clock: begin(item, approval, clock=clock),
        lambda: step("account-5", "supervisor-1"),
        PolicyDenied,
    )
    _payment_history(store, other)
    return "the asker and the approver were compared again at the start"


def _payment_history(store: Store, other: Store) -> None:
    first = replace(make.action(capability=PAYEE), writes_address=True)
    store.create_action(first, [make.proposal(first)])
    started = make.start(store, first)
    link = (PAYEE, first.compensation, first.undoes, True)
    if not any(link in links for links in other.address_links(frozenset({make.TENANT}))):
        fail("address_links missed a started address change")
    later = replace(make.action(resource=first.intent.resource), checks_address=True)
    store.create_action(later, [make.proposal(later)])
    warnings = partial(other.address_warnings, later.intent.action_id, make.now())
    if warnings(frozenset()) != ((started, started.started_at),):
        fail("address_warnings missed the recent change for this party")
    refused(store, "an open payment", partial(other.check_payment, later.intent),
            PolicyDenied, code="outcome_open")
    make.move(store, started, events.ACTION_SUCCEEDED)
    other.check_payment(later.intent)


@promise("CW-STO-15", "a limit is counted exactly, at the start, over every connection")
def _limits(place: Place) -> str:
    store, other = place.store, place.second()
    now = make.now()
    amount = Decimal

    def over(what: str, record: ActionRecord, check: LimitCheck, **how: Any) -> None:
        refused(
            store,
            f"a start over a limit ({what})",
            partial(make.start, store, record, limits=(check,), **{"at": now, **how}),
            LimitReached,
            about=[record],
        )

    def fits(what: str, record: ActionRecord, check: LimitCheck, at: datetime = now) -> None:
        allowed(
            f"a start inside a limit ({what})",
            partial(make.start, store, record, limits=(check,), at=at),
        )

    def paid(**changes: Any) -> ActionRecord:
        """A payment that has started already."""
        at = changes.pop("at", now)
        record = make.proposed(other, **changes)
        return make.start(other, record, at=at)

    # Exactly up to the limit. As binary fractions these three are more than their sum.
    who = {"principal_id": "clerk-sum"}
    paid(amount=amount("1.10"), **who)
    last = make.proposed(store, amount=amount("2.20"), **who)
    over("one cent too much", last, make.limit(last, max_amount=amount("3.29")))
    exact = make.limit(last, max_amount=amount("3.30"))
    fits("exactly up to it", last, exact)
    if store.spend([exact], now=now) != {"clerk-sum": (amount("3.30"), 2)}:
        fail("spend does not report what the limit counts")

    # Which actions count, and for how long.
    who = {"principal_id": "clerk-window"}
    old = paid(**who)
    item = make.proposed(store, **who)
    once = make.limit(item, max_count=1)
    over("the count", item, once)
    old = make.move(other, old, events.ACTION_UNKNOWN)
    over("an unknown outcome counts", item, once)
    over("the end of the window", item, once, at=now + once.limit.window - TICK)
    make.move(other, old, events.ACTION_RECONCILED, payload={"landed": False})
    fits("it is certain that the other did not happen", item, once)
    after = make.proposed(store, **who)
    fits("a new window", after, once, at=now + once.limit.window + TICK)
    ahead = {"principal_id": "clerk-ahead"}
    paid(at=now + timedelta(minutes=3), **ahead)
    item = make.proposed(store, **ahead)
    over("a start by a machine whose clock is ahead", item, make.limit(item, max_count=1))

    # Whose actions count.
    scopes = {
        LimitScope.PRINCIPAL: "principal_id",
        LimitScope.SUBJECT: "subject",
        LimitScope.RESOURCE: "resource",
        LimitScope.TENANT: "tenant",
    }
    for scope, name in scopes.items():
        mine = {"principal_id": "clerk-scope", "tenant": "tenant-scope", name: f"one-{scope}"}
        paid(**{**mine, name: f"other-{scope}"})
        make.move(other, paid(**{**mine, "capability": "refund"}), events.ACTION_SUCCEEDED)
        item = make.proposed(store, **mine)
        fits(f"only others acted, per {scope}", item, make.limit(item, scope, max_count=1))
        make.move(store, store.action(item.intent.action_id), events.ACTION_SUCCEEDED)
        item = make.proposed(store, **mine)
        over(f"per {scope}", item, make.limit(item, scope, max_count=1))
    money = {"principal_id": "clerk-money"}
    paid(amount=amount(90), currency="USD", **money)
    item = make.proposed(store, amount=amount(20), **money)
    over("a count in any currency", item, make.limit(item, max_count=1))
    fits("an amount in another currency", item, make.limit(item, max_amount=amount(100)))

    # A check that is about something else than the action.
    item = make.proposed(store, amount=amount(900), principal_id="clerk-lie")
    honest = make.limit(item, max_amount=amount(100))
    lies: tuple[dict[str, Any], ...] = (
        {"amount": amount(1)},
        {"key": "nobody"},
        {"tenant": "tenant-2"},
        {"capability": "refund"},
        {"currency": "USD"},
    )
    for lie in lies:
        refused(
            store,
            f"a limit check with another {next(iter(lie))} than the action",
            partial(make.start, store, item, limits=(replace(honest, **lie),)),
            ContractViolation,
            about=[item],
        )
    for scope in (LimitScope.SUBJECT, LimitScope.RESOURCE):  # the agent writes these
        prior = paid(principal_id="clerk-case", **{scopes[scope]: "Case-1a"})
        make.move(other, prior, events.ACTION_SUCCEEDED)
        item = make.proposed(store, **{scopes[scope]: "CASE-1A"})
        over(f"per {scope} in capitals", item, make.limit(item, scope, max_count=1))
    for wrong in ({"amount": None, "currency": None}, {"amount": amount(-20)}):
        item = make.proposed(store, principal_id="clerk-lie", **wrong)
        refused(
            store,
            f"an amount of {wrong['amount']} under an amount limit",
            partial(
                make.start, store, item, limits=(make.limit(item, max_amount=amount(100)),)
            ),
            ContractViolation,
            about=[item],
        )
    _limit_races(place)
    return "sums were exact, and one caller took the last of a limit"


def _limit_races(place: Place) -> None:
    def pair(who: str) -> tuple[list[ActionRecord], Callable[[ActionRecord], Any]]:
        items = [
            make.proposed(place.store, principal_id=who, amount=Decimal(60)) for _ in range(2)
        ]
        return items, lambda item: (make.limit(item, max_amount=Decimal(100)),)

    def in_total(who: str, item: ActionRecord) -> None:
        check = make.limit(item, max_amount=Decimal(100))
        spent = place.store.spend([check], now=make.now())[who]
        if spent[1] > 1:
            fail("two connections each started a payment of 60, under a limit of 100 for both")

        if spent != (Decimal(60), 1):
            fail("the limit race did not leave one stored winner")

    for number, (one, two) in enumerate(both(place)):
        items, limits = pair(f"clerk-race-{number}")
        won = winners(
            "two starts for the last of a limit",
            [
                partial(make.start, store, item, limits=limits(item))
                for store, item in zip((one, two), items, strict=True)
            ],
            LimitReached,
        )
        if won > 1:
            fail("two connections each started a payment of 60, under a limit of 100 for both")
        in_total(f"clerk-race-{number}", items[0])
    (first, second), limits = pair("clerk-meanwhile")
    other = place.second()
    meanwhile(
        place,
        "a payment that took the last of the limit",
        lambda clock: make.start(place.store, first, limits=limits(first), clock=clock),
        lambda: make.start(other, second, limits=limits(second)),
        LimitReached,
        too_late=(LimitReached,),
    )
    in_total("clerk-meanwhile", first)

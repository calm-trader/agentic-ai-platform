"""Rules for one record. Use the public answers, the library and the event history.

 1 Requests and settings must be clear.
 2 No answer means unknown.
 3 Check rights, stops and limits each time work starts.
 4 A vote covers the request, record and release shown, while the vote is live.
 5 A second use of a key cannot pay twice.
 6 Opposite delivery answers require a person, in either order.
 7 Delivery alone does not mean the check passed.
 8 Count each call once, even across restart and changes of route.
 9 Another run cannot read the first run's output.
10 Erase private detail and keep the evidence.
11 A check needs a real result for each case.
12 Either clerk can start the next run. One case step pays once and finishes after settlement.
13 Only the exact spelling counts. Kinds are independent. A call id cannot name an effect.

Each short word starts afresh. Longer samples use the same seed on both stores.
A step can see more than one answer. Count only callbacks actually entered.
"""

import json
import logging
import multiprocessing
import random
import sqlite3
import unittest
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import timedelta
from itertools import combinations, permutations, product
from pathlib import Path
from tempfile import TemporaryDirectory

from causeway.adapters.tools import dispatch
from causeway.conformance._results import check_report
from causeway.errors import (
    ApprovalRequired,
    BudgetExhausted,
    CausewayError,
    ConfigurationError,
    ContractViolation,
    EvidenceChainBroken,
    OutcomeUnknown,
    PolicyDenied,
)
from causeway.evidence import reconstruct
from causeway.gateway.transaction_guard import _here
from causeway.life import action as life
from causeway.profiles import load_profile
from causeway.runtime import Case, RunStatus, Step, StepOutcome, Workflow, WorkflowRunner
from causeway.runtime.budgets import RunBudget
from causeway.sdk import Platform
from guard_kit import (
    CLERK,
    LEAD,
    LEND,
    NOTICE,
    NOW,
    READ,
    REFUND,
    WORKLOAD,
    ActionStatus,
    CapabilityResult,
    DecisionOutcome,
    Desk,
    MemoryStore,
    SqliteStore,
    ToolLibrary,
    raising,
)

LOAN = "lend_tool"
PAY = "refund_deposit"
STORES = (MemoryStore, SqliteStore)


def words(*alphabet, depth=2):
    rng = random.Random(5123)
    for length in range(depth + 1):
        yield from product(alphabet, repeat=length)
    for _ in range(3):
        yield tuple(rng.choices(alphabet, k=6))


@contextmanager
def opened(kind, **options):
    with TemporaryDirectory() as folder:
        desk = None

        def now():
            return desk.now if desk else NOW

        path = Path(folder) / "records.db"
        with kind(*([path] if kind is SqliteStore else []), clock=now) as store:
            desk = Desk(store, **options)
            yield desk, path


def sequences(play, cases):
    """Shortest first. For longer samples minimize by deletion at the same assertion."""
    def replay(kind, steps):
        with opened(kind) as (desk, _):
            play(desk, steps)
            # Every generated history must fold to exactly the stored action facts.
            states = {}
            for event in desk.store.events():
                if event.action_id:
                    key = event.action_id
                    states[key] = life.replay(states.get(key, life.EMPTY), event)
                if event.event_type == "protected.disposed":
                    for key in event.payload["action_ids"]:
                        states[key], _ = life.apply(states[key], "erase")
            for record in desk.store.actions():
                assert states[record.intent.action_id] == record.facts

    def site(exc):
        trace = exc.__traceback__
        while trace.tb_next:
            trace = trace.tb_next
        return trace.tb_frame.f_code, trace.tb_lineno

    for steps in sorted(dict.fromkeys(cases), key=len):
        for kind in STORES:
            try:
                replay(kind, steps)
            except Exception as error:
                for size in range(len(steps)):
                    for shorter in dict.fromkeys(combinations(steps, size)):
                        try:
                            replay(kind, shorter)
                        except Exception as other:
                            if type(other) is type(error) and site(other) == site(error):
                                other.add_note(f"{kind.__name__} shortest steps {shorter}")
                                raise
                error.add_note(f"{kind.__name__} shortest steps {steps}")
                raise


def watch(desk, *runs):
    """Status is a read. Report, replay and the working record must agree."""
    store = desk.store

    def snapshot():
        charges = tuple(run.budget.snapshot()["tool_calls"] for run in runs)
        return (store.actions(), store.head(), len(desk.library.grants),
                len(desk.library.landed), charges)

    before = snapshot()
    for run in runs:
        report = run.report()
        report.text()
        lines = {line.action_id: line for line in report.lines}
        rebuilt = reconstruct(store, run.run_id).actions
        for row in store.actions(run_id=run.run_id):
            key = row.intent.action_id
            line = lines[key]
            known = desk.guard.known(run.run_id, run.principal, key)
            assert known is not None
            assert known.status == row.status == line.status == rebuilt[key]["status"]
            if row.intent.capability != "read_member" and line.outcome == "done":
                assert row.status == "succeeded" and row.receipt.verified is True
    assert snapshot() == before


def attempt(call, *args, **kwargs):
    try:
        return call(*args, **kwargs)
    except CausewayError as error:
        return error


def lost(desk, run):
    desk.library.after = raising(TimeoutError())
    result = attempt(run.act, LOAN, LEND, key="k")
    assert isinstance(result, OutcomeUnknown) and len(desk.library.landed) == 1
    desk.library.after = lambda: None
    watch(desk, run)
    return result.action_id


def repeat(desk, steps):
    run = desk.run()
    first = run.act(LOAN, LEND, key="k")
    assert first.verified and first.output and len(desk.library.landed) == 1
    watch(desk, run)
    for step in steps:
        desk.wait(microseconds=1)
        caller = desk.run() if step == "other" else run
        if step == "change":
            result = attempt(caller.act, LOAN, LEND | {"days": 8}, key="k")
            assert isinstance(result, PolicyDenied)
            assert result.reason_code == "idempotency_key_conflict"
        else:
            receipt = caller.act(LOAN, LEND, key="k")
            assert len(desk.library.landed) == 1
            assert receipt.action_id == first.action_id
            if caller is not run:
                assert not receipt.output and not receipt.external_ref
                assert desk.guard.known(caller.run_id, caller.principal, first.action_id) is None
                watch(desk, caller)
        assert len(desk.library.grants) == len(desk.library.landed) == 1
        watch(desk, run)


def lookup(desk, steps):
    run = desk.run()
    desk.library.confirms = None
    result = attempt(run.act, LOAN, LEND, key="k")
    assert isinstance(result, OutcomeUnknown)
    key = result.action_id
    watch(desk, run)
    heard = []
    for step in steps:
        desk.wait(microseconds=1)
        answer = {"yes": True, "no": False, "silence": None}[step]

        def reply(there, value=answer):
            heard.append(value)
            return value

        desk.library.remembers = reply
        conflict = True in heard and False in heard
        count = len(heard)
        assert isinstance(attempt(desk.guard.reconcile, key), OutcomeUnknown)
        assert len(desk.library.grants) == 1
        if conflict:
            assert len(heard) == count
        else:
            assert heard[count:] == [answer]
        if True in heard and False in heard:
            row = desk.store.action(key)
            assert row.status == "unverified" and row.reason_code == "conflicting_reply"
            watch(desk, run)
            assert isinstance(attempt(desk.run().act, LOAN, LEND, key="k"), OutcomeUnknown)
            assert len(desk.library.landed) == 1
        watch(desk, run)


def spend(desk, steps):
    run = desk.run(budget=RunBudget(max_tool_calls=1))
    run.keep_budget()
    watch(desk, run)
    calls = 0
    for step in steps:
        desk.wait(microseconds=1)
        if step == "rejoin":
            run = desk.platform.rejoin(run.run_id, principal=CLERK, workload=WORKLOAD)
        else:
            calls += 1
            if step == "act":
                attempt(run.act, "read_member", READ)
            elif step == "tool":
                dispatch(run, "read_member", READ, "question")
            else:
                attempt(desk.guard.submit, capability_id="read_member", arguments=READ,
                        delegation=desk.envelope(run, "read_member"))
        assert len(desk.library.grants) == min(1, calls)
        if calls <= 1:
            assert run.budget.snapshot()["tool_calls"] == calls
        watch(desk, run)


def snapshots(desk, path, run):
    """Freeze the durable state and outside effects after each committed write.

    A snapshot cannot run any later cleanup in the interrupted caller. No product
    tables are inspected. Memory models a new caller on the surviving database.
    """
    images = []
    transaction = desk.store._transaction

    @contextmanager
    def capture(mode="IMMEDIATE"):
        with transaction(mode) as db:
            yield db
        if mode == "IMMEDIATE":
            image = path.with_name(f"cut-{len(images)}.db")
            with closing(sqlite3.connect(image)) as target:
                db.backup(target)
            images.append((image, desk.library.landed.copy()))

    desk.store._transaction = capture
    try:
        key = lost(desk, run)
        assert desk.guard.reconcile(key).verified
    finally:
        desk.store._transaction = transaction
    assert images and not images[0][1] and images[-1][1]
    return images


def slow_worker(pipe):
    """Use a separate process because a live local lookup cannot be abandoned."""
    # Each late reply deliberately loses its claim.
    logging.getLogger("causeway.store").setLevel(logging.ERROR)
    with pipe:
        while task := pipe.recv():
            path, key, answer = task
            with SqliteStore(path, clock=lambda: NOW) as store:
                desk = Desk(store)

                def blocked(there, value=answer):
                    pipe.send("waiting")
                    assert pipe.recv() == "finish"
                    return value

                desk.library.remembers = blocked
                result = attempt(desk.guard.reconcile, key)
                pipe.send(type(result).__name__)


def late(pipe, desk, path, early, late_answer, when):
    run = desk.run()
    key = lost(desk, run)
    pipe.send((path, key, late_answer))
    assert pipe.poll(15) and pipe.recv() == "waiting"
    watch(desk, run)
    desk.wait(minutes=16)
    watch(desk, run)
    desk.guard.mark_unknown(key, by="desk", reason="worker presumed stopped")
    watch(desk, run)

    def finish(moment):
        if when == moment:
            pipe.send("finish")
            assert pipe.poll(15) and pipe.recv() == "ContractViolation"
            watch(desk, run)

    finish("before")
    asked = []

    def second(there):
        asked.append(True)
        finish("during")
        return early

    desk.library.remembers = second
    result = attempt(desk.guard.reconcile, key)
    assert asked == [True]
    watch(desk, run)
    finish("after")
    row = desk.store.action(key)
    if early != late_answer:
        assert row.reason_code == "conflicting_reply" and row.status == "unverified"
        assert isinstance(attempt(desk.run().act, LOAN, LEND, key="k"), OutcomeUnknown)
        assert len(desk.library.landed) == 1
    else:
        if isinstance(result, ContractViolation):
            # A concurrent write may require a fresh read even on agreement.
            assert "check changed" in str(result)
            desk.library.remembers = lambda there: early
            attempt(desk.guard.reconcile, key)
            watch(desk, run)
        assert desk.status(key) == ("succeeded" if early else "not_executed"), (row.status, result)
    watch(desk, run)


def workflow_entries(desk, steps):
    """Every prefix pays at most once. After settlement the same case can finish."""
    def serve(run, data):
        if move == "crash":
            raise SystemExit
        receipt = run.act(PAY, REFUND, part="payment")
        return StepOutcome.finish(paid=receipt.action_id)

    runner = WorkflowRunner(Workflow("desk", "1", "serve", (
        Step("serve", serve, capabilities={PAY}, terminal=True),
    ), case=Case("request", "request", "@")))
    starters = random.Random(repr(steps))
    run = state = None
    for move in (*steps, "finish"):
        desk.wait(microseconds=1)
        if move in ("close", "new", "finish") and run:
            runner.cancel(run, reason="stopped")
            run = state = None
        if move in ("late", "finish"):
            for row in desk.store.actions(status=ActionStatus.UNKNOWN):
                desk.guard.reconcile(row.intent.action_id)
        if move in ("late", "close"):
            continue
        if run and not state:
            assert isinstance(attempt(runner.resume, run), PolicyDenied)
            continue
        if state and state.status is RunStatus.COMPLETED:
            continue
        desk.library.after = raising(TimeoutError()) if move == "lost" else lambda: None
        try:
            if run is None:
                run = desk.run(starters.choice((CLERK, replace(CLERK, id="second-clerk"))))
                state = runner.start(run, initial={"request": "A"})
            if state.status is RunStatus.WAITING and move != "pause":
                desk.vote(state.pending_approval_id)
                state = runner.resume(run)
            elif state.status is RunStatus.BLOCKED:
                state = runner.resume(run)
        except SystemExit:
            assert move == "crash"
            state = None
        assert desk.library.did(PAY) <= 1
    assert state.status is RunStatus.COMPLETED and desk.library.did(PAY) == 1
    assert state.data["paid"] in ("", desk.library.landed[0]["action"])


@contextmanager
def elsewhere():
    # A second process shares the record but has no local threads from this one.
    active = _here.copy()
    _here.clear()
    try:
        yield
    finally:
        _here.update(active)


def settle(desk, key, happened):
    desk.platform.approvals.settle(action_id=key, person=replace(LEAD, authenticated_at=desk.now),
                                   happened=happened, reason="Looked in the book", now=desk.now)


class TestActionTable(unittest.TestCase):
    def test_reachable(self):
        """Try every real event at every reachable state, including after erasure."""
        todo = [life.EMPTY]
        seen = set(todo)
        used = set()
        alphabet = {row.event for row in life.TABLE}
        while todo:
            old = todo.pop()
            for event in alphabet:
                try:
                    new, fact = life.apply(old, event)
                except ContractViolation:
                    continue
                source = old.status.value if old != life.EMPTY else "empty"
                used.add((source, event))
                assert not old.erased and fact == event
                if event == "start":
                    assert source in ("proposed", "waiting")
                if old.phase in ("started", "observed"):
                    assert new.phase in ("started", "observed")
                if old.check == "failed":
                    assert new.check == "failed"
                assert not old.yes_seen or new.yes_seen
                if old.delivery is True and event != "settle_no":
                    assert new.delivery is True or new.disputed
                    assert new.status != "not_executed"
                if old.disputed and event not in ("settle_yes", "settle_no"):
                    assert new.disputed
                if (new.delivery and new.check == "pending") or new.disputed:
                    assert new.status == "unverified"
                if new.status == "succeeded":
                    assert new.delivery and new.check in ("passed", "read")
                if new not in seen:
                    todo.append(new)
                    seen.add(new)
        assert used and used == {(src, r.event) for r in life.TABLE for src in r.sources.split()}


class TestGenerator(unittest.TestCase):
    def test_shortest(self):
        def sample(desk, steps):
            if not steps:
                raise ValueError("a different failure")
            if "yes" in steps and "no" in steps:
                raise AssertionError("opposites")

        with self.assertRaisesRegex(AssertionError, "opposites") as failure:
            sequences(sample, [("wait", "yes", "wait", "no", "yes")])
        assert failure.exception.__notes__ == ["MemoryStore shortest steps ('yes', 'no')"]


class TestSequences(unittest.TestCase):
    def test_workflow_entries(self):
        sequences(workflow_entries, words("pause", "crash", "close", "new", "lost", "late"))

    def test_case_identity(self):
        for store in STORES:
            rng = random.Random(781)
            with opened(store) as (desk, _):
                def serve(run, data):
                    reply = dispatch(run, LOAN, LEND, data["call"])
                    receipt = run.act(LOAN, LEND, part="loan")
                    return StepOutcome.finish(tool=reply["status"], ref=receipt.action_id)

                seen = {}
                spellings = ("R-1", "R-1", "R-01", "r-1", "R-\uff11", "R-\u0661")
                trials = list(product(("order", "repair"), ("M-1001", "M-1002"), spellings))
                rng.shuffle(trials)
                for kind, subject, number in trials:
                    desk.wait(microseconds=rng.randint(1, 100))
                    who = replace(CLERK, id=rng.choice(("first", "second", "third")))
                    flow = Workflow("desk", "1", "serve", (
                        Step("serve", serve, capabilities={LOAN}, terminal=True),
                    ), case=Case(kind, "id", "R-#+"))
                    run = desk.run(who, subject=subject)
                    data = {"id": number, "call": str(rng.getrandbits(64))}
                    state = attempt(WorkflowRunner(flow).start, run, initial=data)
                    if number != "R-1" or (kind in seen and subject != seen[kind]):
                        assert isinstance(state, ContractViolation), (data, state)
                    elif subject == "M-1001":
                        assert state.status == "completed" and state.data["tool"] == "refused"
                        seen[kind] = subject
                    else:
                        assert state.status == "failed"
                    assert desk.library.did(LOAN) == len(seen)
                assert set(seen) == {"order", "repair"}

    def test_action_digest(self):
        from causeway.contracts.risk import RiskTier
        from causeway.stores import codec

        for kind in STORES:
            with opened(kind) as (desk, _):
                store = desk.store
                desk.run().act(LOAN, LEND, key="k")
                row, = store.actions()
                store.verify()
                for fields in (dict(receipt=None), dict(verifier_required=False),
                               dict(tier=RiskTier.R1_INTERNAL_READ), dict(given_ref="changed"),
                               dict(reason_code="changed"), dict(revision=0)):
                    with store._transaction() as db:
                        db.execute("UPDATE actions SET body=?",
                                   (codec.dumps(replace(row, **fields)),))
                    with self.assertRaises(EvidenceChainBroken):
                        store.verify()
                with store._transaction() as db:
                    db.execute("UPDATE actions SET body=?", (codec.dumps(row),))
                for column, value in (("binding", 0), ("principal_tag", "changed")):
                    with store._transaction() as db:
                        db.execute(f"UPDATE actions SET {column}=?", (value,))
                    with self.assertRaises(EvidenceChainBroken):
                        store.verify()
                    with store._transaction() as db:
                        db.execute("UPDATE actions SET binding=1")

    def test_erased_reply(self):
        profile = load_profile("general")
        rule = replace(profile.retention[0], days=30)
        profile = replace(profile, retention=(rule,), default_retention=rule.id)
        for kind in STORES:
            with opened(kind, profile=profile) as (desk, _):
                store = desk.store
                erased = []

                def dispose(store=store, erased=erased):
                    with elsewhere():
                        key = store.actions()[0].intent.action_id
                        desk.wait(minutes=16)
                        desk.guard.mark_unknown(key, by="desk", reason="stopped")
                        settle(desk, key, False)
                        desk.wait(days=40)
                        store.dispose(before=desk.now - timedelta(days=31),
                                      retention_class=rule.id, authority="records")
                        erased.append(store.action(key))

                desk.library.after = dispose
                attempt(desk.run().act, LOAN, LEND, key="k")
                row, = erased
                assert row.redacted and row == store.action(row.intent.action_id)
                event = store.events(run_id=row.intent.run_id)[-1]
                assert event.event_type == "tool.reply_observed"
                assert not event.payload and not event.protected_ref and not event.subject_ref
                store.verify()

    def test_one_lookup(self):
        for kind in STORES:
            with opened(kind) as (desk, _):
                key = lost(desk, desk.run())
                assert desk.guard.reconcile(key).verified
                desk.store.verify()

    def test_verdict_race(self):
        # While a verifier waits, a peer takes the lookup. Either can say no first.
        rng = random.Random(8303)
        for kind, first, later, start in product(STORES, (True, False), (True, False),
                                                  ("act", "lookup")):
            with opened(kind) as pair:
                desk, _ = pair
                called = []

                def verify(intent, result, called=called, desk=desk, start=start,
                           first=first, later=later):
                    if called:
                        return first
                    called.append(intent.action_id)
                    desk.wait(seconds=rng.randint(901, 1200))
                    if start == "act":
                        with elsewhere():
                            desk.guard.mark_unknown(intent.action_id, by="desk", reason="stopped")
                    attempt(desk.guard.reconcile, intent.action_id)
                    return later

                object.__setattr__(desk.platform.registry.get(LOAN), "verifier", verify)
                run = desk.run()
                if start == "act":
                    attempt(run.act, LOAN, LEND, key="k")
                else:
                    attempt(desk.guard.reconcile, lost(desk, run))
                row = desk.store.action(called[0])
                assert row.facts.disputed == (first != later)
                assert (row.facts.check == "failed") == (not first or not later)
                answers = [e.payload["verified"] for e in desk.store.events()
                           if "verified" in e.payload]
                assert answers[:2] == [first, later]
                desk.store.verify()

    def test_advice(self):
        # Follow the refusal literally, including any invitation to change the key.
        rng = random.Random(8302)
        for kind, (cap, args) in product(STORES, ((PAY, REFUND), ("send_notice", NOTICE))):
            with opened(kind) as (desk, _):
                _, old = desk.approved(cap, args)
                desk.library.after = raising(TimeoutError())
                assert isinstance(attempt(desk.resume, old), OutcomeUnknown)
                desk.library.after = lambda: None
                waiting = []

                def answer(there, old=old, cap=cap, args=args, waiting=waiting):
                    desk.wait(seconds=rng.randint(901, 1100))
                    with elsewhere():
                        settle(desk, old.action_id, False)
                        run = desk.run(replace(CLERK, authenticated_at=desk.now))
                        _, retry = desk.waiting(cap, args, run=run)
                        desk.vote(retry.approval_id, replace(LEAD, authenticated_at=desk.now))
                        waiting.append(retry)
                    return True

                desk.library.remembers = answer
                attempt(desk.guard.reconcile, old.action_id)
                retry, = waiting
                error = attempt(desk.resume, retry)
                if "new key" in str(error) or "new part" in str(error):
                    run = desk.run(replace(CLERK, authenticated_at=desk.now))
                    fresh = attempt(run.act, cap, args, key="another")
                    if isinstance(fresh, ApprovalRequired):
                        desk.vote(fresh.approval_id, replace(LEAD, authenticated_at=desk.now))
                        attempt(desk.resume, fresh)
                assert len(desk.library.landed) == 1
                assert isinstance(error, PolicyDenied) and error.retryable
                assert str(error) == (
                    "action: earlier delivery unresolved: settle the earlier action"
                )
                assert desk.status(retry.action_id) is ActionStatus.WAITING
                with self.assertWarnsRegex(UserWarning, "lookup never answered"):
                    settle(desk, old.action_id, True)
                for _ in range(rng.randint(1, 3)):
                    attempt(desk.resume, retry)
                assert len(desk.library.landed) == 1
                desk.store.verify()

    def test_takeover(self):
        # A dead worker leaves only its claim. A live peer must get the full interval.
        rng = random.Random(83)
        for kind, vote, alone in product(STORES, (False, True), (False, True)):
            with opened(kind) as (desk, _):
                store = desk.store
                key = lost(desk, desk.run())
                store.observe(store.action(key), checking=desk.now)
                desk.wait(seconds=rng.randint(1, 899))
                if not alone:
                    store.alone = lambda: False
                    with self.assertRaisesRegex(OutcomeUnknown, "lookup in progress"):
                        desk.guard.reconcile(key)
                    desk.wait(minutes=15)
                if vote:
                    settle(desk, key, True)
                else:
                    assert desk.guard.reconcile(key).verified
                assert any(e.payload.get("fact") == "takeover" for e in store.events())
                assert not store.action(key).checking
                store.verify()

    def test_crash(self):
        for kind in STORES:
            with opened(kind) as (desk, path):
                run = desk.run()
                run.keep_budget()
                for index, (image, landed) in enumerate(snapshots(desk, path, run), 1):
                    files = [image] if kind is SqliteStore else []
                    with (self.subTest(store=kind.__name__, crash_after_write=index),
                          kind(*files, clock=lambda: desk.now) as store):
                        if kind is MemoryStore:
                            with closing(sqlite3.connect(image)) as source:
                                source.backup(store._db)
                        desk.wait(seconds=1)
                        again = Desk(store, ToolLibrary(landed=landed), now=desk.now)
                        again.guard.recover()
                        caller = again.platform.rejoin(run.run_id, principal=CLERK,
                                                       workload=WORKLOAD)
                        watch(again, caller)
                        if landed:
                            assert caller.budget.snapshot()["tool_calls"] == 1
                        # A crash after the lookup but before verification leaves a
                        # confirmed delivery unverified. Recover both interrupted stages.
                        for row in store.actions():
                            if row.status is ActionStatus.UNVERIFIED:
                                assert row.delivery and row.verification_pending
                            elif row.status is not ActionStatus.UNKNOWN:
                                continue
                            attempt(again.guard.reconcile, row.intent.action_id)
                            watch(again, caller)
                        assert caller.act(LOAN, LEND, key="k").verified
                        assert len(landed) == 1
                        watch(again, caller)
                        store.verify()

    def test_late(self):
        # All orders of A returning before, inside or after B. Include agreements.
        ctx = multiprocessing.get_context("spawn")
        parent, child = ctx.Pipe()
        worker = ctx.Process(target=slow_worker, args=(child,))
        worker.start()
        child.close()
        try:
            for a, b, when in product((True, False), (True, False), ("before", "during", "after")):
                with self.subTest(abandoned=a, next=b, returns=when), opened(SqliteStore) as pair:
                    late(parent, *pair, b, a, when)
            parent.send(None)
            worker.join(10)
            assert worker.exitcode == 0
        finally:
            parent.close()
            if worker.is_alive():
                worker.kill()
                worker.join()
            worker.close()

    def test_inputs(self):
        for kind in STORES:
            with opened(kind) as (desk, _):
                with self.assertRaises(ConfigurationError):
                    RunBudget(max_tool_calls="false")
                run = desk.run()
                for value in (True, b"7", "7\n", None):
                    args = LEND | {"days": value}
                    if value is None:
                        del args["days"]
                    reply = attempt(run.act, LOAN, args, key="k")
                    assert isinstance(reply, CausewayError) and not desk.library.grants, value
                    watch(desk, run)
                assert run.act(LOAN, LEND, key="k").verified
                watch(desk, run)

    def test_missing(self):
        for kind in STORES:
            with opened(kind) as (desk, _):
                run = desk.run()
                key = lost(desk, run)
                desk.library.remembers = lambda there: None
                for _ in range(2):
                    assert isinstance(attempt(desk.guard.reconcile, key), OutcomeUnknown)
                    assert desk.status(key) == "unknown"
                    assert isinstance(attempt(run.act, LOAN, LEND, key="k"), OutcomeUnknown)
                    assert len(desk.library.grants) == 1
                    watch(desk, run)

    def test_rights(self):
        for kind, extra in product(STORES, (False, True)):
            with opened(kind) as (desk, _):
                run, wait = desk.approved()
                watch(desk, run)
                who = (replace(CLERK, entitlements=CLERK.entitlements | {"parking"})
                       if extra else replace(CLERK, roles=CLERK.roles - {"clerk"}))
                other = desk.run(who)
                result = attempt(other.act, PAY, REFUND, key="k-1")
                if extra:
                    assert result.action_id == wait.action_id and result.verified
                else:
                    assert isinstance(result, PolicyDenied)
                assert len(desk.library.landed) == int(extra)
                watch(desk, run, other)

    def test_stop(self):
        for kind in STORES:
            with opened(kind) as (desk, _):
                run, wait = desk.approved()
                watch(desk, run)
                desk.store.set_switch("capability:" + PAY, off=True, by="ops", reason="stop")
                watch(desk, run)
                assert desk.refused(lambda w=wait: desk.resume(w)) == "kill_switch"
                assert not desk.library.grants
                watch(desk, run)

    def test_vote(self):
        for kind in STORES:
            with opened(kind) as (desk, _):
                run, wait = desk.waiting()
                watch(desk, run)
                desk.wait(seconds=2)
                watch(desk, run)
                desk.vote(wait.approval_id)
                watch(desk, run)
                desk.wait(seconds=-1)
                watch(desk, run)
                assert isinstance(attempt(desk.resume, wait), ApprovalRequired)
                assert not desk.library.landed
                watch(desk, run)
                desk.wait(seconds=1)
                watch(desk, run)
                assert desk.resume(wait).verified
                watch(desk, run)

    def test_lapse(self):
        for kind in STORES:
            with opened(kind) as (desk, _):
                run, wait = desk.approved()
                watch(desk, run)
                # At the common deadline the question closes with its votes.
                desk.wait(hours=4)
                watch(desk, run)
                assert desk.refused(lambda wait=wait: desk.resume(wait)) == "approval_expired"
                assert not desk.library.landed
                watch(desk, run)
                fresh = desk.run(replace(CLERK, authenticated_at=desk.now))
                _, again = desk.approved(run=fresh, signed_in=desk.now)
                assert again.approval_id != wait.approval_id
                watch(desk, run, fresh)
                assert desk.resume(again).verified and len(desk.library.landed) == 1
                watch(desk, run, fresh)

    def test_release(self):
        for kind in STORES:
            with opened(kind) as (desk, _):
                run, wait = desk.approved()
                watch(desk, run)
                old = desk.platform
                desk.platform = Platform.build(replace(old.spec, version="2"), store=desk.store,
                                               signer=old.signer, clock=old.clock)
                watch(desk, run)
                assert attempt(run.act, PAY, REFUND, key="k-1").reason_code == "stale_code"
                watch(desk, run)
                result = attempt(desk.run().act, PAY, REFUND, key="k-1")
                assert result.reason_code == "stale_code" and result.action_id == wait.action_id
                assert not desk.library.grants and desk.status(wait.action_id) == "stale"
                watch(desk, run)

    def test_denied(self):
        def denied(desk, steps):
            run, wait = desk.waiting()
            watch(desk, run)
            desk.vote(wait.approval_id, outcome=DecisionOutcome.DENIED)
            watch(desk, run)
            for step in steps:
                desk.wait(microseconds=1)
                if step == "wait":
                    desk.wait(minutes=16)
                else:
                    caller = run if step == "repeat" else desk.run()
                    reply = attempt(caller.act, PAY, REFUND, key="k-1")
                    assert isinstance(reply, PolicyDenied)
                    assert not desk.store.actions(status=ActionStatus.WAITING)
                assert desk.status(wait.action_id) == "denied" and not desk.library.grants
                watch(desk, run)

        sequences(denied, words("repeat", "other", "wait"))

    def test_changed(self):
        sequences(repeat, [("change",)])
        for kind in STORES:
            with opened(kind) as (desk, _):
                run, wait = desk.approved()
                watch(desk, run)
                for field, value in (("amount", "41.00"), ("member_id", "M-1002")):
                    different = REFUND | {field: value}
                    result = attempt(desk.run().act, PAY, different, key="k-1")
                    assert isinstance(result, PolicyDenied), (field, result)
                    assert not desk.library.grants
                    watch(desk, run)
                assert desk.resume(wait).verified
                assert len(desk.library.landed) == 1
                watch(desk, run)

    def test_key(self):
        sequences(repeat, words("repeat", "other", "change"))

    def test_lookups(self):
        answers = ("yes", "no", "silence")
        sequences(lookup, [*words(*answers), *permutations(answers)])

    def test_verdict(self):
        for kind, verdict, detail in product(STORES, (None, False, True), (True, False)):
            with opened(kind) as (desk, _):
                run = desk.run()
                key = lost(desk, run)
                desk.library.confirms = verdict
                if detail:
                    desk.library.remembers = lambda there: CapabilityResult(external_ref="REF-1")
                attempt(desk.guard.reconcile, key)
                assert desk.store.action(key).receipt.verified is verdict
                watch(desk, run)
                desk.library.confirms = True
                attempt(desk.guard.reconcile, key)
                assert desk.store.action(key).receipt.verified is (verdict is not False)
                assert len(desk.library.grants) == 1
                watch(desk, run)

    def test_budget(self):
        sequences(spend, words("act", "guard", "tool", "rejoin"))
        for kind in STORES:
            with opened(kind) as (desk, path):
                run = desk.run(budget=RunBudget(max_tool_calls=1))
                run.keep_budget()
                assert run.act("read_member", READ).output
                watch(desk, run)
                if kind is SqliteStore:
                    desk.store.close()
                with (SqliteStore(path, clock=lambda: NOW) if kind is SqliteStore
                      else desk.store) as store:
                    again = Desk(store, desk.library)
                    other = again.platform.rejoin(run.run_id, principal=CLERK, workload=WORKLOAD)
                    assert other.budget.snapshot()["tool_calls"] == 1
                    with self.assertRaises(BudgetExhausted):
                        other.act("read_member", READ)
                    assert len(desk.library.grants) == 1
                    watch(again, other)

    def test_privacy(self):
        sequences(repeat, [("other",)])

    def test_disposal(self):
        profile = load_profile("general")
        scheduled = replace(profile, retention=(replace(profile.retention[0], days=1),))
        for kind in STORES:
            with opened(kind, profile=scheduled) as (desk, _):
                run = desk.run()
                receipt = run.act(LOAN, LEND, key="k")
                assert receipt.output
                watch(desk, run)
                run.end()
                watch(desk, run)
                before = [e.event_hash for e in desk.store.events()]
                rule = desk.profile.retention[0]
                desk.wait(days=rule.days + 2)
                assert desk.store.dispose(before=desk.now - timedelta(days=rule.days),
                                          retention_class=rule.id, authority="records")
                row = desk.store.action(receipt.action_id)
                assert row.redacted and not row.intent.arguments and not row.receipt.output
                assert [e.event_hash for e in desk.store.events()][:len(before)] == before
                desk.store.verify()
                watch(desk, run)

    def report(self, steps):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "report"
            path.write_text(json.dumps([["case"], [["case", *step, ""] for step in steps]]))
            return check_report(path, ["case"])

    def test_complete(self):
        for result in ("passed", "failed"):
            steps = [("setup", "passed"), ("call", result), ("teardown", "passed")]
            assert self.report(steps) == {"case": result == "failed"}

    def test_incomplete(self):
        for length in range(4):
            for steps in product(("setup", "call", "teardown"), repeat=length):
                phases = [(name, "passed") for name in steps]
                if steps == ("setup", "call", "teardown"):
                    phases[1] = ("call", "skipped")
                with self.assertRaises(RuntimeError, msg=phases):
                    self.report(phases)

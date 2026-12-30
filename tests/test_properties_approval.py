"""A veto is final, a yes can lapse, and only one start spends the question."""
import multiprocessing
import random
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

from causeway.contracts.delegation import BreakGlass
from causeway.contracts.human import DecisionOutcome
from causeway.errors import ApprovalRequired, CausewayError, EvidenceChainBroken, ReplayDetected
from causeway.profiles import load_profile
from causeway.stores import MemoryStore, SqliteStore
from guard_kit import AUDITOR, AUTHORITY, CLERK, LEAD, LEND, SECOND_LEAD, fields_only
from store_helpers import NOW, approval_for, begin, move, proposed, record, vote_event, vote_on
from test_properties_sequences import STORES, opened

YES, NO = DecisionOutcome.APPROVED, DecisionOutcome.DENIED
TICK = timedelta(microseconds=1)
END = NOW + timedelta(seconds=1)


@contextmanager
def question(kind):
    with TemporaryDirectory() as folder:
        path = Path(folder) / "one.db"
        with kind(*([] if kind is MemoryStore else [path]), clock=lambda: NOW) as store:
            row = record()
            store.create_action(row, proposed(row))
            item = approval_for(row)
            move(store, row, "human.approval_requested", approval=item)
            vote = vote_on(item, expires_at=END)
            store.add_vote(vote, vote_event(item))
            yield store, row, item, path


def spend(store, row, item, now, **changes):
    return begin(store, row, revision=1, approval_id=item.approval_id, now=now, **changes)


def contender(store, row, item, barrier):
    barrier.wait(timeout=15)
    try:
        spend(store, row, item, END - TICK)
        return 1
    except ReplayDetected:
        return 0


def other_process(path, row, item, barrier, pipe):
    with SqliteStore(path, clock=lambda: END - TICK) as store:
        pipe.send(contender(store, row, item, barrier))


class TestHistories(unittest.TestCase):
    def test_last_instant(self):
        for kind in STORES:
            with question(kind) as (store, row, item, _):
                saved = spend(store, row, item, END - TICK)
                assert saved.approvers and store.approval(item.approval_id)[2]
                store.verify()

    def test_expiry(self):
        for kind in STORES:
            with question(kind) as (store, row, item, _):
                with self.assertRaises(ApprovalRequired):
                    spend(store, row, item, END)
                assert not store.approval(item.approval_id)[2]

    def test_rollback(self):
        for kind in STORES:
            with question(kind) as (store, row, item, _):
                before = store.head()
                with self.assertRaises(CausewayError):
                    spend(store, row, item, END - TICK, invalid_change=True)
                assert before == store.head() and not store.approval(item.approval_id)[2]
                spend(store, row, item, END - TICK)
                store.verify()

    def test_race(self):
        # Share the memory store between threads. Two processes open the durable store.
        for kind in STORES:
            with question(kind) as (store, row, item, path):
                if kind is MemoryStore:
                    barrier = Barrier(2)
                    with ThreadPoolExecutor(1) as worker:
                        other = worker.submit(contender, store, row, item, barrier)
                        assert contender(store, row, item, barrier) + other.result() == 1
                else:
                    ctx = multiprocessing.get_context("spawn")
                    barrier = ctx.Barrier(2)
                    receive, send = ctx.Pipe(False)
                    proc = ctx.Process(target=other_process, args=(path, row, item, barrier, send))
                    with receive, send:
                        proc.start()
                        won = contender(store, row, item, barrier)
                        proc.join(20)
                        assert proc.exitcode == 0 and receive.poll() and won + receive.recv() == 1
                assert store.approval(item.approval_id)[2]
                store.verify()

    def test_denial(self):
        for kind in STORES:
            with opened(kind) as (desk, _):
                _, wait = desk.approved()
                desk.wait(seconds=1)
                desk.vote(wait.approval_id, SECOND_LEAD, NO)
                tally = desk.platform.approvals.tally(
                    wait.approval_id, reader=AUDITOR, now=desk.now)
                assert tally.standing == "denied" and tally.deciders == (SECOND_LEAD.id,)

    def test_digest(self):
        for kind in STORES:
            for table in ("approvals", "votes"):
                with question(kind) as (store, _, _, _):
                    store.verify()
                    # Whitespace changes the physical row but no decoded field.
                    with store._transaction() as db:
                        db.execute(f"UPDATE {table} SET body=body || ' '")
                    with self.assertRaises(EvidenceChainBroken):
                        store.verify()

    def test_histories(self):
        """Independent model. All votes share the end set when the question opened."""
        people = [LEAD, replace(LEAD, id=LEAD.id.upper()), SECOND_LEAD]
        change = fields_only("refund_deposit", lambda c: replace(
            c, approval=replace(AUTHORITY, quorum=2)))
        for kind in STORES:
            rng = random.Random(8701)
            for prefix in ("aAb!", "a~Ab!", "a-!b", "-a", "ab~!", "aX", "ab!", "a"):
                with opened(kind, change=change) as (desk, _):
                    run, wait = desk.waiting()
                    key = wait.approval_id
                    live = set()
                    final = None
                    for step in prefix + "".join(rng.choices("aAb-!X~", k=5)):
                        desk.wait(seconds=rng.randint(1, 4), minutes=31 if step == "~" else 0)
                        if step == "X" and not final:
                            run.end()
                            final = "closed"
                        elif step == "!" and not final:
                            if len(live) == 2:
                                desk.resume(wait)
                                final = "spent"
                            else:
                                with self.assertRaises(ApprovalRequired):
                                    desk.resume(wait)
                        elif step in "aAb-":
                            who = people["aAb".index(step)] if step != "-" else LEAD
                            name = who.id.lower()
                            allowed = not final and (step == "-" or name not in live)
                            try:
                                desk.vote(key, who, NO if step == "-" else YES, signed_in=desk.now)
                            except CausewayError as exc:
                                assert not allowed, (prefix, step, exc)
                                assert "new key" not in str(exc) and "new part" not in str(exc)
                            else:
                                assert allowed, (prefix, step)
                                if step == "-":
                                    final = "denied"
                                else:
                                    live.add(name)
                        tally = desk.platform.approvals.tally(key, reader=AUDITOR, now=desk.now)
                        assert tally.standing == (final or (
                            "approved" if len(live) == 2 else "pending"
                        )), (prefix, step, tally)
                        assert desk.library.did("refund_deposit") == int(final == "spent")
                        assert desk.store.approval(key)[2] == (final == "spent")
                        assert (key in {q.approval_id for q in desk.queue()}) == (not final)
                        desk.store.verify()

    def test_late_event(self):
        from store_helpers import review

        for kind in STORES:
            with question(kind) as (store, row, item, _):
                before = spend(store, row, item, END - TICK)
                follow_up = approval_for(row, after_the_fact=True)
                review(store, follow_up)
                at = follow_up.expires_at + TICK
                vote = vote_on(follow_up, "second", decided_at=at, expires_at=at + TICK)
                store.add_vote(vote, vote_event(follow_up, "second"))
                assert store.events()[-1].payload.get("late") is True
                assert store.action(follow_up.action_id) == before
                store.verify()

    def test_review(self):
        profile = load_profile("general")
        rule = replace(profile.retention[0], days=30)
        profile = replace(profile, retention=(rule,), default_retention=rule.id)
        change = fields_only("lend_tool", lambda c: replace(c, approval=AUTHORITY))
        for kind in STORES:
            for answer in (YES, NO):
                with opened(kind, change=change, profile=profile) as (desk, _):
                    desk.library.facts["member_in_good_standing"] = False
                    run = desk.run(emergency=BreakGlass("flood", CLERK.id,
                                                       desk.now + timedelta(days=1)))
                    receipt = run.act("lend_tool", LEND, key="k")
                    run.end()
                    entry, = desk.queue()
                    before = desk.store.action(receipt.action_id)
                    desk.wait(days=40)
                    desk.vote(entry.approval_id, LEAD, answer, signed_in=desk.now)
                    event = desk.store.events()[-1]
                    assert event.payload["late"] and desk.store.action(receipt.action_id) == before
                    assert not desk.queue()
                    desk.wait(days=40)
                    desk.store.dispose(before=desk.now - timedelta(days=31),
                                       retention_class=rule.id, authority="records")
                    assert desk.store.action(receipt.action_id).redacted
                    desk.store.verify()

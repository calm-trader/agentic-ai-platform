"""Compare one-action lookup with ordinary reconciliation, including a live store."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import replace
from datetime import timedelta

import pytest

from causeway.contracts.store import ActionStatus as S
from causeway.errors import CausewayError, ConfigurationError, OutcomeUnknown
from causeway.evidence import events
from causeway.profiles import load_profile
from causeway.runtime.workflow import StepOutcome
from causeway.sdk import Platform
from causeway.stores import MemoryStore, SqliteStore
from guard_kit import LEAD, LEND, NOW, Desk, raising
from test_guard_stuck import in_doubt
from test_review_people import one_step


def recover(d, action, **overrides):
    options = dict(store=d.store, signer=d.platform.signer, judge=d.judge,
                   credentials=d.broker, clock=lambda: d.now)
    return Platform.recover(d.platform.spec, action, **(options | overrides))


def result(call):
    try:
        return call().result_class.value
    except CausewayError as exc:
        return type(exc).__name__


def compare(d, action):
    before = d.store.head()
    a = result(lambda: recover(d, action))
    b = result(lambda: d.guard.reconcile(action))
    assert a == b and d.store.head() == before


def test_states():
    with MemoryStore() as store:
        d = Desk(store)
        def during(status):
            (record,) = store.actions(status=status)
            compare(d, record.intent.action_id)
        d.judge.when_asked = lambda: during(S.PROPOSED)
        d.library.before = lambda: during(S.STARTED)
        run, pause = d.waiting()
        compare(d, pause.action_id)
        d.vote(pause.approval_id)
        d.judge.when_asked = lambda: None
        d.resume(pause)
        d.library.before = lambda: None
        compare(d, pause.action_id)
        run.end()
        store.verify()


def test_failed_check():
    with MemoryStore() as store:
        d = Desk(store)
        d.library.confirms = False
        with suppress(OutcomeUnknown):
            d.run().act("lend_tool", LEND, key="one")
        (record,) = store.actions(status=S.UNVERIFIED)
        action = record.intent.action_id
        assert result(lambda: recover(d, action)) == "OutcomeUnknown"
        assert store.action(action).receipt.verified is False
        compare(d, action)
        d.platform.approvals.settle(action_id=action, happened=True, person=LEAD, now=d.now,
                                    reason="The loan is on file")
        compare(d, action)


def test_ended():
    with MemoryStore() as store:
        d = Desk(store)
        run = d.run()
        d.library.after = raising(TimeoutError())
        with suppress(OutcomeUnknown):
            run.act("lend_tool", LEND, key="one")
        run.end()
        (record,) = store.actions(status=S.UNKNOWN)
        assert store.load_run(run.run_id)["status"] == "cancelled"
        assert recover(d, record.intent.action_id).verified
        assert store.load_run(run.run_id)["status"] == "cancelled"
        assert d.library.did("lend_tool") == 1


def test_disposed():
    now = NOW
    with MemoryStore(clock=lambda: now) as store:
        profile = load_profile("general")
        keep = tuple(replace(rule, days=30) for rule in profile.retention)
        d = Desk(store, profile=replace(profile, retention=keep))
        run = d.run()
        loan = run.act("lend_tool", LEND, key="one")
        run.end()
        klass = store.action(loan.action_id).retention_class
        now = d.now = NOW + timedelta(days=32)
        assert recover(d, loan.action_id).verified
        store.dispose(before=NOW+timedelta(days=1), retention_class=klass, authority="schedule")
        assert store.action(loan.action_id).redacted
        before = store.head()
        with pytest.raises(ConfigurationError) as error:
            recover(d, loan.action_id)
        assert str(error.value) == "recovery: record disposed of: check the original system"
        assert result(lambda: d.guard.reconcile(loan.action_id)) == "duplicate"
        assert store.head() == before


@pytest.mark.parametrize("helper", [False, True])
def test_workflow(helper):
    def serve(run, data):
        worker = run.spawn(capabilities=frozenset({"lend_tool"})) if helper else run
        worker.act("lend_tool", LEND, part="one")
        return StepOutcome.finish(done=True)

    with MemoryStore() as store:
        d = Desk(store)
        d.library.after = raising(TimeoutError())
        runner, run = one_step(serve, "lend_tool"), d.run()
        assert runner.start(run, initial={"case": "A"}).status.value == "blocked"
        d.library.after = lambda: None
        (record,) = store.actions(status=S.UNKNOWN)
        assert recover(d, record.intent.action_id).verified
        assert runner.resume(run).data == {"case": "A", "done": True}
        assert d.library.did("lend_tool") == 1
        store.verify()


def test_parallel(tmp_path):
    path = tmp_path / "race.db"
    with SqliteStore(path) as store:
        d = Desk(store)
        action = in_doubt(d)
        before = store.head()
        for env in ("production", "bad"):
            try:
                recover(d, action, environment=env)
            except ConfigurationError:
                assert before == store.head()
            else:
                raise AssertionError(env)
        from threading import Event
        entered, release = Event(), Event()

        def wait(present):
            entered.set()
            assert release.wait(10)
            return present

        d.library.remembers = wait

        def check(_):
            with SqliteStore(path) as other:
                return result(lambda: recover(d, action, store=other))

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(check, 0)
            try:
                assert entered.wait(10)
                assert pool.submit(check, 1).result() == "OutcomeUnknown"
            finally:
                release.set()
            assert first.result() == "success"
        assert d.status(action) == S.SUCCEEDED
        assert len(d.events(events.ACTION_RECONCILED)) == 1
        assert recover(d, action).verified and d.library.did("lend_tool") == 1
        store.verify()


def test_stopped(tmp_path):
    path, backup = tmp_path / "live.db", tmp_path / "backup.db"
    with SqliteStore(path) as store:
        d = Desk(store)
        action = in_doubt(d)
        SqliteStore.back_up(path, backup, by="ops")
        d.platform.set_switch("all", off=True, by="ops", reason="inventory")
        with SqliteStore(backup) as copy:
            for target in (store, copy):
                before = target.head()
                assert target.switched_off(["all"])
                assert recover(d, action, store=target).verified
                assert target.switched_off(["all"])
                # The lookup takes its claim in the ledger before the reply.
                assert target.head().sequence == before.sequence + 3
                assert [e.event_type for e in target.events(after=before.sequence)] == [
                    events.ACTION_OBSERVED, events.REPLY_OBSERVED, events.ACTION_RECONCILED,
                ]
                target.verify()
        assert d.library.did("lend_tool") == 1

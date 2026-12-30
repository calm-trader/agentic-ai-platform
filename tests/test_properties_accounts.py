"""Charge the original day. Replaying a worker or pipe cannot replace a newer one."""
import random
import unittest
from dataclasses import replace
from datetime import timedelta

from causeway.adapters.session import Session, SessionRun
from causeway.contracts.judgment import Noul, Usage
from causeway.contracts.store import EventDraft, model_day
from causeway.errors import ContractViolation, EvidenceChainBroken, PolicyDenied
from causeway.evidence import reconstruct
from causeway.life import release, signin
from causeway.profiles import load_profile
from causeway.registry.capability import RiskTier
from causeway.runtime.budgets import observe_session
from guard_kit import CLERK, NOW, WORKLOAD
from test_properties_sequences import STORES, opened


def pipe(desk):
    return SessionRun(desk.platform, Session(
        replace(CLERK, authenticated_at=desk.now), WORKLOAD, "lending", subject="M-1001",
        capabilities=desk.platform.registry.ids(), lifetime=timedelta(seconds=10), id="pipe",
    ))


def ask(run):
    run.ask("ordinary", {"q": Noul("Read?")}, risk_tier=RiskTier.R1_INTERNAL_READ)


def measured(desk, usage):
    judge = desk.judge.inner

    class Measured:
        model_id = judge.model_id

        def ask(self, *args, **kwargs):
            return replace(judge.ask(*args, **kwargs), usage=usage)

    desk.judge.inner = Measured()


class TestAccounts(unittest.TestCase):
    def test_partial(self):
        for kind in STORES:
            rng = random.Random(89)
            for missing in rng.sample([0, 1], 2):
                with opened(kind) as (desk, _):
                    run = desk.run()
                    counts = [rng.randrange(1, 20), rng.randrange(1, 20)]
                    counts[missing] = None
                    measured(desk, Usage(*counts))
                    desk.wait(microseconds=1)
                    ask(run)
                    reserved = desk.events("model.called")[0].payload["reserved_tokens"]
                    assert run.model_use.tokens == max(reserved, sum(x or 0 for x in counts))
                    assert run.model_use.unmeasured_calls == 1 and not run.model_use.open_calls
                    desk.store.verify()

    def test_marks(self):
        for kind in STORES:
            for sql in ("UPDATE run_labels SET seen='later'",
                        "UPDATE settings SET value='{}' WHERE name LIKE 'schedule:%'"):
                with opened(kind) as (desk, _):
                    run = desk.run()
                    desk.store.add_run_labels(run.run_id, frozenset({"loan", "hold"}))
                    desk.store.verify()
                    with desk.store._transaction() as db:
                        assert db.execute(sql).rowcount
                    with self.assertRaises(EvidenceChainBroken):
                        desk.store.verify()

    def test_midnight(self):
        for kind in STORES:
            with opened(kind) as (desk, _):
                desk.now = NOW.replace(hour=23, minute=59, second=59)
                run = desk.run()
                day = model_day(run.model_use.person, desk.now.date())
                measured(desk, Usage(1, 2))
                desk.judge.when_asked = lambda: desk.wait(seconds=2)
                ask(run)
                assert desk.store.load_run(day)["tokens"] == run.model_use.tokens == 3
                assert not desk.store.load_run(model_day(run.model_use.person, desk.now.date()))
                desk.store.verify()

    def test_loss(self):
        profile = load_profile("general")
        scheduled = replace(profile, retention=(replace(profile.retention[0], days=1),))
        for kind in STORES:
            rng = random.Random(890)
            for late in rng.sample([True, False], 2):
                with opened(kind, profile=scheduled) as (desk, _):
                    desk.now = NOW.replace(hour=23, minute=59, second=59)
                    run = desk.run()
                    day = model_day(run.model_use.person, desk.now.date())
                    budgets = desk.platform.models._budgets
                    save, replies = budgets.settle, []

                    def stop(key, *, event, replies=replies):
                        replies.append(event)
                        raise SystemExit

                    budgets.settle = stop
                    with self.assertRaises(SystemExit):
                        ask(run)
                    desk.wait(seconds=rng.randrange(2, 50))
                    run.end()
                    run.end()
                    reserved = desk.events("model.called")[0].payload["reserved_tokens"]
                    lost, = desk.events("model.refused")
                    assert lost.payload["lost"] and lost.payload["charged_tokens"] == reserved
                    with self.assertRaises(ContractViolation):
                        desk.store.append(replies[0])
                    if late:
                        rule = next(r for r in desk.profile.retention
                                    if r.id == desk.profile.default_retention)
                        desk.wait(days=rule.days + 2)
                        desk.store.dispose(before=desk.now - timedelta(days=rule.days),
                                           retention_class=rule.id, authority="records")
                        assert set(desk.store.load_run(run.run_id)) == {"status"}
                        save(run.run_id, event=replies[0])
                        with self.assertRaises(ContractViolation):
                            save(run.run_id, event=replies[0])
                        answer, = desk.events("model.answered")
                        assert answer.protected_ref is None
                        assert answer.payload["late"] and answer.payload["charged_tokens"] == 0
                    assert not reconstruct(desk.store, run.run_id).open_model_calls
                    assert desk.store.load_run(day)["tokens"] == run.model_use.tokens == reserved
                    assert not desk.store.load_run(model_day(run.model_use.person, desk.now.date()))
                    desk.store.verify()

    def test_sessions(self):
        for kind in STORES:
            with opened(kind) as (desk, _):
                old = pipe(desk)
                handle = old.current()
                desk.wait(seconds=1)
                new = pipe(desk)
                with self.assertRaises(PolicyDenied):
                    handle.end()
                old.close()
                assert new.current().run_id == old.run_id
                rng = random.Random(891)
                key = "sign"
                latest = None
                for i in (0, 1, *rng.choices(range(6), k=16)):
                    desk.wait(microseconds=rng.randint(-3, 7))
                    stamp = NOW + timedelta(microseconds=i)
                    until = desk.now + timedelta(microseconds=rng.randint(-2, 12))
                    if not latest or stamp > latest[0]:
                        latest = stamp, until
                    elif stamp == latest[0] and latest[1]:
                        latest = stamp, min(until, latest[1])
                    if stamp == latest[0] and latest[1] and latest[1] <= desk.now:
                        latest = stamp, None
                    live = observe_session(desk.store, key, stamp, desk.now,
                                           until=until, opening=True)
                    assert live == (stamp == latest[0] and latest[1] is not None)
                    assert desk.store.load_run(key + "/tools")["session"] == latest
                desk.store.verify()

    def test_locked_expiry(self):
        for kind in STORES:
            with opened(kind) as (desk, _):
                active = pipe(desk)
                handle = active.current()
                caller = handle.delegation
                desk.wait(microseconds=9999999)
                # The last instant passes while the model start is being admitted.
                with self.assertRaises(PolicyDenied), desk.store._transaction() as db:
                    desk.wait(microseconds=1)
                    desk.store._admit(db, handle.run_id, handle.tenant,
                                      (caller, desk.guard._release))
                desk.wait(seconds=-1)
                with self.assertRaises(PolicyDenied):
                    active.current()
                desk.store.verify()

    def test_current(self):
        for kind in STORES:
            with opened(kind) as (desk, _):
                current = pipe(desk)
                desk.wait(microseconds=9999999)
                current.current()
                desk.wait(microseconds=1)
                with self.assertRaises(PolicyDenied):
                    current.current()
                desk.wait(seconds=-1)
                with self.assertRaises(PolicyDenied):
                    current.current()
                assert signin.close({"session": (NOW, None)}, NOW, True) == "close"
                desk.store.verify()

    def test_forward(self):
        for kind in STORES:
            with opened(kind) as (desk, _):
                desk.wait(seconds=1)
                active = desk.store.installed(desk.platform.spec.name)
                assert release.work(active, desk.platform.guard._release[1]) == "serve"

    def test_releases(self):
        for kind in STORES:
            rng = random.Random(892)
            with opened(kind) as (desk, _):
                event = desk.events("platform.started")[0]
                first = event.payload
                current = first["release"]
                seen = {current}
                extras = rng.choices(["next", "later", "back"], k=6)
                for build in ("next", first["release"], "back", "next", *extras):
                    desk.wait(microseconds=rng.randrange(1, 50))
                    payload = {**first, "release": build}
                    if build == "back":
                        payload["agent_version"] = "2"
                    desk.store.use_default_retention(desk.profile.default_retention,
                        start=EventDraft(event.domain, event.event_type, event.run_id,
                                         event.tenant, event.actor, payload))
                    if build not in seen and (build == "back" or current != "back"):
                        seen.add(build)
                        current = build
                    active = desk.store.installed(first["app"])
                    assert active.rules == current
                    for worker in seen:
                        expected = "serve" if worker == current else "settle"
                        assert release.work(active, worker) == expected
                desk.store.verify()

    def test_family(self):
        for kind in STORES:
            rng = random.Random(893)
            with opened(kind) as (desk, _):
                start = desk.events("platform.started")[0]
                names = start.payload["capability_ids"]
                a, b, c = rng.sample(["loan", "lend", "issue"], 3)

                def install(build, active, old, new, desk=desk, start=start,
                            names=names, rng=rng):
                    desk.wait(microseconds=rng.randrange(1, 40))
                    facts = {**start.payload, "release": build, "capability_ids": names + active,
                             "formerly": old, "successors": new}
                    draft = EventDraft(start.domain, start.event_type, start.run_id,
                                       start.tenant, start.actor, facts)
                    desk.store.use_default_retention(desk.profile.default_retention, start=draft)

                install("one", [a], [], [])
                install("two", [b], [a], [b])
                install("three", [c], [a, b], [c, c])
                history = [e.payload for e in desk.events("platform.started")]
                assert release.families(history)[a] == {a, b, c}
                with self.assertRaises(ContractViolation):
                    install("four", [a, c], [b], [c])
                assert desk.store.installed(start.payload["app"]).rules == "three"
                desk.store.verify()

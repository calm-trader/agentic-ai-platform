"""One worker until a pause. A closed case keeps the effects it already made."""
import random
import unittest
from dataclasses import replace
from datetime import timedelta

from causeway.errors import ApprovalRequired, EvidenceChainBroken, PolicyDenied
from causeway.evidence import reconstruct
from causeway.life import run as rules
from causeway.profiles import load_profile
from causeway.runtime import Case, Step, StepOutcome, Workflow, WorkflowRunner
from guard_kit import LEND, OPERATOR, READ, REFUND
from test_properties_sequences import LOAN, PAY, STORES, opened

CASE = {"case": "A"}


def flow(serve, cap=PAY):
    return WorkflowRunner(Workflow("desk", "1", "serve", (
        Step("serve", serve, terminal=True, capabilities={cap}),
    ), case=Case("visit", "case", "@")))


def ask(run, data):
    run.act(PAY, REFUND, part="pay")
    return StepOutcome.finish()


def check(desk, run, expected):
    desk.wait(microseconds=1)
    assert desk.store.load_run(run.run_id)["status"] == expected
    assert reconstruct(desk.store, run.run_id).status == expected


class TestRuns(unittest.TestCase):
    def test_vote(self):
        for kind in STORES:
            with opened(kind) as (desk, _):
                run, runner = desk.run(), flow(ask)
                pause = runner.start(run, initial=CASE)
                check(desk, run, "waiting")
                desk.vote(pause.pending_approval_id)
                desk.wait(microseconds=1)
                runner.resume(run)
                check(desk, run, "completed")
                assert desk.library.did(PAY) == 1

    def test_histories(self):
        for kind in STORES:
            rng = random.Random(880)
            for _ in range(6):
                with opened(kind) as (desk, _):
                    run, runner = desk.run(), flow(ask)
                    pause = runner.start(run, initial=CASE)
                    voted, status = False, "waiting"
                    for _ in range(8):
                        check(desk, run, status)
                        desk.wait(microseconds=rng.randrange(1, 20))
                        choices = ["resume", "resume", "close", "operator"]
                        if not voted:
                            choices += ["vote"] * 4
                        move = rng.choice(choices)
                        if move == "vote":
                            desk.vote(pause.pending_approval_id)
                            voted = True
                        elif move == "resume":
                            pause = runner.resume(run)
                            if voted:
                                status = "completed"
                        else:
                            if move == "close":
                                run.end()
                            else:
                                desk.platform.end_run(run.run_id, person=OPERATOR,
                                                      reason="the worker has stopped")
                            status = "cancelled"
                        if status != "waiting":
                            break
                    check(desk, run, status)
                    assert desk.library.did(PAY) == int(status == "completed")
                    desk.store.verify()

    def test_close(self):
        for kind in STORES:
            with opened(kind) as (desk, _):
                for operator in (True, False):
                    run = desk.run()
                    flow(ask).start(run, initial=CASE)
                    check(desk, run, "waiting")
                    if operator:
                        desk.platform.end_run(run.run_id, person=OPERATOR,
                                                  reason="old worker has stopped")
                    else:
                        run.end()
                    check(desk, run, "cancelled")
                    why = desk.refused(lambda handle=run: handle.act("read_member", READ))
                    assert why == "run_ended"
                    assert run.end().status == "cancelled"
                assert not desk.library.did(PAY)

    def test_step(self):
        from causeway.runtime.workflow import check_step
        check_step("r", LOAN, state={"allowed": [LOAN]})
        with self.assertRaises(PolicyDenied):
            check_step("r", PAY, state={"allowed": [LOAN]})

    def test_crashes(self):
        for kind in STORES:
            rng = random.Random(88)
            for crash in rng.sample(range(4), 4):
                with opened(kind) as (desk, _):
                    deaths = [crash]

                    def visit(index, step_rng=rng, death=deaths):
                        def step(worker, data):
                            desk.wait(microseconds=step_rng.randrange(1, 50))
                            if index == death[0]:
                                raise SystemExit
                            if index == 1:
                                worker.act(LOAN, LEND, part="loan")
                            if index < 2:
                                return StepOutcome.go(f"s{index+1}")
                            return StepOutcome.finish()
                        return step
                    runner = WorkflowRunner(Workflow("desk", "1", "s0", tuple(
                        Step(f"s{i}", visit(i), terminal=i == 2,
                             edges={f"s{i+1}"} if i < 2 else set(), capabilities={LOAN})
                        for i in range(3)
                    ), case=Case("visit", "case", "@")))
                    run = desk.run()
                    if crash == 3:
                        runner.start(run, initial=CASE)
                        check(desk, run, "completed")
                    else:
                        with self.assertRaises(SystemExit):
                            runner.start(run, initial=CASE)
                        check(desk, run, "running")
                        with self.assertRaises(PolicyDenied):
                            runner.resume(run)
                        assert desk.library.did(LOAN) == int(crash > 1)
                        if rng.choice((True, False)):
                            run.end()
                        else:
                            desk.platform.end_run(run.run_id, person=OPERATOR,
                                                  reason="old worker has stopped")
                        check(desk, run, "cancelled")
                    deaths[0] = -1
                    other = desk.run()
                    runner.start(other, initial=CASE)
                    check(desk, other, "completed")
                    assert desk.library.did(LOAN) == 1

    def test_open(self):
        def try_finish(run, data):
            with self.assertRaises(ApprovalRequired):
                ask(run, data)
            return StepOutcome.finish()

        for kind in STORES:
            with opened(kind) as (desk, _):
                run = desk.run()
                flow(try_finish).start(run, initial=CASE)
                check(desk, run, "blocked")
                run.end()
                check(desk, run, "cancelled")

    def test_disposal(self):
        profile = load_profile("general")
        scheduled = replace(profile, retention=(replace(profile.retention[0], days=1),))
        for kind in STORES:
            with opened(kind, profile=scheduled) as (desk, _):
                run = desk.run()
                assert rules.derive(None, known=False) == "empty"
                assert rules.derive(desk.store.load_run(run.run_id)) == "plain"
                run.end()
                rule = desk.profile.retention[0]
                desk.wait(days=rule.days + 2)
                desk.store.dispose(before=desk.now - timedelta(days=rule.days),
                                   retention_class=rule.id, authority="records")
                assert rules.derive(desk.store.load_run(run.run_id)) == "erased"
                desk.store.verify()

    def test_digest(self):
        for kind in STORES:
            with opened(kind) as (desk, _):
                run = desk.run()
                flow(ask).start(run, initial=CASE)
                desk.store.verify()
                with desk.store._transaction() as db:
                    db.execute("UPDATE runs SET saved_at='other' WHERE run_id=?", (run.run_id,))
                with self.assertRaises(EvidenceChainBroken):
                    desk.store.verify()

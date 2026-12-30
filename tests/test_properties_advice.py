"""A requester follows the public words. Each next step advances one case, at most once."""
import random
import unittest
from dataclasses import replace
from datetime import timedelta

from causeway.adapters.tools import _dispatch
from causeway.registry.capability import ArgumentSpec, ArgumentType
from causeway.sdk import Platform
from guard_kit import AUTHORITY, CLERK, LEAD, NOTICE, SECOND_LEAD, fields_only, raising
from test_properties_sequences import STORES, opened


def release(desk):
    app = desk.platform
    cap = app.registry.get("send_notice")
    field = ArgumentSpec("reason", ArgumentType.ENUM, "Why", choices=("due", "late"))
    new = replace(cap, version="2", reconciles_versions=frozenset({"1"}),
                  arguments=(*cap.arguments, field))
    spec = replace(app.spec, version="2.0", capabilities=tuple(
        new if c.id == cap.id else c for c in app.spec.capabilities))
    desk.platform = Platform.build(spec, store=desk.store, signer=app.signer,
                                   clock=app.clock, judge=desk.judge, credentials=desk.broker,
                                   delegation_lifetime=timedelta(hours=8))


class TestAdvice(unittest.TestCase):
    def test_histories(self):
        change = fields_only("send_notice", lambda cap: replace(
            cap, approval=replace(AUTHORITY, quorum=2, window=timedelta(minutes=55))))
        for store in STORES:
            rng = random.Random(105)
            for first in ("expiry", "preview", "switch", "form", "lost", "no", "ordinary",
                          "expired form"):
                with opened(store, change=change) as (desk, _):
                    self.follow(desk, rng, first)

    def follow(self, desk, rng, first):
        # As in MCP with a client-supplied transaction key, across signed runs.
        key, args = "first", dict(NOTICE)
        app = desk.platform
        desk.platform = Platform.build(app.spec, store=desk.store, signer=app.signer,
                                       clock=app.clock, judge=desk.judge, credentials=desk.broker,
                                       delegation_lifetime=timedelta(hours=8))
        run = desk.run()
        events = [first]
        if first not in ("no", "lost"):
            events += rng.choices(("expiry", "preview", "switch"), k=rng.randrange(3))
            events.append("lost" if rng.randrange(2) else "ordinary")
        used = set()
        for _ in range(18):
            result = _dispatch(run, "send_notice", args, key)
            self.assertLessEqual(len(desk.library.landed), 1)
            if result["status"] == "done":
                self.assertEqual(len(desk.library.landed), 1)
                if key == "second":
                    earlier = _dispatch(run, "send_notice", args, "first")
                    self.assertIn("Check the original request", earlier["next"])
                    self.assertEqual(len(desk.library.landed), 1)
                break
            words = result["next"]
            if "waiting for approval" in words:
                item, = desk.queue()
                self.assertNotIn(item.approval_id, used)
                used.add(item.approval_id)
                self.assertEqual(item.action_id, result["action_id"])
                event = events.pop(0)
                people = rng.sample([LEAD, SECOND_LEAD], 2)
                desk.vote(item.approval_id, people[0], signed_in=desk.now)
                desk.wait(minutes=rng.randint(32, 44), seconds=rng.randint(1, 50))
                if event in ("form", "expired form"):
                    release(desk)
                    stale, = desk.queue()
                    self.assertIn("current form", stale.title)
                    self.assertIn("same key", stale.title)
                    if event == "expired form":
                        desk.wait(hours=5)
                        desk.guard.sweep()
                    args["reason"] = rng.choice(("due", "late"))
                    run = desk.run(replace(CLERK, authenticated_at=desk.now))
                    continue
                if event == "no":
                    from causeway.contracts.human import DecisionOutcome
                    desk.vote(item.approval_id, people[1], DecisionOutcome.DENIED,
                              signed_in=desk.now)
                    continue
                desk.vote(item.approval_id, people[1], signed_in=desk.now)
                if event == "expiry":
                    desk.wait(minutes=26)
                    tally = desk.platform.approvals.tally(
                        item.approval_id, reader=LEAD, now=desk.now)
                    self.assertEqual(set(tally.expired_yes), {who.id for who in people})
                elif event == "preview":
                    desk.library.letters["L-1"] += " Please call."
                elif event == "switch":
                    desk.store.set_switch("domain:lending", off=True, by="op", reason="pause")
                elif event == "lost":
                    desk.library.after = raising(TimeoutError())
            elif "new key" in words:
                self.assertFalse(desk.library.landed)
                self.assertFalse(desk.queue())
                self.assertEqual(key, "first")
                key = "second"
            elif "Wait until service resumes" in words:
                desk.store.set_switch("domain:lending", off=False, by="op", reason="ready")
            elif "Repeat the same request with the same key" in words:
                self.assertFalse(desk.queue())
                self.assertFalse(desk.library.landed)
            elif "somebody has to check" in words:
                saved = desk.guard
                # A later form must never give a bypass around this lost reply.
                if "reason" not in args:
                    release(desk)
                    run = desk.run(replace(CLERK, authenticated_at=desk.now))
                    conflict = _dispatch(run, "send_notice", dict(args, reason="due"), key)
                    self.assertIn("Check the original request with a person", conflict["next"])
                desk.wait(seconds=rng.randint(901, 990))
                saved.reconcile(result["action_id"])
                self.assertEqual(len(desk.library.landed), 1)
                break
            elif "A person said no" in words:
                self.assertEqual(first, "no")
                self.assertFalse(desk.library.landed)
                break
            else:
                self.fail((first, result, desk.why(result.get("action_id"))))
        else:
            self.fail((first, "no progress", result))
        desk.store.verify()

    def test_closed_form(self):
        for kind in STORES:
            with opened(kind) as (desk, _):
                old = _dispatch(desk.run(), "send_notice", NOTICE, "letter")
                self.assertEqual(old["status"], "needs_approval")
                release(desk)
                current = dict(NOTICE, reason="late")
                for hours in (0, 5):
                    desk.wait(hours=hours)
                    run = desk.run(replace(CLERK, authenticated_at=desk.now))
                    answer = _dispatch(run, "send_notice", current, "letter")
                    self.assertIn("Submit the current form once with a new key", answer["next"])
                    self.assertFalse(desk.queue())
                waiting = _dispatch(run, "send_notice", current, "new")
                self.assertEqual(waiting["status"], "needs_approval")
                again = _dispatch(run, "send_notice", current, "letter")
                self.assertIn("Check the original request with a person", again["next"])
                self.assertFalse(desk.library.landed)

    def test_late_caller(self):
        for kind in STORES:
            with opened(kind) as (desk, _):
                run = desk.run()
                old = _dispatch(run, "send_notice", NOTICE, "letter")
                self.assertEqual(old["status"], "needs_approval")
                desk.wait(hours=5)
                answer = _dispatch(run, "send_notice", NOTICE, "letter")
                self.assertIn("Sign in again", answer["next"])
                self.assertIn("same key", answer["next"])
                fresh = desk.run(replace(CLERK, authenticated_at=desk.now))
                again = _dispatch(fresh, "send_notice", NOTICE, "letter")
                self.assertEqual(again["status"], "needs_approval")
                self.assertNotEqual(again["action_id"], old["action_id"])
                desk.vote(desk.queue()[0].approval_id, signed_in=desk.now)
                self.assertEqual(_dispatch(fresh, "send_notice", NOTICE, "letter")["status"],
                                 "done")
                self.assertEqual(len(desk.library.landed), 1)

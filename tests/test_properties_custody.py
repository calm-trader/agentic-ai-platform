"""The paper model keeps a set of holds, the promised days and the latest new text."""
import random
import unittest
from dataclasses import replace
from datetime import timedelta
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from causeway.contracts.policy import Obligation
from causeway.errors import ApprovalRequired, OutcomeUnknown
from causeway.evidence import events, history_for, reconstruct
from causeway.human.decisions import reviewed
from causeway.life import action
from causeway.sdk import Platform
from causeway.sdk.speech import Statement
from causeway.stores import MemoryStore, SqliteStore
from guard_kit import (
    AUDITOR,
    AUTHORITY,
    EVERYTHING,
    RULES,
    CapabilityResult,
    Desk,
    Rule,
    RuleEffect,
)
from store_helpers import (
    NOW,
    SIGNER,
    SUBJECT,
    approval_for,
    begin,
    checkpoint,
    draft,
    move,
    proposed,
    record,
    review,
    vote_event,
    vote_on,
)
from test_properties_sequences import STORES

DAY = timedelta(days=1)
READER = replace(AUDITOR, tenant="northwind")


def put(store, days):
    item = record()
    store.use_default_retention("6y", days={"6y": days},
                                reviewed=(item.delegation.body.audience, partial(reviewed, SIGNER)))
    store.create_action(item, proposed(item))
    begin(store, item)
    move(store, item, events.ACTION_SUCCEEDED)
    checkpoint(store, item.intent.run_id, {"data": "private"}, events.RUN_FINISHED)
    return item


def reference(text):
    return events.subject_ref(SIGNER, tenant=READER.tenant, subject=text)


def hold(store, form, active=True):
    return store.set_hold(hold_id="case", subject_ref=reference(form), active=active,
                          authority="records")


def mixed(store, rng):
    """Two different terms start anew when the run closes. The payee is only a party."""
    days = {"short": 2, "long": 10}
    store.use_default_retention("short", days=days, tag=SIGNER.tag)
    labels = list(days)
    rng.shuffle(labels)
    keys = []
    for name, form in zip(labels, ("Payee-007", "payee-7"), strict=True):
        item = record(arguments={"to": form}, party_arguments=frozenset({"to"}))
        store.create_action(item, [replace(proposed(item)[0], retention_class=None)])
        begin(store, item)
        move(store, item, events.ACTION_SUCCEEDED, retention_class=name)
        keys.append(item.intent.action_id)
    return keys


def sweep(store, now, name="short"):
    days = {"short": 2, "long": 10}
    return store.dispose(before=now - DAY * days[name], retention_class=name, authority="records")


def late(store, key):
    return store.append(draft(events.PACKET_OPENED, action_id=key, protected={"reason": "call"}))


def interrupted(store, now, name):
    # Exercise the same committed interval on memory, where no file normally needs cleaning.
    with patch.object(type(store), "durable", True), patch.object(
        store, "_clean", return_value=False, create=True
    ), patch.object(store, "_erase_leftovers"):
        assert sweep(store, now, name)


def history(store, rng):
    now = NOW
    store._clock = lambda: now
    form = rng.choice(["PAYEE-7", "Payee-0007", "payee-07"])
    if rng.randrange(2):
        assert hold(store, form) == 0
    keys = mixed(store, rng)
    assert hold(store, form) == 2
    now += rng.randrange(4, 9) * DAY
    checkpoint(store, "run-1", {"note": "private"}, events.RUN_FINISHED)
    end = now
    now = NOW + 11 * DAY
    labels = ["long", "short"]
    rng.shuffle(labels)
    for name in labels:
        assert sweep(store, now, name) == 0
    hold(store, "Payee-7", False)
    for name in labels:
        assert sweep(store, now, name)
    answers = store.custody(reader=READER, run_id="run-1")
    run = next(a for a in answers if a.kind == "run")
    assert run.until == end + 10 * DAY
    assert "note" in store.load_run("run-1")
    now = end + rng.randrange(11, 18) * DAY
    assert sweep(store, now, rng.choice(labels))
    rng.shuffle(keys)
    refs = [late(store, keys[0]).protected_ref for _ in range(rng.randrange(1, 4))]
    answer, = store.custody(reader=READER, action_id=keys[0])
    assert "working store" in answer.locations and all(ref in answer.words() for ref in refs)
    assert not sweep(store, now)
    now += rng.randrange(3, 8) * DAY
    interrupted(store, now, "short")
    answers = store.custody(reader=READER, run_id="run-1")
    states = {a.reference: a.state for a in answers}
    assert states[keys[1]] == "clean" and states[keys[0]] == "cleaning"
    assert all(states[ref] == "cleaning" for ref in refs)
    store.verify()


class TestHistories(unittest.TestCase):
    def test_pieces(self):
        for kind in STORES:
            for seed in range(6):
                with TemporaryDirectory() as folder, kind(
                    *([Path(folder) / "db"] if kind is SqliteStore else []),
                ) as store:
                    history(store, random.Random(seed))

    def test_custody(self):
        for kind in STORES:
            for seed in range(4):
                rng = random.Random(seed)
                day = 0
                with TemporaryDirectory() as folder, kind(
                    *([Path(folder) / "db"] if kind is SqliteStore else []),
                    clock=lambda: NOW + day * DAY,  # noqa: B023 - live clock
                ) as store:
                    item = put(store, 5)
                    key = item.intent.action_id
                    run = item.intent.run_id
                    scope = [{"run_id": run}, {"subject_ref": SUBJECT}]
                    held, days, erased, pending, vote = set(), 5, False, False, None
                    changes = [*range(6)]
                    rng.shuffle(changes)
                    steps = [*changes, "long", "forward", "back", "short", "open"]
                    steps += rng.choices([*range(6), "dispose", "back", "forward"], k=15)
                    steps += ["release", "dispose", "vote", "dispose", "forward", "dispose",
                              "dispose", "back"]
                    for op in steps:
                        if isinstance(op, int) or op == "release":
                            for n in list(held) if op == "release" else [op]:
                                store.set_hold(hold_id=f"h{n // 2}", active=n not in held,
                                               authority="records", **scope[n % 2])
                                held.symmetric_difference_update({n})
                        elif op in ("short", "long"):
                            days = 1 if op == "short" else 20
                            store.use_default_retention("6y", days={"6y": days})
                        elif op == "forward":
                            day += rng.randrange(7, 13)
                        elif op == "back":
                            day -= rng.randrange(1, 5)
                        elif op == "open":
                            pending = True
                            question = approval_for(item, after_the_fact=True)
                            review(store, question)
                        elif op == "vote":
                            pending, vote = False, day
                            store.add_vote(vote_on(question), vote_event(question))
                        else:
                            due = day > max(5, days, (vote or 0) + days)
                            erased |= due and not pending and not held
                            store.dispose(before=NOW + (day - days) * DAY, retention_class="6y",
                                          authority="records")
                        expected = ("clean" if erased else "held" if held else "kept"
                                    if pending or day <= max(5, days, (vote or 0) + days)
                                    else "due")
                        (answer,) = store.custody(reader=READER, action_id=key)
                        assert answer.state == expected, (seed, op, day, answer, expected)
                        assert store.action(key).redacted == erased
                        assert store.custody(reader=READER, subject_ref=SUBJECT)
                    assert erased

    def test_restore(self):
        with TemporaryDirectory() as folder:
            path, copy = Path(folder) / "ledger", Path(folder) / "old"
            now = NOW
            with SqliteStore(path, clock=lambda: now) as store:
                key = put(store, 1).intent.action_id
                SqliteStore.back_up(path, copy, by="records")
                now += 3 * DAY

                def status(s):
                    return s.custody(reader=READER, action_id=key)[0].state

                # Stop after commit, before the WAL can be folded into the main file.
                with patch.object(store, "_clean", side_effect=SystemExit), self.assertRaises(
                    SystemExit
                ):
                    store.dispose(before=now - DAY, retention_class="6y", authority="records")
                assert status(store) == "cleaning"
            with SqliteStore(path, clock=lambda: now) as cleaned:
                cleaned.set_switch("all", off=True, by="records", reason="drill")
                assert status(cleaned) == "clean"
            with SqliteStore(copy, clock=lambda: now) as restored:
                assert restored.switched_off(["all"])
                assert status(restored) == "due"
                restored.dispose(before=now - DAY, retention_class="6y", authority="records")
                assert status(restored) == "clean"

    def test_statements(self):
        for kind in STORES:
            for seed in range(6):
                with TemporaryDirectory() as folder, kind(
                    *([Path(folder) / "db"] if kind is SqliteStore else []),
                    clock=lambda: NOW,
                ) as store:
                    speech(store, seed)


def speech(store, seed):
    rng = random.Random(seed)
    sent = []

    class Mail:
        def __call__(self, intent, grant, text):
            sent.append(text)
            if (seed % 2 or seed >= 4) and len(sent) == 1:
                raise TimeoutError
            return CapabilityResult(external_ref="sent", disclosed=("text",))

        def reconcile(self, intent, key):
            return CapabilityResult(external_ref="sent", disclosed=("text",))

    desk = Desk(MemoryStore())
    store._clock = lambda: desk.now
    desk.store = store
    spec = desk.platform.spec
    words = Statement("hours", "1", "desk", "Hours", "lending", "Open Monday.",
                      approval=AUTHORITY if seed >= 2 else None, deliver=Mail())
    caps = frozenset({"say.hours", "say.change"})
    rules = (replace(RULES[0], capabilities=EVERYTHING | caps), *RULES[1:],
             Rule("tell", RuleEffect.REQUIRE, capabilities=caps,
                  obligations=frozenset({Obligation.RECORD_DISCLOSURE})))
    pack = replace(spec.domain_packs[0], rules=rules)
    profile = replace(spec.profile, retention=tuple(replace(t, days=30)
                                                   for t in spec.profile.retention))
    desk.platform = Platform.build(
        replace(spec, domain_packs=(pack,), profile=profile,
                statements=(words, replace(words, id="change", text="Open Tuesday."))),
        store=store, clock=lambda: desk.now, signer=desk.platform.signer, judge=desk.judge,
    )
    run = desk.run(capabilities=caps)

    def check():
        report = run.report()
        ledger = reconstruct(store, run.run_id)
        ref = next(e.subject_ref for e in ledger.timeline if e.subject_ref)
        entries = history_for(store, ref)
        for line in report.lines:
            key = line.action_id
            row = store.action(key)
            assert line.outcome == action.outcome(row)
            assert line.status == ledger.actions[key]["status"] == row.status
            actual = [e.kind for e in entries if e.action_id == key and "disclos" in e.kind]
            if row.status == "waiting":
                assert not actual
            elif row.status in {"unknown", "unverified"}:
                assert actual == ["may_have_been_disclosed"]
            else:
                assert actual == ["disclosed"], (row.status, actual)
        store.verify()

    for name in ("hours", "change"):
        while True:
            desk.wait(seconds=rng.randrange(1, 25))
            try:
                answer = run.say(name, key=name)
                assert answer.text == sent[-1]
                assert store.action(answer.action_id).intent.capability == f"say.{name}"
            except ApprovalRequired as pause:
                check()
                desk.vote(pause.approval_id)
                continue
            except OutcomeUnknown as lost:
                check()
                if seed == 4:
                    from guard_kit import LEAD
                    desk.platform.approvals.settle(action_id=lost.action_id, person=LEAD,
                                                   happened=True, reason="I read the mail log",
                                                   now=desk.now)
                else:
                    desk.guard.reconcile(lost.action_id)
            check()
            break
    assert sent == ["Open Monday.", "Open Tuesday."]
    run.end()
    desk.wait(days=35)
    store.dispose(before=desk.now - 30 * DAY, retention_class=profile.default_retention,
                  authority="records")
    assert all(row.redacted for row in store.actions())
    check()

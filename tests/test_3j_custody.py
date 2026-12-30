"""Regression tests for the custody review. Both stores use the same transaction."""
import random
import sys
from dataclasses import replace
from types import SimpleNamespace

import pytest

from causeway.cli import check, main
from causeway.errors import ConfigurationError, ContractViolation, EvidenceChainBroken
from causeway.evidence import events
from causeway.sdk import Platform
from guard_kit import AUDITOR, CLERK, Desk, load_profile
from store_helpers import NOW, checkpoint, draft
from test_properties_custody import (
    DAY,
    READER,
    hold,
    interrupted,
    late,
    mixed,
    reference,
    sweep,
)


def test_reader(desk):
    run = desk.run()
    run.remember("visit", "called")
    answers = desk.platform.custody(reader=AUDITOR, run_id=run.run_id)
    event = desk.store.events()[-1]
    assert event.event_type == events.CUSTODY_READ and event.actor == AUDITOR.id
    assert event.payload["returned"] == len(answers) > 0
    assert event.payload["scope"] == "run" and run.run_id not in str(event.payload)


def test_authority(desk, monkeypatch, capsys):
    p = desk.platform
    for role in ("", "wrong"):
        with pytest.raises(ConfigurationError, match="name a sign-in role"):
            Platform.build(replace(p.spec, roles=frozenset({"clerk"}), custody_role=role),
                           store=desk.store, signer=p.signer)
    run = desk.run()
    for reader in (CLERK, replace(AUDITOR, roles=frozenset())):
        with pytest.raises(ContractViolation, match="ask the named ledger reader"):
            run.report(reader=reader)
        refusal = desk.store.events()[-1]
        assert refusal.actor == reader.id and refusal.event_type == events.CUSTODY_READ
        assert refusal.payload["returned"] == 0
    monkeypatch.setattr(check, "load_app", lambda app: SimpleNamespace(built=p))
    monkeypatch.setattr(type(p), "sign_in", lambda self, token: CLERK)
    monkeypatch.setattr("builtins.input", lambda: "ticket")
    assert main(["evidence", "custody", "--app", "desk:build", "--run", run.run_id]) != 0
    out = capsys.readouterr()
    assert "ask the named ledger reader" in out.err + out.out


def test_forms(store):
    store._clock = lambda: NOW
    store.use_default_retention("short", days={"short": 2})
    forms = ("M-1001", "m-1001", "M-01001", "M\u20131001", "M-1002")
    for index, form in enumerate(forms):
        store.append(draft(events.MODEL_CALLED, str(index), subject_ref=reference(form),
                           protected={"text": form}))
    assert hold(store, "m-0001001") == len(forms) - 1
    store._clock = lambda: NOW + DAY * 5
    assert sweep(store, store._clock()) == 1
    for form in forms:
        answer, = store.custody(reader=READER, subject_ref=reference(form))
        assert answer.state == ("clean" if form == forms[-1] else "held")
    hold(store, forms[0], False)
    assert sweep(store, store._clock()) == len(forms) - 1


def test_party(store):
    store._clock = lambda: NOW
    keys = mixed(store, random.Random(5))
    assert hold(store, "payee-07") == 2
    store._clock = lambda: NOW + DAY * 14
    for name in ("short", "long"):
        assert not sweep(store, store._clock(), name)
    for key in keys:
        assert store.custody(reader=READER, action_id=key)[0].state == "held"


def test_notes(store):
    profile = load_profile("general")
    desk = Desk(store, profile=replace(profile, retention=tuple(
        replace(t, days=2) for t in profile.retention)))
    store._clock = lambda: desk.now
    run = desk.run()
    run.remember("M-1001", "M-1001 called\n会議")
    run.retrieve("M-1001 会議")
    run.end()
    ref = events.subject_ref(desk.platform.signer, tenant=CLERK.tenant, subject="m-01001")
    store.set_hold(hold_id="case", active=True, subject_ref=ref, authority="records")
    desk.wait(days=5)
    options = dict(before=desk.now - DAY * 2, retention_class=profile.default_retention,
                   authority="records")
    store.dispose(**options)
    refs = [e.protected_ref for e in store.events(run_id=run.run_id)
            if e.event_type == events.RETRIEVAL_PERFORMED or e.payload.get("operation") == "write"]
    assert len(refs) == 2
    for key in refs:
        assert "M-1001" in str(store.protected(key, reader=AUDITOR, reason="check"))
    store.set_hold(hold_id="case", active=False, subject_ref=ref, authority="records")
    desk.wait(days=4)
    store.dispose(**{**options, "before": desk.now - DAY * 2})
    for key in refs:
        with pytest.raises(ContractViolation, match="disposed"):
            store.protected(key, reader=AUDITOR, reason="check")
    store.verify()


def test_classes(store):
    now = NOW
    store._clock = lambda: now
    mixed(store, random.Random(3))
    now += DAY * 6
    checkpoint(store, "run-1", {"note": "private"}, events.RUN_FINISHED)
    now += DAY * 6
    sweep(store, now, "long")
    sweep(store, now)
    answers = store.custody(reader=READER, run_id="run-1")
    run = next(a for a in answers if a.kind == "run")
    assert run.until == NOW + DAY * 16 and "note" in store.load_run("run-1")
    now += DAY * 5
    assert sweep(store, now) == 1


def erased(store):
    store._clock = lambda: NOW
    keys = mixed(store, random.Random(4))
    store._clock = lambda: NOW + DAY * 12
    for name in ("long", "short"):
        assert sweep(store, store._clock(), name)
    return keys


def test_late(store):
    key, _ = erased(store)
    ref = late(store, key).protected_ref
    answer, = store.custody(reader=READER, action_id=key)
    assert ref in answer.words() and "working store" in answer.locations
    assert not sweep(store, store._clock())
    store._clock = lambda: NOW + DAY * 16
    assert sweep(store, store._clock()) == 1
    assert store.custody(reader=READER, action_id=key)[0].state == "clean"
    store.verify()


def test_cleaning(store):
    key, other = erased(store)
    late(store, key)
    store._clock = lambda: NOW + DAY * 16
    interrupted(store, store._clock(), "short")
    answers = store.custody(reader=READER, run_id="run-1")
    states = {a.reference: a.state for a in answers}
    assert states[other] == "clean" and states[key] == "cleaning"


@pytest.mark.parametrize("change", ["DELETE FROM holds", "DELETE FROM disposals",
                                    "UPDATE custody_total SET n=n+1", "DELETE FROM people"])
def test_index(store, change):
    erased(store)
    hold(store, "payee-7")
    store.verify()
    with store._transaction() as db:
        assert db.execute(change).rowcount
    with pytest.raises(EvidenceChainBroken):
        sweep(store, store._clock())
    with pytest.raises(EvidenceChainBroken):
        store.custody(reader=READER, run_id="run-1")
    with pytest.raises(EvidenceChainBroken):
        store.verify()


def test_cost(store):
    store._clock = lambda: NOW
    key, _ = mixed(store, random.Random(2))
    costs = []
    for size in (1000, 20000):
        with store._transaction() as db:
            for n in range(store._head(db).sequence, size):
                store._append(db, draft(events.MODEL_CALLED, f"other-{n}"))
        assert store.head().sequence == size
        rows, steps = [], []
        db.row_factory = lambda cursor, row, rows=rows: rows.append(1) or row
        db.set_progress_handler(lambda steps=steps: steps.append(1) or 0, 100)
        try:
            assert store.custody(reader=READER, action_id=key)
            assert not sweep(store, NOW)
            costs.append((len(rows), len(steps)))
        finally:
            db.row_factory = None
            db.set_progress_handler(None, 0)
    assert costs[1][0] <= costs[0][0] + 2 and costs[1][1] <= costs[0][1] + 10, costs


@pytest.mark.parametrize("size", [0, 1000])
def test_commands(desk, size):
    """Count connection calls like cProfile. SQL tracing also counts trigger internals."""
    store = desk.store
    if size:
        with store._transaction() as db:
            for n in range(store._head(db).sequence, size):
                store._append(db, draft(events.MODEL_CALLED, f"other-{n}"))
        assert store.head().sequence == size

    count = 0

    def command(frame, event, call):
        nonlocal count
        if (event == "c_call" and getattr(call, "__self__", None) is store._db
                and call.__name__ in ("execute", "executemany")):
            count += 1

    previous = sys.getprofile()
    try:
        sys.setprofile(command)
        _, ask = desk.waiting()
        proposed = count
        desk.vote(ask.approval_id)
        voted = count
        assert desk.resume(ask).verified
        paid = count
        with pytest.raises(ContractViolation, match="no visible record"):
            store.custody(reader=AUDITOR, action_id="absent")
    finally:
        sys.setprofile(previous)
    costs = (proposed, voted - proposed, paid - voted, count - paid)
    bounds = (401, 64, 243, 15) if store.durable else (389, 62, 218, 14)
    assert all(0 < n <= cap for n, cap in zip(costs, bounds, strict=True)), costs

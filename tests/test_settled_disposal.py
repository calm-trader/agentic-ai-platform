"""V052. A missing verdict outlives the content, without keeping the check open."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Event

import pytest

from causeway.errors import ContractViolation, EvidenceChainBroken, OutcomeUnknown
from causeway.evidence import history_for, reconstruct
from causeway.profiles import load_profile
from causeway.stores import MemoryStore, SqliteStore
from guard_kit import LEND, NOW, Desk, ToolLibrary, fields_only
from test_cli_evidence import command
from test_receipt_progress import settle
from test_skills_checks import incident_script as incident_script
from test_store_disposal import dump

NOTE = "échelle privée"
LIVE = f"{__name__}:live"


@pytest.fixture(params=["memory", "sqlite"])
def store(request, tmp_path):
    with (MemoryStore() if request.param == "memory" else SqliteStore(tmp_path / "loans")) as db:
        yield db


def loan(store, check, *, confirmed=True):
    profile = load_profile("general")
    schedule = replace(profile.retention[0], days=1)
    loans = ToolLibrary()

    def change(cap):
        return replace(cap,
                       verifier=lambda i, r: check())

    desk = Desk(store, loans, change=fields_only("lend_tool", change),
                profile=replace(profile, retention=(schedule,)))
    store._clock = lambda: desk.now
    run = desk.run()
    with pytest.raises(OutcomeUnknown) as lost:
        run.act("lend_tool", LEND, key="loan", note=NOTE)
    action = lost.value.action_id
    if confirmed:
        settle(desk, action)
        run.end()
    assert store.action(action).verification_pending
    assert NOTE in dump(store)
    return desk, run, action


def erase(desk):
    desk.now = NOW + timedelta(days=3)
    return desk.store.dispose(before=desk.now - timedelta(days=1),
                              retention_class=desk.profile.retention[0].id, authority="records")


@pytest.mark.parametrize("error", [RuntimeError, TimeoutError, None])
def test_closed(store, error, monkeypatch, incident_script, capsys):
    checks = []

    def check():
        checks.append(True)
        if error:
            raise error

    desk, run, action = loan(store, check)
    original = store.action(action)
    assert erase(desk) and NOTE not in dump(store)
    assert not erase(desk)
    blank = store.action(action)
    assert blank.redacted and blank.status == original.status
    assert blank.receipt.verified is None
    assert not blank.verification_pending
    assert not store.overview({blank.status})[0].verification_pending
    head = store.head()
    count = "1 delivered"
    words = count + ", verification unanswered"
    replay = reconstruct(store, run.run_id)
    assert replay.actions[action]["status"] == blank.status.value
    assert replay.actions[action].get("delivery") == words and not replay.to_reconcile
    seen = history_for(store, original.subject_tag)
    assert [e.delivery for e in seen if e.kind == "accessed"] == [words]
    assert words in run.report().text()

    monkeypatch.setitem(globals(), "live", desk.platform)
    code, reply = command("reconcile", "--app", LIVE)
    assert code == 0 and reply["actions"] == []
    code, reply = command("reconcile", "--app", LIVE, action)
    assert code == 0 and words in reply["actions"][0]["result"]
    monkeypatch.setattr(incident_script, "load", lambda _: desk.platform)
    args = ["replay", "--platform", "desk", "--action", action, "--reconcile", "--json"]
    monkeypatch.setattr(sys, "argv", args)
    assert incident_script.main() == 0
    doc = json.loads(capsys.readouterr().out)
    assert [f["problem"] for f in doc["findings"]] == [words]
    with pytest.raises(OutcomeUnknown, match="disposed"):
        desk.guard.reconcile(action)
    assert store.head() == head and store.action(action) == blank and checks == [True]


def test_unsettled(store):
    desk, run, action = loan(store, lambda: None, confirmed=False)
    original = store.action(action)
    erase(desk)
    assert store.action(action) == original and NOTE in dump(store)
    assert reconstruct(store, run.run_id).to_reconcile == (action,)


def test_answer_first(store):
    answers = iter([None, True])
    desk, run, action = loan(store, lambda: next(answers))
    assert desk.guard.reconcile(action).verified
    assert erase(desk) and NOTE not in dump(store)
    assert store.action(action).receipt.verified
    story = reconstruct(store, run.run_id)
    assert not story.to_reconcile and story.actions[action]["verified"]
    assert "delivery" not in story.actions[action]


def test_late(store):
    entered, release = Event(), Event()
    answers = iter([None, True])

    def check():
        if next(answers):
            entered.set()
            assert release.wait(10)
            return True

    desk, _, action = loan(store, check)
    with ThreadPoolExecutor(1) as pool:
        late = pool.submit(desk.guard.reconcile, action)
        try:
            assert entered.wait(10)
            erase(desk)
            saved, head = store.action(action), store.head()
            assert saved.redacted
        finally:
            release.set()
        with pytest.raises(ContractViolation):
            late.result()
    assert store.action(action) == saved and store.head().sequence == head.sequence + 1
    late_event = store.events()[-1]
    assert late_event.event_type == "tool.reply_observed" and late_event.action_id == action
    assert not late_event.payload and not late_event.protected_ref and not late_event.action_rows
    store.verify()


def test_reopen(tmp_path):
    path = tmp_path / "loans"
    with SqliteStore(path) as store:
        desk, run, action = loan(store, lambda: None)
        erase(desk)
        # An earlier writer erased the reason but left the summary flag set.
        with store._transaction() as db:
            db.execute("UPDATE actions SET verification_pending = 1 WHERE action_id = ?", (action,))
    with SqliteStore(path) as store:
        assert not store.overview({store.action(action).status})[0].verification_pending
        assert store.action(action).redacted and NOTE not in dump(store)
        assert not reconstruct(store, run.run_id).to_reconcile
        # The public view stays closed. Verification must still detect the changed bit.
        with pytest.raises(EvidenceChainBroken, match="working records"):
            store.verify()


def test_failed_check(store, incident_script, monkeypatch, capsys):
    answers = iter([None, False])
    desk, run, action = loan(store, lambda: next(answers))
    with pytest.raises(OutcomeUnknown, match="landed but unverified"):
        desk.guard.reconcile(action)
    erase(desk)
    story = reconstruct(store, run.run_id)
    assert story.actions[action]["verified"] is False
    assert not story.to_reconcile
    monkeypatch.setattr(incident_script, "load", lambda _: desk.platform)
    args = ["replay", "--platform", "desk", "--action", action, "--reconcile", "--json"]
    monkeypatch.setattr(sys, "argv", args)
    assert incident_script.main() == 1
    doc = json.loads(capsys.readouterr().out)
    assert [f["problem"] for f in doc["findings"]] == ["landed, verification failed"]

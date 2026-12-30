"""Missing choices, callable objects, grounded reviews and durable file names."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from causeway.errors import ConfigurationError, ContractViolation, PolicyDenied
from causeway.evidence import events
from causeway.gateway.credentials import LocalCredentialBroker
from causeway.gateway.facts import FactDirectory
from causeway.registry import CapabilityResult
from causeway.stores import SqliteStore
from causeway.templates.general.app import build
from guard_kit import READ, Desk, fields_only
from store_helpers import (
    EMERGENCY,
    DecisionOutcome,
    approval_for,
    begin,
    draft,
    move,
    proposed,
    receipt_for,
    record,
    review,
    vote_event,
    vote_on,
)
from test_speech import FIXED, office


def test_ordinary(desk):
    assert desk.run().act("read_member", READ).output
    assert LocalCredentialBroker(lifetime=timedelta(minutes=15))


def test_switch(store):
    store.set_switch("all", off=True, by="ops", reason="stop")
    before = store.head()
    with pytest.raises(ConfigurationError, match=r"switch.off"):
        store.set_switch("all", off=None, by="ops", reason="unknown")
    assert store.switched_off(["all"]) == "all" and store.head() == before


def test_hold(store):
    store.append(draft("app.note", protected={"x": "held"}))
    details = dict(run_id="run-1", hold_id="case", authority="ops")
    store.set_hold(active=True, **details)
    before = store.head()
    with pytest.raises(ConfigurationError, match=r"hold.active"):
        store.set_hold(active=None, **details)
    assert store.head() == before
    store.set_hold(active=False, **details)


def test_settlement(store):
    p = record(idempotency_key="one")
    store.create_action(p, proposed(p))
    begin(store, p)
    u = move(store, p, "tool.action_unknown")
    event = draft(events.SETTLEMENT, actor="reviewer", action_id=p.intent.action_id,
                  payload={"happened": None})
    with pytest.raises(ContractViolation, match=r"supply yes or no"):
        store.settle_action(u, event, receipt_for(p), 1)
    assert store.action(p.intent.action_id) == u


@pytest.mark.parametrize("yes", [False, True])
def test_answers(store, yes):
    p = record(break_glass=EMERGENCY)
    store.create_action(p, proposed(p))
    item = approval_for(p, after_the_fact=True)
    review(store, item)
    begin(store, p)
    move(store, p, "tool.action_succeeded")
    assert store.approvals() == (item,)
    outcome = DecisionOutcome.APPROVED if yes else DecisionOutcome.DENIED
    vote = vote_on(item, outcome=outcome)
    store.add_vote(vote, vote_event(item, outcome=outcome))
    other = record()
    store.create_action(other, proposed(other))
    people = store.people_behind(other.intent.action_id, frozenset({"pay"}))
    assert (vote.approver_id in people) is yes
    assert store.approvals() == ()


def test_preview(store):
    shown = {"material": "None"}
    change = fields_only("refund_deposit", lambda cap: replace(cap, preview=lambda _: shown))
    desk = Desk(store, change=change)
    _, pause = desk.approved()
    shown["material"] = None
    with pytest.raises(PolicyDenied, match=r"unavailable") as refused:
        desk.resume(pause)
    assert desk.why(refused.value.action_id) == "fact_unavailable"
    assert not desk.library.landed


def test_provider():
    with pytest.raises(ConfigurationError, match=r"provider.fetch"):
        FactDirectory([SimpleNamespace(names=frozenset({"age"}))])


@pytest.mark.parametrize("minutes", [0, -1, 16])
def test_broker(minutes):
    with pytest.raises(ConfigurationError, match=r"grant.lifetime"):
        LocalCredentialBroker(lifetime=timedelta(minutes=minutes))


@pytest.mark.parametrize("key,value", [("agent_model", ""), ("daily", None)])
def test_settings(key, value):
    with pytest.raises(ConfigurationError, match=key):
        replace(build(), **{key: value})


def test_outbox():
    class Outbox(list):
        def __call__(self, intent, grant, text):
            self.append(text)
            return CapabilityResult(external_ref="sent")

        def reconcile(self, intent, key):
            return bool(self)

    box = Outbox()
    desk = office(replace(FIXED, deliver=box))
    desk.run(capabilities=frozenset({"say.hours"})).say("hours")
    assert box == [FIXED.text]


@pytest.mark.parametrize("part", ["main", "side", "directory"])
def test_alias(tmp_path, part):
    path = tmp_path / "db"
    other = tmp_path / "original"
    if part == "directory":
        other = path
        other.mkdir()
    else:
        with SqliteStore(other):
            pass
        if part == "side":
            with SqliteStore(path):
                pass
            path = tmp_path / "db-journal"
        path.symlink_to(other)
    other.chmod(0o750)
    try:
        with (pytest.raises(ConfigurationError, match="name the original"),
              SqliteStore(tmp_path / "db")):
            pass
        assert other.stat().st_mode & 0o777 == 0o750
    finally:
        other.chmod(0o750)


@pytest.mark.parametrize("alias", [False, True])
def test_idle(tmp_path, alias):
    path, copy = tmp_path / "db", tmp_path / "copy"
    with SqliteStore(path):
        SqliteStore.back_up(path, copy, by="ops")
    parent = tmp_path / "parent"
    parent.mkdir()
    second = parent / ".." / "copy" if alias else copy
    with SqliteStore(copy) as first:
        with SqliteStore(second):
            first.set_switch("all", off=False, by="ops", reason="review over")
            assert not first.alone()
        assert first.alone()

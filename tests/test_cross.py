"""The same request seen by different parts of the platform."""

from argparse import Namespace
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from causeway.authority.signer import HmacSigner
from causeway.cli import act
from causeway.cli.loading import CannotRun, Target
from causeway.contracts.judgment import Noul
from causeway.contracts.risk import RiskTier
from causeway.contracts.store import ActionStatus
from causeway.errors import ConfigurationError, OutcomeUnknown, PolicyDenied
from causeway.evidence import events
from causeway.profiles import load_profile
from causeway.registry.capability import CapabilityResult, OutputSpec
from causeway.registry.models import ModelCatalog, ModelRefused
from causeway.sdk import Platform
from causeway.stores import MemoryStore, SqliteStore
from causeway.verify.falsify import FalsificationSuite, Falsifier
from guard_kit import (
    AUDITOR,
    KEY,
    LEND,
    NOW,
    READ,
    REFUND,
    Desk,
    fields_only,
    raising,
)
from test_guard_round2 import south
from test_guard_stuck import emergency, left_started
from test_limits import returns

NOTE = "Please check delivery status at the café."


def member(nested, replay=False):
    def read(intent, grant):
        data = {"tools_out": NOTE}
        if intent.requested_fields is None:
            if nested:
                data["name"] = {"delivery": "counter", "status": "ready"}
            else:
                data.update(delivery="counter", status="ready")
        return CapabilityResult(data, subject=intent.subject, tenant=intent.tenant)

    def change(cap):
        fields = ("name",) if nested else ("delivery", "status")
        outputs = tuple(OutputSpec(name, "personal") for name in fields)
        return replace(cap, handler=read, outputs=(*outputs, cap.outputs[-1]),
                       arguments=(cap.arguments[0], replace(cap.arguments[1],
                                  choices=(*fields, "tools_out"))))

    desk = Desk(MemoryStore(), change=fields_only("read_member", change))
    run = desk.run()
    hint = run.act("read_member", dict(READ, fields=["tools_out"]))
    assert hint.output["tools_out"] == NOTE
    if replay:
        record = replace(desk.store.action(hint.action_id), clear_labels=None)
        cap = desk.platform.registry.get("read_member")
        return desk, run, desk.guard._masked(
            record, {"name": {"delivery": "counter", "status": "ready"}, "tools_out": NOTE}, cap
        )
    return desk, run, run.act("read_member", READ).output


@pytest.mark.parametrize("source", ["live", "replay"])
def test_nested(source):
    desk, run, record = member(True, replay=source == "replay")
    assert "delivery" not in record["tools_out"]
    with pytest.raises(PolicyDenied, match=r"^not_permitted$"):
        run.act("lend_tool", dict(LEND, remark=NOTE), key="loan")
    event = desk.events(events.POLICY_DENIED)[-1]
    detail = desk.store.protected(event.protected_ref, reader=AUDITOR, reason="check")["detail"]
    assert "output 'name': nested keys are protected" in detail
    assert "declare those values as separate fields" in detail
    assert "delivery" not in detail and not desk.library.landed


def test_fields():
    desk, run, record = member(False)
    assert record["tools_out"] == NOTE
    assert run.act("lend_tool", dict(LEND, remark=NOTE), key="loan").verified
    assert desk.library.landed[0]["arguments"]["remark"] == NOTE


def refunds(store):
    desk = returns(store, "1000", reciprocal=False)
    return desk, [desk.approved(arguments=dict(REFUND, amount="30"), key=k)[1]
                  for k in ("first", "second")]


def test_payments(store):
    desk, payments = refunds(store)
    for payment in payments:
        assert desk.resume(payment).verified
    assert desk.library.did("refund_deposit") == 2


@pytest.mark.parametrize("winner", [0, 1])
def test_conflict(store, winner):
    desk, payments = refunds(store)
    first, second = payments[winner], payments[1 - winner]
    original = store.approval(second.approval_id)
    during = []
    desk.library.before = lambda: during.append(desk.refused(lambda: desk.resume(second)))
    desk.library.after = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown):
        desk.resume(first)
    desk.library.before = lambda: None
    assert during == ["outcome_open"]
    assert store.approval(second.approval_id) == original
    with pytest.raises(PolicyDenied) as refused:
        desk.resume(second)
    assert desk.why(second.action_id) == "outcome_open"
    assert refused.value.retryable and desk.status(second.action_id) is ActionStatus.WAITING
    assert store.approval(second.approval_id) == original
    assert desk.refused(lambda: desk.run().act("refund_deposit", REFUND, key="new")) == (
        "outcome_open"
    )
    desk.library.after = lambda: None
    assert desk.guard.reconcile(first.action_id).verified
    assert desk.resume(second).verified
    assert store.approval(second.approval_id)[2]
    assert desk.library.did("refund_deposit") == 2


def reconcile(platform, *actions, recover=False):
    target = Target(platform.spec, Path.cwd(), platform)
    with patch.object(act, "load_app", return_value=target):
        return act.reconcile(Namespace(app="desk", action=list(actions), recover=recover,
                                       mark_unknown=False, by=None, reason=None,
                                       store=None, key_file=None))


def lost(desk):
    _, pause = desk.approved()
    desk.library.after = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown):
        desk.resume(pause)
    return pause.action_id


def test_own(desk):
    action = lost(desk)
    south(desk)
    answer = reconcile(desk.platform)
    assert answer.data["actions"] == [
        {"action_id": action, "capability": "refund_deposit", "result": "happened"}
    ]
    assert desk.library.did("refund_deposit") == 1


def test_other(desk):
    action = lost(desk)
    other = south(desk)
    answer = reconcile(other, recover=True)
    assert answer.data["actions"] == [] and action not in answer.text
    with pytest.raises(CannotRun, match="not waiting"):
        reconcile(other, action)
    assert desk.status(action) is ActionStatus.UNKNOWN
    assert desk.guard.reconcile(action).verified


def test_running(desk):
    action = left_started(desk)
    answer = reconcile(south(desk), recover=True)
    assert answer.data["stuck"] == answer.data["running"] == []
    assert action not in answer.text and desk.status(action) is ActionStatus.STARTED
    assert reconcile(desk.platform).data["stuck"][0]["action_id"] == action


READ_TIER = RiskTier.R1_INTERNAL_READ
routes = pytest.mark.parametrize("route", ["ask", "judge", "falsify"])


def internal(desk):
    old = desk.platform
    card, = old.catalog.all()
    desk.platform = Platform.build(old.spec, store=desk.store, signer=old.signer, judge=desk.judge,
                                   clock=old.clock, catalog=ModelCatalog([
                                       replace(card, max_risk_tier=READ_TIER)
                                   ]))
    return desk.run()


def consult(run, route, topic="payment", **kw):
    questions = {"current": Noul(f"Is the {topic} current?")}
    if route == "judge":
        return run.judge(**kw).ask(topic, questions)
    if route == "ask":
        return run.ask(topic, questions, **kw)
    claim = Falsifier("current", f"The {topic} is current", "Is it out of date?")
    return run.falsify(FalsificationSuite("review", topic, (claim,)), topic, **kw)


@routes
def test_required(route):
    desk = Desk(MemoryStore())
    run = internal(desk)
    with pytest.raises(TypeError, match="risk_tier"):
        consult(run, route)
    with pytest.raises(ConfigurationError, match="risk_tier: unknown: use a RiskTier"):
        consult(run, route, risk_tier=None)
    assert not desk.judge.calls


@routes
def test_tier(route):
    desk = Desk(MemoryStore())
    with pytest.raises(ModelRefused) as refusal:
        consult(internal(desk), route, risk_tier=RiskTier.R3_CUSTOMER_IMPACT)
    assert refusal.value.reason_code == "model_not_fit_for_tier"
    assert not desk.judge.calls


@routes
def test_read(route):
    desk = Desk(MemoryStore())
    consult(internal(desk), route, "catalogue entry", risk_tier=READ_TIER)
    assert desk.judge.calls == 1


def reviewed_loan(store):
    profile = load_profile("general")
    profile = replace(profile, retention=(replace(profile.retention[0], days=1),))
    signer = HmacSigner({"one": KEY}, "one", tag_key=KEY)
    with patch("guard_kit.HmacSigner", return_value=signer):
        desk = Desk(store, profile=profile)
    run, _ = emergency(desk)
    action = run.act("lend_tool", LEND, key="loan").action_id
    run.end()
    review, = desk.queue()
    return desk, action, review.approval_id


def clean(store, action):
    store.dispose(before=NOW + timedelta(days=5),
                  retention_class=store.action(action).retention_class, authority="records")
    store.verify()
    return store.action(action).redacted


def test_reviewed():
    now = NOW
    with MemoryStore(clock=lambda: now) as store:
        desk, action, review = reviewed_loan(store)
        desk.now = now = NOW + timedelta(days=3)
        desk.vote(review, signed_in=desk.now)
        now += timedelta(days=4)
        assert clean(store, action)


def test_missing_verifier(tmp_path):
    path = tmp_path / "desk"
    with SqliteStore(path, clock=lambda: NOW) as store:
        desk, action, review = reviewed_loan(store)
        desk.vote(review)
        original = store.approval(review)
    with SqliteStore(path, clock=lambda: NOW + timedelta(days=8)) as reopened:
        assert not clean(reopened, action)
        assert reopened.approval(review) == original


def test_late_vote(tmp_path):
    now = NOW
    path = tmp_path / "desk"
    with (
        SqliteStore(path, clock=lambda: now) as first,
        SqliteStore(path, clock=lambda: now) as peer,
    ):
        desk, action, review = reviewed_loan(first)
        signer = HmacSigner({"two": bytes(range(32, 64))}, "two", tag_key=KEY)
        with patch("guard_kit.HmacSigner", return_value=signer):
            Desk(peer, profile=desk.profile)
        desk.now = now = NOW + timedelta(days=3)
        desk.vote(review, signed_in=desk.now)
        original = first.approval(review)
        now += timedelta(days=4)
        assert not clean(peer, action)
        assert peer.approval(review) == original
        assert clean(first, action)


def test_restore(tmp_path):
    live = tmp_path / "live"
    with SqliteStore(live):
        result = act.backup(Namespace(store=live, out=tmp_path / "copy", by="records"))
    advice = "Close all waiting workers before activating the restored copy."
    assert advice in result.text and advice in result.data.values()


@pytest.mark.parametrize("before_vote", [False, True])
def test_two_apps(before_vote):
    now = NOW
    with MemoryStore(clock=lambda: now) as store:
        desk, action, review = reviewed_loan(store)
        old = desk.platform

        def share():
            Platform.build(
                replace(old.spec, name="south"), store=store, clock=old.clock,
                signer=HmacSigner({"two": bytes(range(32, 64))}, "two", tag_key=KEY),
                shares_store_with=frozenset({old.spec.name}),
            )

        if before_vote:
            share()
        desk.now = now = NOW + timedelta(days=3)
        desk.vote(review, signed_in=desk.now)
        if not before_vote:
            share()
        now += timedelta(days=4)
        assert clean(store, action)


@pytest.mark.parametrize("by_id", [False, True])
def test_retry(by_id):
    from causeway.adapters import dispatch, resume

    desk = Desk(MemoryStore())
    _, first = desk.approved()
    run = desk.run()

    def request():
        return dispatch(run, "refund_deposit", REFUND, "other")

    second = request()["action_id"]
    desk.vote(desk.queue()[-1].approval_id)
    desk.library.after = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown):
        desk.resume(first)
    reply = resume(run, second) if by_id else request()
    assert reply["code"] == "not_permitted" and reply["action_id"] == second
    assert "settle the earlier action" in reply["next"]
    assert "payment" not in str(reply)
    desk.library.after = lambda: None
    assert desk.guard.reconcile(first.action_id).verified
    assert request()["status"] == "done"
    assert desk.library.did("refund_deposit") == 2

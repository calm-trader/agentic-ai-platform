"""Delivery, the verdict on the effect and the sender's report are distinct."""

from dataclasses import replace
from datetime import date, timedelta
from enum import StrEnum

import pytest

from causeway.contracts.evidence import EventDomain
from causeway.contracts.store import ActionStatus as S
from causeway.contracts.store import EventDraft
from causeway.errors import ContractViolation, NotExecuted, OutcomeUnknown, StoreUnavailable
from causeway.evidence import events, history_for, reconstruct
from causeway.profiles import load_profile
from causeway.stores import MemoryStore, SqliteStore
from guard_kit import (
    LEAD,
    LEND,
    NOTICE,
    NOW,
    OPEN,
    READ,
    ArgumentSpec,
    ArgumentType,
    CapabilityResult,
    Desk,
    OutputSpec,
    ToolLibrary,
    fields_only,
    raising,
)
from test_core2_history import demand, disclosed
from test_guard_stuck import in_doubt
from test_late_answer import finish, gone, opened, worker
from test_outcome import evidence
from test_receipt_progress import pending, settle


@pytest.mark.parametrize("yes", [True, CapabilityResult(external_ref=42)])
@pytest.mark.parametrize("first", [True, False])
def test_orders(store, yes, first):
    replies = iter([yes, False] if first else [False, yes])
    votes = iter([None, None, True])
    desk, key = pending(store, lambda r: next(votes), lambda i, k: next(replies))
    with pytest.raises(OutcomeUnknown):
        desk.guard.reconcile(key)
    assert store.action(key).delivery is first
    with pytest.raises(OutcomeUnknown, match="conflicting replies"):
        desk.guard.reconcile(key)
    assert next(votes, None) is True
    store.verify()


def test_silence(store):
    replies = iter([None, True])
    votes = iter([None, None, True])
    desk, key = pending(store, lambda r: next(votes), lambda i, k: next(replies))
    with pytest.raises(OutcomeUnknown, match="not checked"):
        desk.guard.reconcile(key)
    assert store.action(key).delivery is None
    assert desk.guard.reconcile(key).verified


@pytest.mark.parametrize("answer", [False, True, CapabilityResult(external_ref=42)])
def test_reopen(tmp_path, answer):
    path = tmp_path / "loans"

    def check(result):
        if store.action(key).delivery is not None:
            raise SystemExit

    votes = iter([lambda r: None, check])
    replies = iter([answer, answer is False])
    with SqliteStore(path) as store:
        desk, key = pending(store, lambda r: next(votes)(r), lambda i, k: next(replies))
        with pytest.raises(SystemExit):
            desk.guard.reconcile(key)
    with SqliteStore(path) as reopened:
        again = Desk(reopened, desk.library, change=desk.change)
        with pytest.raises(OutcomeUnknown, match="conflicting replies"):
            again.guard.reconcile(key)
        reopened.verify()


@pytest.mark.parametrize("job", ["no", "yes", "detail"])
def test_abandoned_first(tmp_path, job):
    path = tmp_path / "loans"
    with opened(path) as (store, desk):
        key = in_doubt(desk)
        with worker(path, job, key) as child:
            desk.wait(minutes=16)
            gone(desk, key)
            assert "check changed" in finish(child)
        desk.library.remembers = lambda present: job == "no"
        with pytest.raises(OutcomeUnknown, match="conflicting replies"):
            desk.guard.reconcile(key)
        store.verify()


@pytest.mark.parametrize("yes", [True, False])
def test_verdict(store, yes):
    votes = []
    loans = ToolLibrary()

    def change(cap):
        return replace(cap,
                       verifier=lambda i, r: votes.append(i.resource) or yes)

    desk = Desk(store, loans, change=fields_only("lend_tool", change))
    save = store.move_action
    losses = []

    def write(item, **kwargs):
        if len(losses) < 2 and kwargs.get("receipt"):
            losses.append(item)
            raise StoreUnavailable("close failed")
        return save(item, **kwargs)

    store.move_action = write
    with pytest.raises(OutcomeUnknown) as exc:
        desk.run().act("lend_tool", LEND, key="one")
    key = exc.value.action_id
    assert len(losses) == 2 and desk.status(key) is S.UNKNOWN
    if yes:
        assert desk.guard.reconcile(key).verified
    else:
        with pytest.raises(OutcomeUnknown, match="landed"):
            desk.guard.reconcile(key)
    assert store.action(key).receipt.verified is yes
    assert votes == [LEND["tool_id"]]
    store.verify()


def test_history(store):
    loans = ToolLibrary()
    desk = Desk(store, loans, rules=(demand("lend_tool"),))

    def stop():
        if len(loans.landed) == 1:
            raise TimeoutError

    loans.after = stop
    with pytest.raises(OutcomeUnknown) as exc:
        desk.run().act("lend_tool", LEND, key="one")
    key = exc.value.action_id
    old = store.action(key)
    intent = old.intent
    loans.remembers = lambda present: False
    with pytest.raises(NotExecuted):
        desk.guard.reconcile(key)

    def entries():
        return [e.kind for e in history_for(store, old.subject_tag) if e.action_id == key]

    assert entries().count("may_have_been_disclosed") == 0
    late = EventDraft(EventDomain.TOOL, events.REPLY_OBSERVED, intent.run_id, intent.tenant,
                      intent.principal_id, action_id=key, subject_ref=old.subject_tag,
                      protected={"landed": True})
    with pytest.raises(ContractViolation, match="check changed"):
        store.observe(old, checking=None, event=late, landed=True)
    story = reconstruct(store, intent.run_id).actions[key]
    assert story["status"] == "unverified" and story["verified"] is None
    assert "accessed" not in entries()
    assert entries().count("may_have_been_disclosed") == 1
    store.verify()
    settle(desk, key)
    assert desk.guard.reconcile(key).verified
    assert "accessed" in entries()
    assert entries().count("may_have_been_disclosed") == 1
    store.verify()


def test_read_disposal():
    clock = [NOW]
    profile = load_profile("general")

    def change(cap):
        return replace(cap, handler=lambda i, g: raising(TimeoutError())(),
                       reconciler=lambda i, k: CapabilityResult(
                           {"tools_out": 2}, tenant=i.tenant, subject=i.subject))

    with MemoryStore(clock=lambda: clock[0]) as store:
        desk = Desk(store, change=fields_only("read_member", change),
                    profile=replace(profile, retention=(replace(profile.retention[0], days=1),)))
        run = desk.run()
        with pytest.raises(OutcomeUnknown) as exc:
            run.act("read_member", READ)
        key = exc.value.action_id
        assert desk.guard.reconcile(key).output == {"tools_out": 2}
        run.end()
        clock[0] += timedelta(days=3)
        store.dispose(before=clock[0] - timedelta(days=1),
                      retention_class=profile.retention[0].id, authority="records")
        assert store.action(key).redacted
        assert "delivery" not in reconstruct(store, run.run_id).actions[key]
        assert not any(e.delivery for e in history_for(store, store.action(key).subject_tag))


@pytest.mark.parametrize("include", [True, False])
@pytest.mark.parametrize("report", [None, ()])
def test_outbound(store, include, report):
    text = {"name": "Example", "email": "test@example.invalid"}

    def change(cap):
        extra = tuple(OutputSpec(k, OPEN) for k in text) if include else ()
        fields = ArgumentSpec("fields", ArgumentType.STRING_LIST, "Columns", choices=tuple(text))
        return replace(cap, arguments=(*cap.arguments, fields), outputs=(*cap.outputs, *extra),
                       bindings=replace(cap.bindings, fields="fields"), preview=lambda i: text,
                       handler=lambda i, g: replace(cap.handler(i, g), disclosed=report))

    desk = Desk(store, rules=(demand("send_notice"),), change=fields_only("send_notice", change))
    mint = desk.broker.mint
    desk.broker.mint = lambda **kw: replace(mint(**kw), fields=frozenset())
    args = {**NOTICE, "fields": list(text)}
    run, pause = desk.approved("send_notice", args)
    run.act("send_notice", args, key="k-1")
    assert store.action(pause.action_id).permitted == frozenset()
    assert disclosed(desk) == [(report is not None, [] if report is not None else sorted(text))]


def test_abandoned(store):
    desk = Desk(store)
    key = in_doubt(desk)
    store.observe(store.action(key), checking=desk.now)
    gone(desk, key)
    with pytest.warns(UserWarning, match="lookup never answered.*source system now.*allows"):
        desk.platform.approvals.settle(action_id=key, person=LEAD, happened=False, now=desk.now,
                                       reason="The register shows no loan")
    assert desk.status(key) is S.NOT_EXECUTED


def test_changed_output(store):
    def change(cap):
        return replace(cap, verifier=lambda i, r: False, reconciler=lambda i, k:
                       CapabilityResult({"reference": "other"}, "REF-1"))

    desk = Desk(store, change=fields_only("lend_tool", change))
    with pytest.raises(OutcomeUnknown) as exc:
        desk.run().act("lend_tool", LEND, key="one")
    with pytest.raises(OutcomeUnknown, match="conflicting replies"):
        desk.guard.reconcile(exc.value.action_id)
    assert store.action(exc.value.action_id).receipt.verified is False


def test_alert(store, caplog):
    desk = Desk(store)
    key = in_doubt(desk)
    store.observe = lambda *a, **kw: raising(StoreUnavailable("do not log this"))()
    with pytest.raises(StoreUnavailable):
        desk.guard.reconcile(key)
    assert f"action={key} event=-" in caplog.text and "do not log this" not in caplog.text


class Text(str):
    pass


class State(StrEnum):
    OPEN = "ouvert"


def test_text(store):
    def change(cap):
        def send(intent, grant):
            result = cap.handler(intent, grant)
            return replace(result, output={Text("reference"): [State.OPEN] * 10_000},
                           disclosed=(Text("étage"),), subject=Text(intent.subject),
                           tenant=Text(intent.tenant))

        return replace(cap, handler=send)

    desk = Desk(store, rules=(demand("lend_tool"),), change=fields_only("lend_tool", change))
    receipt = desk.run().act("lend_tool", LEND, key="text")
    assert receipt.output.get("reference") == ["ouvert"] * 10_000
    assert type(receipt.output["reference"][0]) is str
    assert disclosed(desk) == [(True, ["étage"])]
    store.verify()


def test_omissions(store):
    def change(cap):
        return replace(cap, outputs=(*cap.outputs, OutputSpec("when", OPEN)),
                       handler=lambda i, g: replace(cap.handler(i, g), output={
                           "reference": "ok", "when": date(2027, 1, 1), "undeclared": b"bad",
                       }))

    desk = Desk(store, change=fields_only("refund_deposit", change))
    _, pause = desk.approved()
    receipt = desk.resume(pause)
    assert receipt.verified and receipt.output == {"reference": "ok"}
    detail, = evidence(desk)
    assert detail.get("omitted") == ["when"] and "plain text" in detail["advice"]
    assert "undeclared" not in str(detail) and "2027" not in str(detail)

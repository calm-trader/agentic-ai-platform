"""A list is approved together, then sent and settled one item at a time."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from causeway.contracts.action import ActionIntent, CredentialGrant, ResultClass
from causeway.contracts.facts import Fact, FactRequest
from causeway.contracts.policy import Obligation
from causeway.contracts.store import ActionStatus, EventDraft
from causeway.errors import (
    ContractViolation,
    NotExecuted,
    OutcomeUnknown,
    PolicyDenied,
    StoreUnavailable,
)
from causeway.evidence import events, reconstruct
from causeway.policy.pack import Rule, RuleEffect
from causeway.registry.capability import (
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
)
from guard_kit import AUDITOR, LEND, MEMBER, READ, Desk, ToolLibrary, fields_only, raising

IDS = ("T-003", "T-001", "T-002")
ASK = {**READ, "tools": IDS}
S = ActionStatus


class Loans(ToolLibrary):
    def __init__(self) -> None:
        super().__init__()
        self.facts["tool.available"] = True
        self.calls: list[ActionIntent] = []
        self.checked: list[ActionIntent] = []
        self.asked: list[tuple[ActionIntent, str | None]] = []

    def fetch(self, request: FactRequest) -> Fact | None:
        if request.name == "tool.available" and (
            request.subject != "M-1001" or request.resource not in IDS
        ):
            return None
        return super().fetch(request)

    def lend(self, intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        self.calls.append(intent)
        self.write(intent, grant)
        return CapabilityResult()

    def verify(self, intent: ActionIntent, result: CapabilityResult) -> bool:
        self.checked.append(intent)
        return self.confirms

    def reconcile(self, intent: ActionIntent, key: str | None) -> bool | None:
        self.asked.append((intent, key))
        return self.remembers(any(row["key"] == key for row in self.landed))

    def unchecked(self, cap: Capability) -> Capability:
        batch = self.batch(cap)
        return replace(batch, arguments=(MEMBER, replace(batch.arguments[1], resolves=None)))

    def batch(self, cap: Capability) -> Capability:
        tools = ArgumentSpec("tools", ArgumentType.STRING_LIST, "Tools", pattern=r"T-[0-9]{3}",
                             resolves="tool.available", names_party=False)
        return replace(
            cap,
            arguments=(MEMBER, tools),
            bindings=ArgumentBindings(subject="member_id", items="tools"),
            max_items=3,
            outputs=(),
            handler=self.lend,
            verifier=self.verify,
            reconciler=self.reconcile,
        )


@pytest.fixture
def loans() -> Loans:
    return Loans()


@pytest.fixture
def batch(store: Any, loans: Loans) -> Desk:
    return Desk(store, loans, change=fields_only("lend_tool", loans.batch))


def test_the_handler_never_holds_the_list(batch: Desk, loans: Loans) -> None:
    loans.after = lambda: batch.wait(minutes=3)
    run = batch.run()
    done = run.act("lend_tool", ASK, key="loans")
    assert "3 of 3 landed" in run.report().text()
    assert done.verified and (done.items_done, done.items) == (3, 3)
    assert batch.broker.minted == 3 and loans.calls == loans.checked
    assert len(batch.events(events.ACTION_STARTED)) == 1
    assert len(batch.events(events.ITEM_DONE)) == 3
    for index, item in enumerate(IDS):
        intent, grant = loans.calls[index], loans.grants[index]
        assert intent.action_id == done.action_id
        assert intent.item == item and intent.item_index == index
        assert intent.arguments == {**READ, "tools": (item,)}
        assert intent.digest != done.action_digest
        assert grant.idempotency_key == intent.idempotency_key == f"{done.idempotency_key}:{index}"
        event = batch.events(events.ITEM_DONE)[index]
        assert event.payload == {
            "index": index, "outcome": "done", "duration_ms": event.payload["duration_ms"]
        }
        assert event.payload["duration_ms"] > 0 and item not in str(event.payload)
        detail = batch.store.protected(event.protected_ref, reader=AUDITOR, reason="test")
        assert detail["item"] == item
    batch.store.verify()


def test_approval_and_key_hold_the_order(store: Any, loans: Loans) -> None:
    ask = Rule(
        "review", RuleEffect.REQUIRE, capabilities=frozenset({"lend_tool"}),
        obligations=frozenset({Obligation.REQUIRE_HUMAN_APPROVAL}),
    )
    desk = Desk(store, loans, change=fields_only("lend_tool", loans.batch), rules=(ask,))
    run, pause = desk.approved("lend_tool", ASK)
    item, _, _ = store.approval(pause.approval_id)
    assert tuple(item.packet.arguments["tools"]) == IDS
    assert "0 of 3 landed" in run.report().text()
    other = {**ASK, "tools": IDS[::-1]}
    # Another handle has no local pending action. It must check the order at the guard.
    again = desk.run(run_id=run.run_id)
    assert desk.refused(lambda: again.act("lend_tool", other, key="k-1")) == (
        "idempotency_key_conflict"
    )
    assert desk.resume(pause).action_digest == item.action_digest
    assert [grant.approvers for grant in loans.grants] == [("lead-petra",)] * 3


@pytest.mark.parametrize(("ids", "reason"), [
    ((*IDS, "T-004"), "too_many_items"),
    (("T-001", " T-001"), "validation_failed"),
    (("T-001", "T-001"), "duplicate_item"),
    ((), "validation_failed"),
])
def test_invalid_lists_do_not_start(batch: Desk, ids: tuple[str, ...], reason: str) -> None:
    with pytest.raises(PolicyDenied, match="invalid_request") as refused:
        batch.run().act("lend_tool", {**READ, "tools": ids}, key="loans")
    assert batch.why(refused.value.action_id) == reason
    (event,) = batch.events(events.POLICY_DENIED)
    detail = batch.store.protected(event.protected_ref, reader=AUDITOR, reason="test")
    remedy = {
        "too_many_items": "give at most 3",
        "duplicate_item": "give each id once",
        "validation_failed": "supply at least one nonempty id",
    }
    hint = "remove all spaces" if ids and reason == "validation_failed" else remedy[reason]
    assert hint in detail["detail"]
    assert not batch.events(events.ACTION_STARTED)


def test_a_switch_between_items_ends_part_done(batch: Desk, loans: Loans) -> None:
    loans.after = lambda: batch.store.set_switch("all", off=True, by="ops", reason="test")
    run = batch.run()
    receipt = run.act("lend_tool", ASK, key="loan")
    assert "1 of 3 landed" in run.report().text()
    assert receipt.result_class is ResultClass.PART_DONE
    assert receipt.items_done == 1 and receipt.items == 3
    assert batch.status(receipt.action_id) is S.PART_DONE
    assert batch.why(receipt.action_id) == "stopped_part_way"
    (event,) = batch.events(events.ACTION_PART_DONE)
    assert event.payload["items_done"] == receipt.items_done
    assert event.payload["items"] == receipt.items
    assert len(loans.calls) == len(loans.checked) == 1
    batch.store.verify()


@pytest.mark.parametrize("stop", ["end", "broker", "refusal", "switch while minting"])
def test_a_repeat_runs_nothing(batch: Desk, loans: Loans, stop: str) -> None:
    run = batch.run()

    def after() -> None:
        if stop == "end":
            run.end()
        elif stop == "broker":
            batch.broker.down = True
        elif stop == "refusal":
            loans.before = raising(NotExecuted())
        else:
            batch.broker.when_asked = lambda: batch.store.set_switch(
                "all", off=True, by="ops", reason="test"
            )

    loans.after = after
    done = run.act("lend_tool", ASK, key="loan")
    assert done.result_class is ResultClass.PART_DONE and done.items_done == 1
    if stop == "switch while minting":
        batch.store.set_switch("all", off=False, by="ops", reason="test")
    again = batch.run().act("lend_tool", ASK, key="loan")
    assert again == done and len(loans.landed) == 1
    if stop == "refusal":
        assert batch.events(events.ITEM_DONE)[1].payload["outcome"] == "not_done"


def test_nothing_landed_and_the_key_is_free(batch: Desk, loans: Loans) -> None:
    loans.before = raising(NotExecuted())
    run = batch.run()
    with pytest.raises(NotExecuted):
        run.act("lend_tool", ASK, key="loan")
    assert batch.store.actions()[0].status is S.NOT_EXECUTED
    assert "0 of 3 landed" in run.report().text()
    loans.before = lambda: None
    assert run.act("lend_tool", ASK, key="loan").items_done == 3


def test_a_crash_leaves_unknown_and_events_name_the_done(batch: Desk, loans: Loans) -> None:
    def after() -> None:
        if len(loans.landed) == 2:
            raise TimeoutError()

    loans.after = after
    run = batch.run()
    with pytest.raises(OutcomeUnknown) as caught:
        run.act("lend_tool", ASK, key="loan")
    assert batch.status(caught.value.action_id) is S.UNKNOWN
    assert "1 of 3 confirmed" in run.report().text()
    with pytest.raises(OutcomeUnknown):
        run.act("lend_tool", ASK, key="loan")
    assert len(loans.calls) == 2
    (event,) = batch.events(events.ITEM_DONE)
    assert event.payload["index"] == 0 and event.payload["outcome"] == "done"


@pytest.mark.parametrize("landed", [True, False])
@pytest.mark.parametrize("unverified", [True, False])
def test_reconcile_asks_about_one_item_and_runs_none(
    batch: Desk, loans: Loans, landed: bool, unverified: bool
) -> None:
    def after() -> None:
        if len(loans.landed) == 2:
            if unverified:
                loans.confirms = False
            else:
                raise TimeoutError()

    loans.after = after
    run = batch.run()
    with pytest.raises(OutcomeUnknown) as caught:
        run.act("lend_tool", ASK, key="loan")
    action_id = caught.value.action_id
    assert batch.status(action_id) is (S.UNVERIFIED if unverified else S.UNKNOWN)
    if unverified:
        assert batch.events(events.ITEM_DONE)[1].payload["outcome"] == "unverified"
    loans.remembers = lambda there: landed
    if unverified:
        with pytest.raises(OutcomeUnknown, match="landed" if landed else "found nothing"):
            batch.guard.reconcile(action_id)
        assert batch.status(action_id) is S.UNVERIFIED
        assert batch.store.action(action_id).receipt.items_done == 1
        assert len(loans.calls) == 2
        assert loans.asked == [(loans.calls[1], loans.grants[1].idempotency_key)]
        assert batch.events(events.ACTION_RECONCILED)[0].payload == {
            "landed": True if landed else None, "verified": False, "items": 3, "items_done": 1,
        }
        replay = reconstruct(batch.store, run.run_id).actions[action_id]
        assert replay["status"] == S.UNVERIFIED
        assert "1 of 3 confirmed" in run.report().text()
        batch.store.verify()
        return
    receipt = batch.guard.reconcile(action_id)
    assert receipt.result_class is ResultClass.PART_DONE
    assert receipt.items_done == (2 if landed else 1)
    assert f"{receipt.items_done} of 3 landed" in run.report().text()
    replay = reconstruct(batch.store, run.run_id).actions[action_id]
    assert (replay["items_done"], replay["items"]) == (receipt.items_done, 3)
    assert len(loans.calls) == 2
    assert loans.asked == [(loans.calls[1], loans.grants[1].idempotency_key)]
    assert batch.events(events.ACTION_RECONCILED)[0].payload["landed"] == "part_done"
    batch.store.verify()


@pytest.mark.parametrize("committed", [False, True])
def test_an_item_event_must_land_before_the_next(
    batch: Desk, loans: Loans, committed: bool
) -> None:
    append = batch.store.append

    def fail(event: EventDraft, **how: Any) -> Any:
        if event.event_type == events.ITEM_DONE:
            if committed:
                append(event, **how)
            raise StoreUnavailable("lost connection")
        return append(event, **how)

    batch.store.append = fail
    with pytest.raises(OutcomeUnknown) as caught:
        batch.run().act("lend_tool", ASK, key="loan")
    assert batch.status(caught.value.action_id) is S.UNKNOWN
    assert len(loans.calls) == 1
    receipt = batch.guard.reconcile(caught.value.action_id)
    assert receipt.items_done == 1
    assert loans.asked[0][0].item_index == int(committed)


def test_a_recent_item_keeps_a_long_list_out_of_stuck(batch: Desk, loans: Loans) -> None:
    class Crash(BaseException):
        pass

    def before() -> None:
        if len(loans.calls) == 2:
            raise Crash()
        batch.wait(minutes=20)

    batch.store._clock = lambda: batch.now
    loans.before = before
    original = batch.store.move_action

    def crash(*args: Any, **kwargs: Any) -> Any:
        if kwargs["to"] is S.UNKNOWN:
            raise StoreUnavailable("stopped")
        return original(*args, **kwargs)

    batch.store.move_action = crash
    batch.store.alone = lambda: False
    with pytest.raises(Crash):
        batch.run().act("lend_tool", ASK, key="loan")
    # A second worker can have a different declaration under the same version.
    other = Desk(batch.store, loans, now=batch.now)
    assert not other.guard.stuck()
    with pytest.raises(ContractViolation, match="may still be running"):
        other.guard.mark_unknown(loans.calls[0].action_id, by="ops", reason="slow")
    assert not batch.guard.stuck()
    with pytest.raises(ContractViolation, match="may still be running"):
        batch.guard.mark_unknown(loans.calls[0].action_id, by="ops", reason="slow")
    batch.wait(minutes=16)
    (stuck,) = batch.guard.stuck()
    assert stuck.since == batch.events(events.ITEM_DONE)[0].recorded_at


def test_even_a_single_item_has_its_own_digest(batch: Desk, loans: Loans) -> None:
    receipt = batch.run().act("lend_tool", {**READ, "tools": IDS[:1]}, key="only")
    assert receipt.action_digest != loans.calls[0].digest
    assert receipt.result_class is ResultClass.SUCCESS


def test_a_later_grant_is_checked_too(batch: Desk, loans: Loans) -> None:
    mint = batch.broker.mint

    def wrong(**asked: Any) -> CredentialGrant:
        grant = mint(**asked)
        if asked["intent"].item_index == 1:
            return replace(grant, idempotency_key=loans.grants[0].idempotency_key)
        return grant

    batch.broker.mint = wrong  # type: ignore[method-assign]
    receipt = batch.run().act("lend_tool", ASK, key="loans")
    assert receipt.result_class is ResultClass.PART_DONE and receipt.items_done == 1
    assert len(loans.calls) == 1


def test_the_last_item_landed_before_the_crash(batch: Desk, loans: Loans) -> None:
    move = batch.store.move_action

    def fail(*args: Any, **how: Any) -> Any:
        if how["to"] is S.SUCCEEDED:
            raise StoreUnavailable("no space")
        return move(*args, **how)

    batch.store.move_action = fail
    with pytest.raises(OutcomeUnknown) as lost:
        batch.run().act("lend_tool", ASK, key="loans")
    batch.store.move_action = move
    receipt = batch.guard.reconcile(lost.value.action_id)
    assert receipt.items_done == receipt.items == len(IDS)
    assert receipt.verified and not loans.asked
    assert len(loans.calls) == len(IDS)


def test_a_stop_just_after_start_releases_the_key(batch: Desk, loans: Loans) -> None:
    begin = batch.store.begin_action

    def stop(*args: Any, **how: Any) -> Any:
        started = begin(*args, **how)
        batch.store.set_switch("all", off=True, by="ops", reason="test")
        return started

    batch.store.begin_action = stop
    with pytest.raises(NotExecuted):
        batch.run().act("lend_tool", ASK, key="k")
    assert batch.store.actions()[0].status is S.NOT_EXECUTED
    assert not loans.calls
    batch.store.begin_action = begin
    batch.store.set_switch("all", off=False, by="ops", reason="test")
    assert batch.run().act("lend_tool", ASK, key="k").items_done == len(IDS)


def test_an_undo_is_a_new_list_of_only_the_done_items(store: Any, loans: Loans) -> None:
    def change(cap: Capability) -> Capability:
        return loans.batch(cap) if cap.id in {"lend_tool", "take_back"} else cap

    desk = Desk(store, loans, change=change)
    loans.after = lambda: desk.store.set_switch(
        "capability:lend_tool", off=True, by="ops", reason="test"
    )
    run = desk.run()
    done = run.act("lend_tool", ASK, key="lend")
    assert done.compensation_capability == "take_back" and done.items_done == 1
    loans.after = lambda: None
    undo = {**ASK, "tools": IDS[:done.items_done]}
    back = run.act(done.compensation_capability, undo, key="undo")
    assert back.action_id != done.action_id and back.items_done == 1
    assert [(i.capability, i.item) for i in loans.calls] == [
        ("lend_tool", IDS[0]), ("take_back", IDS[0])
    ]


@pytest.mark.parametrize("renamed", [True, False])
def test_reconcile_uses_the_original_list(batch: Desk, loans: Loans, renamed: bool) -> None:
    def after() -> None:
        if len(loans.calls) == 2:
            raise TimeoutError()

    loans.after = after
    with pytest.raises(OutcomeUnknown) as lost:
        batch.run().act("lend_tool", ASK, key="loan")

    def upgrade(cap: Capability) -> Capability:
        if renamed:
            cap = loans.batch(cap)
            cap = replace(
                cap, arguments=(MEMBER, replace(cap.arguments[1], name="ids")),
                bindings=replace(cap.bindings, items="ids"),
            )
        return replace(
            cap, version="2", reconciles_versions=frozenset({"1"}), reconciler=loans.reconcile
        )

    newer = Desk(batch.store, loans, change=fields_only("lend_tool", upgrade))
    receipt = newer.guard.reconcile(lost.value.action_id)
    assert loans.asked == [(loans.calls[1], loans.grants[1].idempotency_key)]
    assert (receipt.items_done, receipt.items) == (2, 3)
    assert receipt.result_class is ResultClass.PART_DONE and len(loans.calls) == 2


def test_reconcile_keeps_a_single_action_single(store: Any, loans: Loans) -> None:
    first = Desk(store, loans)
    loans.after = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown) as lost:
        first.run().act("lend_tool", LEND, key="loan")
    intent = store.action(lost.value.action_id).intent

    def upgrade(cap: Capability) -> Capability:
        return replace(loans.batch(cap), version="2", reconciles_versions=frozenset({"1"}))

    newer = Desk(store, loans, change=fields_only("lend_tool", upgrade))
    receipt = newer.guard.reconcile(intent.action_id)
    assert loans.asked == [(intent, intent.idempotency_key)]
    assert receipt.verified and receipt.items is receipt.items_done is None


@pytest.mark.parametrize("fault", ["items_argument", "tools", "invalid"])
def test_reconcile_needs_the_stored_binding(batch: Desk, loans: Loans, fault: str) -> None:
    import json

    loans.after = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown) as lost:
        batch.run().act("lend_tool", ASK, key="loan")
    action_id = lost.value.action_id
    with batch.store._transaction() as db:
        (text,) = db.execute(
            "SELECT body FROM actions WHERE action_id = ?", (action_id,)
        ).fetchone()
        body = json.loads(text)
        fields = body["fields"]["intent"]["fields"]
        if fault == "tools":
            del fields["arguments"]["tools"]
        elif fault == "invalid":
            fields["items_argument"] = ["tools"]
        else:
            del fields["items_argument"]
        db.execute("UPDATE actions SET body = ? WHERE action_id = ?", (json.dumps(body), action_id))
    with pytest.raises(OutcomeUnknown, match="restore the original intent") as refused:
        batch.guard.reconcile(action_id)
    assert refused.value.action_id == action_id and batch.status(action_id) is S.UNKNOWN
    with pytest.raises(OutcomeUnknown) as repeat:
        batch.run().act("lend_tool", ASK, key="loan")
    assert repeat.value.action_id == action_id and len(loans.calls) == 1 and not loans.asked


def test_reconcile_confirms_the_last_item(batch: Desk, loans: Loans) -> None:
    def after() -> None:
        if len(loans.calls) == 3:
            raise TimeoutError()

    loans.after = after
    with pytest.raises(OutcomeUnknown) as lost:
        batch.run().act("lend_tool", ASK, key="loan")
    receipt = batch.guard.reconcile(lost.value.action_id)
    assert loans.asked == [(loans.calls[2], loans.grants[2].idempotency_key)]
    assert receipt.verified and receipt.result_class is ResultClass.SUCCESS
    assert receipt.items_done == receipt.items == 3
    assert batch.store.action(receipt.action_id).receipt == receipt
    assert len(loans.calls) == 3


@pytest.mark.parametrize("stop", [False, True])
def test_a_repeat_keeps_the_counts(batch: Desk, loans: Loans, stop: bool) -> None:
    if stop:
        loans.after = lambda: batch.store.set_switch("all", off=True, by="ops", reason="test")
    receipt = batch.run().act("lend_tool", ASK, key="loan")
    stored = batch.store.action(receipt.action_id).receipt
    assert receipt == stored and receipt.items == 3
    assert receipt.items_done == (1 if stop else 3)
    if stop:
        assert batch.refused(lambda: batch.run().act("lend_tool", ASK, key="loan")) == "kill_switch"
        batch.store.set_switch("all", off=False, by="ops", reason="test")
    again = batch.run().act("lend_tool", ASK, key="loan")
    outcome = ResultClass.PART_DONE if stop else ResultClass.DUPLICATE
    assert again == replace(stored, result_class=outcome)
    assert len(loans.calls) == receipt.items_done and not loans.asked
    assert len(batch.events(events.ACTION_STARTED)) == 1


def test_a_waiting_list_cannot_become_one_call(store: Any, loans: Loans) -> None:
    ask = Rule(
        "review", RuleEffect.REQUIRE, capabilities=frozenset({"lend_tool"}),
        obligations=frozenset({Obligation.REQUIRE_HUMAN_APPROVAL}),
    )
    desk = Desk(store, loans, change=fields_only("lend_tool", loans.batch), rules=(ask,))
    _, pause = desk.approved("lend_tool", ASK)
    record = store.action(pause.action_id)
    changed = replace(record, intent=replace(record.intent, items_argument=None))
    store.action = lambda action_id: changed
    assert desk.refused(lambda: desk.resume(pause)) == "stale_code"
    assert not loans.calls and not desk.broker.minted


def test_unresolved_list(store: Any, loans: Loans) -> None:
    desk = Desk(store, loans, change=fields_only("lend_tool", loans.unchecked))
    _, pause = desk.waiting("lend_tool", ASK)
    assert tuple(store.approval(pause.approval_id)[0].packet.arguments["tools"]) == IDS
    assert not loans.calls


def test_item_parent(store: Any, loans: Loans) -> None:
    asked: list[FactRequest] = []
    loans.facts["on_loan"] = True
    fetch = loans.fetch

    def record(request: FactRequest) -> Any:
        if request.name == "on_loan":
            asked.append(request)
        return fetch(request)

    def checked(cap: Capability) -> Capability:
        batch = loans.batch(cap)
        parent = ArgumentSpec("loan", ArgumentType.STRING, "Loan", pattern=r"L-\d+")
        return replace(batch, bindings=replace(batch.bindings, resource="loan"),
                       arguments=(MEMBER, parent, replace(batch.arguments[1], resolves="on_loan")))

    loans.fetch = record
    desk = Desk(store, loans, change=fields_only("lend_tool", checked))
    assert desk.run().act("lend_tool", dict(ASK, loan="L-1"), key="loan").verified
    assert [(q.subject, q.resource) for q in asked] == [("M-1001", item) for item in IDS] * 2
    assert all(q.parent_resource == "L-1" for q in asked)
    assert replace(asked[0], parent_resource="L-2").digest != asked[0].digest


def test_waiver_cannot_replace_item_checks(store: Any, loans: Loans) -> None:
    from causeway.errors import ConfigurationError
    from causeway.policy import NoPerson
    from guard_kit import NOW

    waiver = NoPerson("W", "lend_tool", "Desk lead", "The member has paid", NOW.date())
    with pytest.raises(ConfigurationError, match=r"items.*resolves=.*remove no_person"):
        Desk(store, loans, change=fields_only("lend_tool", loans.unchecked), waivers=(waiver,))


def test_foreign_item(batch: Desk, loans: Loans) -> None:
    mixed = dict(ASK, tools=(IDS[0], "T-999"))
    assert batch.refused(lambda: batch.run().act("lend_tool", mixed, key="loan")) == (
        "reference_unresolved"
    )
    assert not loans.calls


def test_duplicate_items_share_a_spelling(store: Any, loans: Loans) -> None:
    def change(cap: Capability) -> Capability:
        batch = loans.batch(cap)
        tool = replace(batch.arguments[1], pattern=r"[Tt]-\d+")
        return replace(batch, arguments=(MEMBER, tool))

    desk = Desk(store, loans, change=fields_only("lend_tool", change))
    args = dict(READ, tools=["T-04", "t-4"])
    assert desk.refused(lambda: desk.run().act("lend_tool", args, key="two")) == "duplicate_item"
    assert not loans.calls


def test_an_undo_must_cover_the_same_items(store: Any, loans: Loans) -> None:
    def change(cap: Capability) -> Capability:
        return loans.batch(cap) if cap.id in {"lend_tool", "take_back"} else cap

    desk = Desk(store, loans, change=change)
    run = desk.run()
    run.act("lend_tool", ASK, key="all")
    desk.run().act("take_back", dict(ASK, tools=IDS[:1]), key="one")
    assert not run.report().all_done
    assert "Done, later undone in part" in run.report().text()
    desk.run().act("take_back", dict(ASK, tools=list(reversed(IDS))), key="all")
    assert run.report().lines[0].undone and not run.report().all_done


@pytest.mark.parametrize("wrong", [False, True])
def test_reconcile_checks_one_item(store: Any, loans: Loans, wrong: bool) -> None:
    def change(cap: Capability) -> Capability:
        return replace(
            loans.batch(cap),
            reconciler=lambda i, k: CapabilityResult(
                {"secret": "private"}, external_ref=k, subject="M-2002" if wrong else i.subject
            ),
            verifier=lambda i, r: r.external_ref == i.idempotency_key,
        )

    desk = Desk(store, loans, change=fields_only("lend_tool", change))
    loans.after = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown) as lost:
        desk.run().act("lend_tool", ASK, key="loans")
    action = lost.value.action_id
    if wrong:
        with pytest.raises(OutcomeUnknown, match="landed but unverified"):
            desk.guard.reconcile(action)
        assert store.action(action).reason_code == "wrong_record"
        assert store.action(action).receipt.items_done == 0
    else:
        receipt = desk.guard.reconcile(action)
        assert receipt.items_done == 1 and receipt.result_class is ResultClass.PART_DONE
        assert receipt.external_ref == loans.calls[0].idempotency_key and not receipt.output
    assert len(loans.calls) == 1


def test_queue_recovery(store: Any, loans: Loans) -> None:
    def slow() -> None:
        if len(loans.landed) == 2:
            raise TimeoutError

    def batch(cap: Capability) -> Capability:
        return replace(loans.batch(cap), verifier=lambda i, r: i.item_index == 0 or bool(
            r.external_ref
        ))

    loans.after = slow
    desk = Desk(store, loans, change=fields_only("lend_tool", batch))
    with pytest.raises(OutcomeUnknown) as lost:
        desk.run().act("lend_tool", ASK, key="loan")
    with pytest.raises(OutcomeUnknown, match=r"return.*CapabilityResult.*external_ref"):
        desk.guard.reconcile(lost.value.action_id)
    assert len(loans.landed) == 2
    assert store.action(lost.value.action_id).receipt.items_done == 1


def test_item_verifier_recovery(store: Any, loans: Loans) -> None:
    checks = []

    def verify(intent: ActionIntent, result: CapabilityResult) -> bool | None:
        checks.append(intent.item)
        return None if len(checks) == 2 else True

    def batch(cap: Capability) -> Capability:
        return replace(loans.batch(cap), verifier=verify)

    desk = Desk(store, loans, change=fields_only("lend_tool", batch))
    with pytest.raises(OutcomeUnknown, match="not checked yet"):
        desk.run().act("lend_tool", ASK, key="loan")
    receipt = desk.guard.reconcile(loans.calls[0].action_id)
    assert checks == [IDS[0], IDS[1], IDS[1]]
    assert len(loans.calls) == receipt.items_done == 2
    assert receipt.result_class is ResultClass.PART_DONE


def test_item_reference(store: Any, loans: Loans) -> None:
    seen = []

    def verify(intent: ActionIntent, result: CapabilityResult) -> bool | None:
        seen.append((intent.item, result.external_ref))
        return None if len(seen) == 2 else True

    def batch(cap: Capability) -> Capability:
        return replace(loans.batch(cap), verifier=verify, handler=lambda intent, grant:
                       CapabilityResult(external_ref=0 if intent.item == IDS[1] else 7))

    desk = Desk(store, loans, change=fields_only("lend_tool", batch))
    with pytest.raises(OutcomeUnknown) as lost:
        desk.run().act("lend_tool", ASK, key="loan")
    receipt = desk.guard.reconcile(lost.value.action_id)
    assert seen == [(IDS[0], 7), (IDS[1], 0), (IDS[1], 0)]
    assert receipt.external_ref == "0" and receipt.items_done == 2


def test_settle_only_the_item_in_doubt(batch: Desk, loans: Loans) -> None:
    from guard_kit import LEAD

    def stop() -> None:
        if len(loans.calls) == 2:
            raise TimeoutError

    loans.after = stop
    with pytest.raises(OutcomeUnknown) as caught:
        batch.run().act("lend_tool", ASK, key="loan")
    action = caught.value.action_id
    batch.platform.approvals.settle(action_id=action, person=LEAD, happened=False,
                                    reason="The second loan never landed", now=batch.now)
    record = batch.store.action(action)
    assert record.status is S.PART_DONE and record.receipt.items_done == 1
    assert batch.events(events.SETTLEMENT)[0].payload["index"] == 1


@pytest.mark.parametrize("tool_ref", [True, False])
def test_one_undo_can_name_several_records(store: Any, loans: Loans, tool_ref: bool) -> None:
    def change(cap: Capability) -> Capability:
        if cap.id == "take_back" and tool_ref:
            # The list names tools. A different receipt number rules out a match.
            return replace(cap, handler=lambda i, g: CapabilityResult(external_ref=i.resource))
        return loans.batch(cap) if cap.id == "lend_tool" else cap

    run = Desk(store, loans, change=change).run()
    run.act("take_back", dict(READ, tool_id="T-001"), key="one")
    run.act("take_back", dict(READ, tool_id="T-004"), key="other")
    run.act("lend_tool", ASK, key="undo")
    assert [line.undone for line in run.report().lines] == [tool_ref, False, False]
    assert run.report().lines[1].undo == "none"


def test_a_lost_item_write_does_not_erase_a_reply(batch: Desk, loans: Loans) -> None:
    append = batch.store.append

    def fail(event: EventDraft, **how: Any) -> Any:
        if event.event_type == events.ITEM_DONE:
            raise StoreUnavailable("lost progress")
        return append(event, **how)

    batch.store.append = fail
    with pytest.raises(OutcomeUnknown) as lost:
        batch.run().act("lend_tool", ASK, key="loan")
    loans.remembers = lambda _: False
    with pytest.raises(OutcomeUnknown, match="found nothing"):
        batch.guard.reconcile(lost.value.action_id)
    assert batch.status(lost.value.action_id) is S.UNVERIFIED


def test_single_returns_cover_a_list(batch: Desk) -> None:
    run = batch.run()
    run.act("lend_tool", ASK, key="all")
    for tool in IDS:
        batch.run().act("take_back", dict(READ, tool_id=tool), key=tool)
        report = run.report()
        assert not report.all_done
        assert report.lines[0].undone == (tool == IDS[-1])
        assert ("later undone in part" in report.text()) == (tool != IDS[-1])


@pytest.mark.parametrize("position", [1, 2, 3])
@pytest.mark.parametrize("rejected", [False, True])
def test_a_person_counts_only_the_landed_items(
    batch: Desk, loans: Loans, position: int, rejected: bool
) -> None:
    from guard_kit import LEAD, SECOND_LEAD

    def stop() -> None:
        if len(loans.calls) == position:
            if rejected:
                loans.confirms = False
            else:
                raise TimeoutError

    loans.after = stop
    run = batch.run()
    with pytest.raises(OutcomeUnknown) as caught:
        run.act("lend_tool", ASK, key="loan")
    action = caught.value.action_id
    assert action
    settle = batch.platform.approvals.settle
    settle(action_id=action, person=LEAD, happened=True, now=batch.now,
           reason="The loan is on file")
    with pytest.raises(ContractViolation, match="no doubt"):
        settle(action_id=action, person=SECOND_LEAD, happened=True, now=batch.now,
               reason="The loan is on file")
    record = batch.store.action(action)
    assert record.status is (S.SUCCEEDED if position == 3 else S.PART_DONE)
    assert (record.receipt.items_done, record.receipt.items) == (position - 1, 3)
    assert record.receipt.verified is (False if rejected else None)
    if position < 3:
        assert f"{3 - position} not sent" in record.receipt.notes
    assert f"{position - 1} of 3 landed" in run.report().text()
    ends = "Landed, unverified" if position == 3 else "Partly done, unverified"
    assert f"{ends}, settled by a person" in run.report().text()
    assert ("check said no" in run.report().text()) is rejected
    replay = reconstruct(batch.store, run.run_id).actions[action]
    assert replay["items"] == 3 and replay["items_done"] == position - 1
    assert replay["status"] == record.status
    assert replay["verified"] is record.receipt.verified
    assert len(batch.events(events.SETTLEMENT)) == 1
    loans.confirms = True
    before = len(loans.checked)
    if rejected:
        assert batch.guard.reconcile(action).verified is False
        assert len(loans.checked) == before
    else:
        assert batch.guard.reconcile(action).verified is True
        assert len(loans.checked) == before + 1 and loans.checked[-1].item == IDS[position - 1]
        assert batch.guard.reconcile(action).items_done == position
        assert reconstruct(batch.store, run.run_id).actions[action]["items_done"] == position
        assert f"{position} of 3 landed" in run.report().text()
        assert len(loans.checked) == before + 1
    assert len(loans.calls) == position
    assert [item.item for item, _ in loans.asked] == ([] if rejected else [IDS[position - 1]])
    batch.store.verify()


@pytest.mark.parametrize("happened", [True, False])
def test_a_landing_without_verification_is_still_the_same_item(
    batch: Desk, loans: Loans, happened: bool
) -> None:
    from guard_kit import LEAD

    def stop() -> None:
        if len(loans.calls) == 2:
            raise TimeoutError

    loans.after = stop
    run = batch.run()
    with pytest.raises(OutcomeUnknown) as lost:
        run.act("lend_tool", ASK, key="loan")
    action = lost.value.action_id
    loans.confirms = False
    with pytest.raises(OutcomeUnknown, match="landed but unverified"):
        batch.guard.reconcile(action)
    batch.platform.approvals.settle(action_id=action, person=LEAD, happened=happened,
                                    reason="I checked the loan records", now=batch.now)
    assert batch.events(events.SETTLEMENT)[0].payload["index"] == 1
    assert "1 of 3 landed" in run.report().text()
    assert ("check said no" in run.report().text()) is happened
    assert batch.guard.reconcile(action).items_done == 1
    assert len(loans.calls) == 2 and len(loans.asked) == 1


def test_no_landing_on_the_first_item_leaves_the_whole_list_to_do(
    batch: Desk, loans: Loans,
) -> None:
    from guard_kit import LEAD

    loans.after = raising(TimeoutError())
    run = batch.run()
    with pytest.raises(OutcomeUnknown) as lost:
        run.act("lend_tool", ASK, key="loan")
    action = lost.value.action_id
    batch.platform.approvals.settle(action_id=action, person=LEAD, happened=False,
                                    reason="No loan is on file", now=batch.now)
    assert batch.store.action(action).status is S.NOT_EXECUTED
    assert "0 of 3 landed" in run.report().text()
    assert len(loans.calls) == 1
    with pytest.raises(NotExecuted):
        batch.guard.reconcile(action)
    loans.after = lambda: None
    assert run.act("lend_tool", ASK, key="loan").items_done == 3
    assert len(loans.calls) == 4

"""The grant going in and the record coming back must fit the request."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from causeway.contracts.action import CredentialGrant
from causeway.contracts.store import ActionStatus
from causeway.errors import NotExecuted, OutcomeUnknown, PolicyDenied
from causeway.evidence import events
from causeway.registry.capability import CapabilityResult
from guard_kit import AUDITOR, CLERK, LEND, NOW, READ, Desk, fields_only


def returning(store: Any, name: str, result: CapabilityResult) -> Desk:
    change = fields_only(name, lambda cap: replace(cap, handler=lambda i, g: result))
    return Desk(store, change=change)


def refusal(desk: Desk, kind: str) -> str:
    (event,) = desk.events(kind)
    detail = desk.store.protected(event.protected_ref, reader=AUDITOR, reason="test")
    return str(detail["detail"])


@pytest.mark.parametrize(
    ("subject", "tenant"),
    [("M-2002", CLERK.tenant), (None, CLERK.tenant), ("M-1001", "elsewhere"), ("M-1001", None)],
)
def test_another_persons_record_is_not_released(
    store: Any, subject: str | None, tenant: str | None
) -> None:
    result = CapabilityResult({"tools_out": 99}, subject=subject, tenant=tenant)
    desk = returning(store, "read_member", result)
    with pytest.raises(NotExecuted, match="the action did not run"):
        desk.run().act("read_member", READ)
    (action,) = store.actions()
    assert action.status is ActionStatus.NOT_EXECUTED
    assert action.reason_code == "wrong_record"
    assert action.receipt is None
    field = "subject" if subject != READ["member_id"] else "tenant"
    assert refusal(desk, events.ACTION_NOT_EXECUTED) == (
        f"record: {field} missing or different: return CapabilityResult({field}=record.{field})"
    )


def test_one_tenant_needs_only_the_subject(store: Any) -> None:
    result = CapabilityResult({"tools_out": 3}, subject="M-1001")
    change = fields_only("read_member", lambda cap: replace(cap, handler=lambda i, g: result))
    desk = Desk(store, change=change, tenants=frozenset({CLERK.tenant}))
    assert desk.run().act("read_member", READ).output == {"tools_out": 3}


@pytest.mark.parametrize("wrong", [{"subject": "M-2002"}, {"tenant": "elsewhere"}])
def test_a_wrong_write_is_unverified(store: Any, wrong: dict[str, str]) -> None:
    result = CapabilityResult({"reference": "not ours"}, external_ref="private", **wrong)
    desk = returning(store, "lend_tool", result)
    with pytest.raises(OutcomeUnknown, match="outcome_unknown"):
        desk.run().act("lend_tool", LEND, key="loan")
    (action,) = store.actions()
    assert action.status is ActionStatus.UNVERIFIED
    assert action.reason_code == "wrong_record"
    assert desk.why(action.intent.action_id) == "wrong_record"
    assert action.receipt.verified is False
    assert not action.receipt.output and action.receipt.external_ref is None
    assert len(desk.events(events.ACTION_UNVERIFIED)) == 1


def wrong_grant(desk: Desk, **changes: Any) -> None:
    mint = desk.broker.mint

    def wider(**asked: Any) -> CredentialGrant:
        return replace(mint(**asked), **changes)

    desk.broker.mint = wider  # type: ignore[method-assign]
    with pytest.raises(PolicyDenied, match="unavailable") as caught:
        desk.run().act("lend_tool", LEND, key="loan")
    assert desk.why(caught.value.action_id) == "grant_mismatch"
    assert "issue only the requested rights for up to 15 minutes" in refusal(
        desk, events.POLICY_DENIED
    )
    assert not desk.events(events.ACTION_STARTED)
    assert not desk.library.grants


@pytest.mark.parametrize(
    "changes",
    [
        {"scope": frozenset({"lend_tool:invoke", "take_back:invoke"})},
        {"resource": "T-003"},
        {"audience": "another"},
        {"environment": "production"},
        {"environment": ""},
        {"idempotency_key": "another"},
        {"fields": frozenset({"reference", "secret"})},
        {"fields": None},
        {"expires_at": NOW + timedelta(minutes=15, microseconds=1)},
        {"expires_at": NOW},
    ],
)
def test_a_wider_grant_never_reaches_the_handler(desk: Desk, changes: dict[str, Any]) -> None:
    wrong_grant(desk, **changes)


def test_a_grant_without_scope_is_refused(desk: Desk) -> None:
    wrong_grant(desk, scope=frozenset())


@pytest.mark.parametrize("absent", ["subject", "tenant", "both"])
def test_missing_identity(store: Any, absent: str) -> None:
    result = CapabilityResult(
        {"tools_out": 99}, subject="M-1001" if absent == "tenant" else None,
        tenant=CLERK.tenant if absent == "subject" else None,
    )
    desk = returning(store, "read_member", result)
    with pytest.raises(NotExecuted, match=r"^the action did not run$"):
        desk.run().act("read_member", READ)
    (event,) = desk.events(events.ACTION_NOT_EXECUTED)
    assert set(event.payload) == {"duration_ms"}
    detail = store.protected(event.protected_ref, reader=AUDITOR, reason="test")
    assert detail["reason_code"] == desk.why(event.action_id) == "wrong_record"
    fields = {"subject", "tenant"} if absent == "both" else {absent}
    for name in ("subject", "tenant"):
        assert (f"{name}=" in detail["detail"]) == (name in fields)
    assert "CapabilityResult(" in detail["detail"]


@pytest.mark.parametrize("failure", ["wrong_record", "verifier", "timeout"])
def test_landed_is_not_verified(store: Any, failure: str) -> None:
    from causeway.evidence import reconstruct
    from guard_kit import raising

    def change(cap: Any) -> Any:
        def lend(intent: Any, grant: Any) -> CapabilityResult:
            answer = cap.handler(intent, grant)
            return replace(answer, subject="M-2002") if failure == "wrong_record" else answer

        return replace(cap, handler=lend)

    desk = Desk(store, change=fields_only("lend_tool", change))
    if failure == "timeout":
        desk.library.after = raising(TimeoutError())
    desk.library.confirms = failure == "wrong_record"
    run = desk.run()
    with pytest.raises(OutcomeUnknown) as lost:
        run.act("lend_tool", LEND, key="loan")
    action = lost.value.action_id
    for _ in range(2):
        with pytest.raises(OutcomeUnknown, match=r"landed.*check the record"):
            desk.guard.reconcile(action)
        desk.library.confirms = True
    record = store.action(action)
    assert record.status is ActionStatus.UNVERIFIED
    assert record.receipt.verified is False and "landed" in record.receipt.notes
    if failure == "wrong_record":
        assert record.reason_code == "wrong_record" and not record.receipt.output
    replay = reconstruct(store, run.run_id)
    assert replay.actions[action]["status"] == "unverified"
    assert replay.actions[action]["landed"] is True and replay.to_reconcile == (action,)
    assert len(desk.library.grants) == 1


def test_a_lost_close_keeps_the_wrong_record(store: Any) -> None:
    from causeway.errors import StoreUnavailable

    move = store.move_action

    def fail(*args: Any, **changes: Any) -> Any:
        if changes["events"][0].event_type == events.ACTION_UNVERIFIED:
            raise StoreUnavailable("lost write")
        return move(*args, **changes)

    def change(cap: Any) -> Any:
        def lend(intent: Any, grant: Any) -> CapabilityResult:
            return replace(cap.handler(intent, grant), subject="M-2002")

        return replace(cap, handler=lend)

    desk = Desk(store, change=fields_only("lend_tool", change))
    store.move_action = fail
    with pytest.raises(OutcomeUnknown) as lost:
        desk.run().act("lend_tool", LEND, key="loan")
    store.move_action = move
    with pytest.raises(OutcomeUnknown, match="landed"):
        desk.guard.reconcile(lost.value.action_id)
    assert store.action(lost.value.action_id).reason_code == "wrong_record"


def test_a_landed_read_still_needs_the_record(store: Any) -> None:
    def timeout(intent: Any, grant: Any) -> CapabilityResult:
        raise TimeoutError

    def change(cap: Any) -> Any:
        return replace(
            cap, handler=timeout, verifier=lambda i, r: True, reconciler=lambda i, k: True
        )

    desk = Desk(store, change=fields_only("read_member", change))
    with pytest.raises(OutcomeUnknown) as lost:
        desk.run().act("read_member", READ)
    with pytest.raises(OutcomeUnknown, match="landed"):
        desk.guard.reconcile(lost.value.action_id)
    record = store.action(lost.value.action_id)
    assert record.status is ActionStatus.UNVERIFIED and record.reason_code == "wrong_record"


@pytest.mark.parametrize("wrong", [None, "subject", "tenant", "reference"])
def test_reconcile_checks_the_record(store: Any, wrong: str | None) -> None:
    from guard_kit import raising

    ledger = {"REF-1": LEND}
    result = CapabilityResult(
        {"reference": "REF-1", "secret": "private"},
        external_ref="other" if wrong == "reference" else "REF-1",
        subject="M-2002" if wrong == "subject" else LEND["member_id"],
        tenant="elsewhere" if wrong == "tenant" else CLERK.tenant,
    )

    def change(cap: Any) -> Any:
        return replace(
            cap, reconciler=lambda i, k: result,
            verifier=lambda i, r: ledger.get(r.external_ref) == i.arguments,
        )

    desk = Desk(store, change=fields_only("lend_tool", change))
    desk.library.after = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown) as lost:
        desk.run().act("lend_tool", LEND, key="loan")
    action = lost.value.action_id
    if wrong:
        with pytest.raises(OutcomeUnknown, match="landed but unverified"):
            desk.guard.reconcile(action)
        record = store.action(action)
        assert record.status is ActionStatus.UNVERIFIED and "landed" in record.receipt.notes
        if wrong == "reference":
            assert record.reason_code == "unverified"
        else:
            assert record.reason_code == "wrong_record"
            assert not record.receipt.output and record.receipt.external_ref is None
    else:
        receipt = desk.guard.reconcile(action)
        assert receipt.verified and receipt.external_ref == "REF-1"
        assert receipt.output == {"reference": "REF-1"}
        assert receipt == store.action(action).receipt
    assert len(desk.library.grants) == 1


def test_bad_reconciler_answer_keeps_the_doubt(desk: Desk) -> None:
    from guard_kit import raising

    desk.library.after = raising(TimeoutError())
    desk.library.remembers = lambda there: 1
    with pytest.raises(OutcomeUnknown) as lost:
        desk.run().act("lend_tool", LEND, key="loan")
    with pytest.raises(OutcomeUnknown, match="return None, False, True or a CapabilityResult"):
        desk.guard.reconcile(lost.value.action_id)
    assert desk.status(lost.value.action_id) is ActionStatus.UNKNOWN


def test_reconcile_respects_the_grant_and_masks_output(store: Any) -> None:
    def timeout(intent: Any, grant: CredentialGrant) -> CapabilityResult:
        raise TimeoutError

    result = CapabilityResult(
        {"name": "Private", "email": "private@example.org", "tools_out": 9, "extra": 1},
        subject="M-1001", tenant=CLERK.tenant,
    )

    def change(cap: Any) -> Any:
        return replace(
            cap, handler=timeout, verifier=lambda i, r: r == result,
            reconciler=lambda i, k: result,
        )

    desk = Desk(store, change=fields_only("read_member", change), agent_model="offline-judge")
    mint = desk.broker.mint

    def narrow(**asked: Any) -> CredentialGrant:
        return replace(mint(**asked), fields=frozenset({"name", "tools_out"}))

    desk.broker.mint = narrow  # type: ignore[method-assign]
    with pytest.raises(OutcomeUnknown) as lost:
        desk.run().act("read_member", READ)
    receipt = desk.guard.reconcile(lost.value.action_id)
    assert set(receipt.output) == {"name", "tools_out"}
    assert receipt.output["name"].startswith("[PERSONAL:") and receipt.output["tools_out"] == 9
    assert receipt.output == store.action(receipt.action_id).receipt.output


def test_reconcile_records_what_went_out(store: Any) -> None:
    from causeway.contracts.policy import Obligation
    from causeway.policy.pack import Rule, RuleEffect
    from guard_kit import raising

    rule = Rule(
        "record-loans", RuleEffect.REQUIRE, capabilities=frozenset({"lend_tool"}),
        obligations=frozenset({Obligation.RECORD_DISCLOSURE}),
    )
    recovered = CapabilityResult(external_ref="REF-1", disclosed=("loan",))
    change = fields_only("lend_tool", lambda cap: replace(cap, reconciler=lambda i, k: recovered))
    desk = Desk(store, change=change, rules=(rule,))
    desk.library.after = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown) as lost:
        desk.run().act("lend_tool", LEND, key="loan")
    receipt = desk.guard.reconcile(lost.value.action_id)
    assert store.action(receipt.action_id).released == {"loan"}
    _, confirmed = desk.events(events.DISCLOSURE_RECORDED)
    detail = store.protected(confirmed.protected_ref, reader=AUDITOR, reason="review")
    assert detail["what"] == ["loan"]


@pytest.mark.parametrize("answer", [True, False])
def test_verifier_recovery(store: Any, answer: bool) -> None:
    from test_speech import PAID, REFUND_AND_SAY, office

    checks = []

    def verify(intent: Any, result: CapabilityResult) -> bool | None:
        checks.append(result.external_ref)
        if len(checks) == 1:
            raise TimeoutError
        if len(checks) == 2:
            return None
        return answer if len(checks) == 3 else True

    change = fields_only("refund_deposit", lambda cap: replace(cap, verifier=verify))
    desk = office(PAID, change=change, store=store)
    run, pause = desk.approved(run=desk.run(capabilities=REFUND_AND_SAY))
    with pytest.raises(OutcomeUnknown):
        desk.resume(pause)
    action = pause.action_id
    with pytest.raises(OutcomeUnknown, match=r"not checked yet.*reconcile"):
        desk.guard.reconcile(action)
    assert store.action(action).status is ActionStatus.UNVERIFIED
    if answer:
        assert desk.guard.reconcile(action).verified
        assert run.say("paid", action=action).text == "Refunded 40 EUR."
    else:
        for _ in range(2):
            with pytest.raises(OutcomeUnknown, match="landed but unverified"):
                desk.guard.reconcile(action)
        assert desk.refused(lambda: run.say("paid", action=action)) == "wrong_outcome"
    assert checks == ["REF-1"] * 3 and len(desk.library.landed) == 1


def test_no_after_an_outage_keeps_the_payment_on_hold(store: Any) -> None:
    change = fields_only("refund_deposit", lambda cap: replace(cap, reconciler=lambda *_: None))
    desk = Desk(store, change=change)
    desk.library.confirms = None
    _, pause = desk.approved()
    with pytest.raises(OutcomeUnknown, match="not checked yet"):
        desk.resume(pause)
    desk.library.confirms = False
    with pytest.raises(OutcomeUnknown, match="check the record"):
        desk.guard.reconcile(pause.action_id)
    desk.library.confirms = True
    with pytest.raises(OutcomeUnknown):
        desk.guard.reconcile(pause.action_id)
    record = store.action(pause.action_id)
    assert record.receipt.verified is False and not record.landed_unverified
    assert desk.refused(lambda: desk.waiting(key="another")) == "outcome_open"


def test_retry_after_a_lost_reply(store: Any) -> None:
    from causeway.evidence import reconstruct
    from guard_kit import raising

    desk = Desk(store)
    desk.library.after = raising(TimeoutError())
    run = desk.run()
    with pytest.raises(OutcomeUnknown) as lost:
        run.act("lend_tool", LEND, key="loan")
    action = lost.value.action_id
    desk.library.confirms = None
    with pytest.raises(OutcomeUnknown, match="not checked yet"):
        desk.guard.reconcile(action)
    prior = reconstruct(store, run.run_id).actions[action]
    assert prior["status"] == "unverified" and prior["verified"] is None
    desk.library.confirms = True
    assert desk.guard.reconcile(action).verified
    replay = reconstruct(store, run.run_id).actions[action]
    assert replay["status"] == "succeeded" and replay["verified"] is True
    assert desk.library.did("lend_tool") == 1


def test_verifier_can_answer_when_the_reconciler_cannot(desk: Desk) -> None:
    desk.library.confirms = None
    desk.library.remembers = lambda _: None
    with pytest.raises(OutcomeUnknown, match="not checked yet") as lost:
        desk.run().act("lend_tool", LEND, key="loan")
    desk.library.confirms = True
    assert desk.guard.reconcile(lost.value.action_id).verified
    assert desk.library.did("lend_tool") == 1


@pytest.mark.parametrize("answer", [False, None])
def test_empty_lookup_cannot_erase_a_reply(desk: Desk, answer: bool | None) -> None:
    desk.library.confirms = answer
    _, pause = desk.approved()
    with pytest.raises(OutcomeUnknown):
        desk.resume(pause)
    desk.library.remembers = lambda _: False
    with pytest.raises(OutcomeUnknown, match=r"found nothing.*check the record"):
        desk.guard.reconcile(pause.action_id)
    record = desk.store.action(pause.action_id)
    assert record.status is ActionStatus.UNVERIFIED
    assert "reconciler found nothing" in record.receipt.notes
    assert desk.refused(lambda: desk.waiting(key="another")) == "outcome_open"
    desk.library.confirms = True
    if answer is None:
        with pytest.raises(OutcomeUnknown, match="conflicting"):
            desk.guard.reconcile(pause.action_id)
        assert desk.store.action(pause.action_id).reason_code == "conflicting_reply"
    else:
        with pytest.raises(OutcomeUnknown):
            desk.guard.reconcile(pause.action_id)


def test_a_malformed_reply_is_still_a_reply(store: Any) -> None:
    def broken(cap: Any) -> Any:
        return replace(cap, handler=lambda *_: None, reconciler=lambda *_: False)

    desk = Desk(store, change=fields_only("lend_tool", broken))
    with pytest.raises(OutcomeUnknown) as lost:
        desk.run().act("lend_tool", LEND, key="loan")
    # The verifier says yes while the lookup says no.
    with pytest.raises(OutcomeUnknown, match="conflicting replies"):
        desk.guard.reconcile(lost.value.action_id)
    assert desk.status(lost.value.action_id) is ActionStatus.UNVERIFIED


@pytest.mark.parametrize("wrong", [False, True])
def test_a_lost_result_can_be_checked_after_a_person_found_the_payment(
    store: Any, wrong: bool
) -> None:
    from guard_kit import LEAD, raising

    def change(cap: Any) -> Any:
        return replace(
            cap, verifier=lambda intent, result: result.external_ref == "paid",
            reconciler=lambda intent, key: CapabilityResult(
                external_ref="paid", subject="M-2002" if wrong else intent.subject,
            ),
        )

    desk = Desk(store, change=fields_only("refund_deposit", change))
    _, pause = desk.approved()
    desk.library.after = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown):
        desk.resume(pause)
    action = pause.action_id
    desk.platform.approvals.settle(action_id=action, person=LEAD, happened=True,
                                   reason="I checked the bank statement", now=desk.now)
    if wrong:
        with pytest.raises(OutcomeUnknown, match="landed but unverified"):
            desk.guard.reconcile(action)
        assert store.action(action).reason_code == "wrong_record"
        assert store.action(action).receipt.verified is False
    else:
        assert desk.guard.reconcile(action).verified is True
    assert desk.library.did("refund_deposit") == 1

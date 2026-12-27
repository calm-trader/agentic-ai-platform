"""Whole actions across declarations, policy, the guard and each store."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from causeway.authority import HmacSigner
from causeway.contracts.action import ResultClass
from causeway.contracts.facts import Fact, FactCondition, FactRequest
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.policy import Obligation
from causeway.contracts.store import ActionStatus
from causeway.errors import (
    ApprovalRequired,
    NotExecuted,
    OutcomeUnknown,
    PolicyDenied,
    ProfileViolation,
)
from causeway.evidence import events
from causeway.gateway.facts import answer
from causeway.policy import NoPerson, Rule, RuleEffect
from causeway.registry import ArgumentSpec, ArgumentType, CapabilityResult
from causeway.sdk import Platform
from guard_kit import (
    AUDITOR,
    CLERK,
    KEY,
    LEAD,
    NOTICE,
    NOW,
    OTHER_CLERK,
    READ,
    REFUND,
    WORKLOAD,
    Desk,
    ToolLibrary,
    fields_only,
    tool_capabilities,
)
from test_begin_required import small_app
from test_guard_items import ASK, IDS, Loans
from test_guard_obligations import plain_profile
from test_guard_steps import Sources, references
from test_profile_government import SaysYes, file_note, note_taker


def test_a_general_permission_is_not_a_case_record(store: Any) -> None:
    signer = HmacSigner({"k1": KEY}, "k1")
    ran: list[str] = []
    asked: list[FactRequest] = []

    class Records(SaysYes):
        def fetch(self, request: FactRequest) -> Fact | None:
            asked.append(request)
            return super().fetch(request)

    with note_taker("privacy_act_record", ran) as notes:
        (provider,) = notes.spec.fact_providers
        spec = replace(notes.spec, fact_providers=(Records(provider.names),))
    (pack,) = spec.domain_packs
    (rule,) = pack.rules
    # The government profile already requires ai_use_authorized on every write.
    bare = replace(pack, rules=(replace(rule, facts=()),))
    with pytest.raises(ProfileViolation, match=r"note\.file.*name a fact your records can answer"):
        Platform.build(replace(spec, domain_packs=(bare,)), store=store, signer=signer)
    assert not store.approvals() and not ran and not asked
    file_note(Platform.build(spec, store=store, signer=signer), "eligibility_determination")
    assert {r.name for r in asked} == {"ai_use_authorized", "case.exists"}
    assert {r.resource for r in asked if r.name == "case.exists"} == {"r1"}
    assert len(ran) == 1 and store.action(ran[0]).status is ActionStatus.SUCCEEDED


class Deposits(ToolLibrary):
    covers_amount = frozenset({"deposit.available"})

    def __init__(self) -> None:
        super().__init__()
        self.facts["deposit.available"] = True
        self.requests: list[FactRequest] = []

    def fetch(self, request: FactRequest) -> Fact | None:
        if request.name != "deposit.available":
            return super().fetch(request)
        self.requests.append(request)
        enough = request.amount == Decimal(40) and request.currency == "EUR"
        return answer(request, holds=enough, source="deposits", ref="D-1")


COVER = Rule(
    "check-deposit", RuleEffect.REQUIRE, capabilities=frozenset({"refund_deposit"}),
    facts=(FactCondition("deposit.available"),),
)


def waiver() -> NoPerson:
    return NoPerson(
        "W-1", "refund_deposit", "Head of lending", "Deposits checks the amount",
        NOW.date(),
    )


def test_money_needs_both_the_waiver_and_the_amount(store: Any) -> None:
    deposits = Deposits()
    permit = waiver()
    with pytest.raises(ProfileViolation, match=r"refund_deposit pays.*covers_amount"):
        Desk(store, deposits, waivers=(permit,))
    desk = Desk(store, deposits, rules=(COVER,), waivers=(permit,))
    run = desk.run()
    too_much = {**REFUND, "amount": "41"}
    assert desk.refused(lambda: run.act("refund_deposit", too_much, key="a")) == (
        "fact_missing:deposit.available"
    )
    assert run.act("refund_deposit", REFUND, key="b").verified
    assert not store.approvals()
    assert desk.events(events.ACTION_STARTED)[0].payload["waiver"] == permit.id
    assert {r.amount for r in deposits.requests} == {Decimal(40), Decimal(41)}
    assert all(r.currency == "EUR" and r.subject == READ["member_id"] for r in deposits.requests)
    assert deposits.did("refund_deposit") == 1


def test_an_expired_waiver_needs_no_amount_fact_at_start(store: Any) -> None:
    permit = waiver()
    desk = Desk(store, waivers=(permit,), now=permit.ends_at)
    run = desk.run(replace(CLERK, authenticated_at=desk.now))
    desk.approved(run=run)
    assert run.act("refund_deposit", REFUND, key="k-1").verified
    assert "waiver" not in desk.events(events.ACTION_STARTED)[0].payload


def test_the_amount_alone_still_needs_a_person(store: Any) -> None:
    desk = Desk(store, Deposits(), rules=(COVER,))
    run, pause = desk.waiting()
    assert not desk.library.landed
    desk.vote(pause.approval_id)
    assert run.act("refund_deposit", REFUND, key="k-1").verified
    assert desk.library.did("refund_deposit") == 1


def test_the_waiver_ends_while_the_broker_works(store: Any) -> None:
    permit = waiver()
    desk = Desk(
        store, Deposits(), rules=(COVER,), waivers=(permit,),
        now=permit.ends_at - timedelta(seconds=1),
    )
    run = desk.run(replace(CLERK, authenticated_at=desk.now))
    desk.broker.when_asked = lambda: desk.wait(seconds=1)
    assert desk.refused(lambda: run.act("refund_deposit", REFUND, key="k-1")) == "waiver_ended"
    assert desk.broker.minted == 1 and not desk.events(events.ACTION_STARTED)
    assert not desk.library.grants and not desk.queue()
    _, pause = desk.waiting(run=run)
    desk.vote(pause.approval_id)
    assert run.act("refund_deposit", REFUND, key="k-1").verified


def test_two_payments_share_the_order_total(store: Any) -> None:
    library = ToolLibrary()
    pay = next(c for c in tool_capabilities(library) if c.id == "refund_deposit")
    order = ArgumentSpec("order_id", ArgumentType.STRING, "Order", pattern=r"O-\d+")
    total = Limit(LimitScope.RESOURCE, timedelta(days=365), max_amount=Decimal(60))

    spec = small_app()
    refund = replace(
        pay, domain="orders", conflicts_with=frozenset(), arguments=(*pay.arguments, order),
        bindings=replace(pay.bindings, resource="order_id"), limits=(total,),
    )
    credit = replace(refund, id="credit_order", summary="Credit the order")
    names = frozenset({refund.id, credit.id})
    allow = Rule("repay", RuleEffect.ALLOW, capabilities=names)
    spec = replace(
        spec, capabilities=(refund, credit), tenants=frozenset({CLERK.tenant}),
        domain_packs=(replace(spec.domain_packs[0], rules=(allow,)),),
    )
    app = Platform.build(spec, store=store, signer=HmacSigner({"k1": KEY}, "k1"), clock=lambda: NOW)
    run = app.begin(
        principal=CLERK, workload=WORKLOAD, purpose="customer_service",
        capabilities=names, subject=READ["member_id"],
    )

    def paid(name: str, order_id: str, key: str) -> None:
        args = {**REFUND, "order_id": order_id}
        with pytest.raises(ApprovalRequired) as asked:
            run.act(name, args, key=key)
        packet = app.approvals.look(asked.value.approval_id, reader=LEAD, reason="to decide")
        app.approvals.vote(
            approval_id=packet.approval_id, approver=LEAD, outcome=DecisionOutcome.APPROVED,
            packet_digest=packet.packet_digest, now=NOW,
        )
        assert run.act(name, args, key=key).verified

    paid(refund.id, "O-1", "a")
    with pytest.raises(PolicyDenied, match="limit_reached") as refused:
        run.act(credit.id, {**REFUND, "order_id": "O-1"}, key="b")
    why = app.why(refused.value.action_id, reader=AUDITOR, reason="test")
    assert why.partition(": ")[0] == "limit_reached"
    assert not app.approvals.pending(reader=AUDITOR)
    paid(credit.id, "O-2", "c")
    assert [entry["what"] for entry in library.landed] == [refund.id, credit.id]


def test_changed_code_needs_a_new_vote(store: Any, tmp_path: Path) -> None:
    source = tmp_path / "orders.py"
    source.write_text("days = 7\n")
    old = Desk(store, code_roots=(tmp_path,))
    run, first = old.approved()
    source.write_text("days = 8\n")
    new = Desk(store, old.library, code_roots=(tmp_path,))
    again = new.run(run_id=run.run_id)
    assert new.refused(lambda: again.act("refund_deposit", REFUND, key="k-1")) == "stale_code"
    assert new.status(first.action_id) is ActionStatus.STALE and not new.library.landed
    _, second = new.waiting(run=again)
    assert second.approval_id != first.approval_id
    new.vote(second.approval_id)
    done = again.act("refund_deposit", REFUND, key="k-1")
    assert done.build == new.platform.code_digest.all and done.verified
    assert new.library.did("refund_deposit") == 1


@pytest.mark.parametrize("lost_reply", [False, True])
def test_a_switch_after_two_items(store: Any, lost_reply: bool) -> None:
    loans = Loans()
    review = Rule(
        "ask", RuleEffect.REQUIRE, capabilities=frozenset({"lend_tool"}),
        obligations=frozenset({Obligation.REQUIRE_HUMAN_APPROVAL}),
    )
    desk = Desk(store, loans, rules=(review,), change=fields_only("lend_tool", loans.batch))

    def stop() -> None:
        if len(loans.landed) == 2:
            desk.platform.set_switch("all", off=True, by="ops", reason="stop")
            if lost_reply:
                raise TimeoutError()

    loans.after = stop
    run, pause = desk.approved("lend_tool", ASK)
    if lost_reply:
        with pytest.raises(OutcomeUnknown):
            run.act("lend_tool", ASK, key="k-1")
        assert desk.status(pause.action_id) is ActionStatus.UNKNOWN
    else:
        done = run.act("lend_tool", ASK, key="k-1")
        assert done.result_class is ResultClass.PART_DONE and done.items_done == 2
    desk.platform.set_switch("all", off=False, by="ops", reason="resume")
    if lost_reply:
        with pytest.raises(OutcomeUnknown):
            run.act("lend_tool", ASK, key="k-1")
    else:
        assert run.act("lend_tool", ASK, key="k-1") == done
    settled = desk.guard.reconcile(pause.action_id)
    assert settled.result_class is ResultClass.PART_DONE and settled.items_done == 2
    assert [i.item for i in loans.calls] == list(IDS[:2])
    assert [i.item for i, _ in loans.asked] == ([IDS[1]] if lost_reply else [])
    assert len(desk.events(events.ACTION_STARTED)) == 1


def test_the_read_outlasts_the_run_for_one_person(store: Any) -> None:
    desk = Desk(store, profile=plain_profile(), agent_model="offline-judge")
    store._clock = lambda: desk.now
    read = desk.run()
    assert read.act("read_member", READ).output["email"] == "wil@example.org"
    read.end()
    desk.wait(hours=23, minutes=59)
    assert desk.refused(lambda: desk.run().act("send_notice", NOTICE, key="a")) == (
        "egress_run_label_refused"
    )
    for person, subject in ((OTHER_CLERK, "M-1001"), (CLERK, "M-1002"), (CLERK, "M-1001")):
        who = replace(person, authenticated_at=desk.now)
        run = desk.run(who, subject=subject)
        args = {**NOTICE, "member_id": subject}
        desk.approved("send_notice", args, run=run, key=subject)
        assert run.act("send_notice", args, key=subject).verified
        if subject == "M-1002":
            desk.wait(minutes=2)
    assert desk.library.did("send_notice") == 3


@pytest.mark.parametrize("other", [False, True])
def test_a_read_without_a_tenant(store: Any, other: bool) -> None:
    tenants = {CLERK.tenant, "next-town"} if other else {CLERK.tenant}
    result = CapabilityResult({"tools_out": 3}, subject="M-1001")
    change = fields_only("read_member", lambda cap: replace(cap, handler=lambda i, g: result))
    desk = Desk(store, change=change, tenants=frozenset(tenants))
    if other:
        with pytest.raises(NotExecuted, match="the action did not run"):
            desk.run().act("read_member", READ)
        (record,) = store.actions()
        assert record.reason_code == "wrong_record" and record.receipt is None
    else:
        assert desk.run().act("read_member", READ).output == {"tools_out": 3}


def test_an_unknown_source_never_reaches_review(store: Any) -> None:
    library = Sources()
    library.missing = "S-2"
    desk = Desk(store, library, change=fields_only("send_notice", references))
    args = {**NOTICE, "refs": ["S-1", "S-2"]}
    assert desk.refused(lambda: desk.run().act("send_notice", args, key="k")) == (
        "reference_unresolved"
    )
    assert library.looked_up == ["S-1", "S-2"] and not store.approvals()
    assert not desk.events(events.APPROVAL_REQUESTED) and not library.grants

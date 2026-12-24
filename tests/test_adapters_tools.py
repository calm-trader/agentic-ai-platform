"""What a model is offered, and what it is told."""

from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest

from causeway.adapters.tools import NEXT, dispatch, export_tools, resume, tool_name
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.evidence import EvidenceEvent
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import WorkloadIdentity
from causeway.contracts.risk import RiskTier
from causeway.contracts.store import ActionStatus
from causeway.errors import ConfigurationError, NotExecuted, PublicCode, StoreUnavailable
from causeway.evidence import events
from causeway.registry.capability import ArgumentSpec, ArgumentType, CapabilityResult
from causeway.runtime.budgets import RunBudget
from causeway.sdk.app import AppSpec
from causeway.sdk.platform import Platform
from causeway.sdk.run import AgentRun
from causeway.templates.general.app import build, staff
from causeway.templates.general.facts import Shop
from causeway.templates.healthcare.app import build as build_clinic

ORDER = {"order_id": "ORD-1001", "customer_id": "CUS-1001"}
REFUND = ORDER | {"amount": "25"}


def start(spec: AppSpec, **options: Any) -> AgentRun:
    return Platform.build(spec).begin(
        principal=staff("agent-1", "care_agent"),
        workload=WorkloadIdentity("test", "1", "test"),
        purpose="customer_service",
        subject="CUS-1001",
        **options,
    )


def rejections(run: AgentRun) -> list[EvidenceEvent]:
    return [e for e in run.platform.store.events() if e.event_type == events.DELEGATION_REJECTED]


def with_handler(shop: Shop, handler: Any) -> AppSpec:
    app = build(shop)
    reader, refunder = app.capabilities
    return replace(app, capabilities=(reader, replace(refunder, handler=handler)))


def approve(run: AgentRun, outcome: DecisionOutcome = DecisionOutcome.APPROVED) -> None:
    approvals = run.platform.approvals
    approver = staff("approver-1", "refund_approver")
    (waiting,) = approvals.pending(reader=approver)
    item = approvals.look(waiting.approval_id, reader=approver, reason="to decide")
    run.platform.approvals.vote(
        approval_id=item.approval_id,
        approver=approver,
        outcome=outcome,
        packet_digest=item.packet_digest,
        now=run.platform.clock(),
    )


# -- the export -----------------------------------------------------------------


def test_one_export_fits_every_vendor() -> None:
    tools = export_tools(build().capabilities)
    assert [t.name for t in tools] == ["order_read", "refund_issue"]
    schema = tools[1].schema
    assert schema["required"] == ["order_id", "customer_id", "amount"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["order_id"]["pattern"] == r"^(?:ORD-\d{4})$"
    assert schema["properties"]["amount"]["type"] == "string"  # never a binary float
    assert "cannot be undone" in tools[1].description
    json.dumps([t.schema for t in tools])


def test_labelled_arguments_say_they_take_tokens_and_do_not_forbid_them() -> None:
    (send, _) = export_tools(build_clinic().capabilities)
    body = send.schema["properties"]["body"]
    assert "[PHI:...]" in body["description"]
    assert "pattern" not in body and "maxLength" not in body
    assert "token" not in send.schema["properties"]["patient_id"]["description"]


def test_a_python_only_pattern_is_described_and_not_exported() -> None:
    reader = build().capabilities[0]
    odd = ArgumentSpec("order_id", ArgumentType.STRING, "x", pattern=r"(?P<n>ORD-\d{4})")
    (tool,) = export_tools([replace(reader, arguments=(odd, reader.arguments[1]))])
    assert "pattern" not in tool.schema["properties"]["order_id"]
    assert "(?P<n>" in tool.schema["properties"]["order_id"]["description"]


def test_two_ids_that_would_share_a_name_are_refused() -> None:
    reader = build().capabilities[0]
    with pytest.raises(ConfigurationError, match="would both be tool"):
        export_tools([reader, replace(reader, id="order_read")])
    with pytest.raises(ConfigurationError, match="cannot be a tool name"):
        tool_name("read an order")
    with pytest.raises(ConfigurationError, match="cannot be a tool name"):
        tool_name("a" * 65)


def test_a_prohibited_capability_is_not_offered_and_still_refused() -> None:
    app = build()
    reader, refunder = app.capabilities
    prohibited = replace(refunder, risk_tier=RiskTier.R5_PROHIBITED, handler=None)
    assert [t.capability for t in export_tools([reader, prohibited])] == ["order.read"]
    run = start(replace(app, capabilities=(reader, prohibited)))
    result = dispatch(run, "refund_issue", REFUND, "c1")
    assert (result["status"], result["code"]) == ("refused", "not_permitted")
    assert result["action_id"]  # refused by the guard, so it is on record


# -- dispatch -------------------------------------------------------------------


def test_every_public_code_has_advice() -> None:
    assert NEXT.keys() == set(PublicCode)


def test_the_exact_reason_stays_with_the_operator() -> None:
    shop = Shop()
    shop.orders["ORD-1001"].returnable = False
    run = start(build(shop))
    result = dispatch(run, "refund_issue", REFUND, "c1")
    assert result == {
        "status": "refused",
        "code": "not_permitted",
        "next": NEXT[PublicCode.NOT_PERMITTED],
        "action_id": result["action_id"],
    }
    why = run.platform.why(result["action_id"], reader=staff("ops", "operator"), reason="test")
    assert why not in json.dumps(result) and "fact" in why
    assert not shop.refunds


def test_a_rule_that_discloses_its_reason_does_not_disclose_it_to_the_model() -> None:
    app = build()
    (pack,) = app.domain_packs
    from causeway.policy import Rule, RuleEffect

    loud = Rule(
        id="loud",
        effect=RuleEffect.DENY,
        capabilities=frozenset({"refund.issue"}),
        reason_code="under_investigation",
        disclose_reason=True,
        description="This customer is under investigation",
    )
    run = start(replace(app, domain_packs=(replace(pack, rules=(*pack.rules, loud)),)))
    result = dispatch(run, "refund_issue", REFUND, "c1")
    assert result["status"] == "refused"
    assert "investigation" not in json.dumps(result)


def test_an_unknown_tool_and_one_not_held_get_the_same_answer_on_record() -> None:
    run = start(build(), capabilities=frozenset({"order.read"}))
    unknown = dispatch(run, "drop_tables", {}, "c1")
    not_held = dispatch(run, "refund_issue", REFUND, "c2")
    assert unknown == not_held and unknown["status"] == "refused"
    found = rejections(run)
    assert len(found) == 2
    assert all("drop_tables" not in str(e.payload) for e in found)


def test_a_call_that_is_turned_away_is_on_record_and_costs() -> None:
    run = start(build())
    before = run.budget.tool_calls
    assert dispatch(run, "refund_issue", REFUND, "")["code"] == "invalid_request"
    assert dispatch(run, "refund_issue", {"order_id": "\ud800"}, "c1")["code"] == "invalid_request"
    assert len(rejections(run)) == 2 == run.budget.tool_calls - before


def test_the_same_call_id_has_one_effect() -> None:
    shop = Shop()
    run = start(build(shop))
    waiting = dispatch(run, "refund_issue", REFUND, "c1")
    assert waiting["status"] == "needs_approval" and not shop.refunds
    assert resume(run, waiting["action_id"])["status"] == "needs_approval"
    approve(run)
    assert resume(run, waiting["action_id"])["status"] == "done"
    assert dispatch(run, "refund_issue", REFUND, "c1")["code"] == "duplicate"
    assert [r.amount for r in shop.refunds.values()] == [Decimal("25")]


def test_a_model_may_do_other_things_while_it_waits() -> None:
    run = start(build())
    dispatch(run, "refund_issue", REFUND, "c1")
    assert dispatch(run, "order_read", ORDER, "c2")["status"] == "done"
    assert run.pending is None


def test_call_ids_that_start_again_in_the_next_conversation_do_not_collide() -> None:
    platform = Platform.build(build())
    for _ in range(2):
        run = platform.begin(
            principal=staff("agent-1", "care_agent"),
            workload=WorkloadIdentity("test", "1", "test"),
            purpose="customer_service",
            subject="CUS-1001",
        )
        assert dispatch(run, "refund_issue", REFUND, "call_0")["status"] == "needs_approval"
    assert len(platform.approvals.pending(reader=staff("ops", "operator"))) == 2


def test_the_same_call_id_for_something_else_is_refused() -> None:
    run = start(build())
    dispatch(run, "refund_issue", REFUND, "c1")
    result = dispatch(run, "refund_issue", REFUND | {"amount": "26"}, "c1")
    assert (result["status"], result["code"]) == ("refused", "invalid_request")


def test_a_denied_action_is_refused() -> None:
    shop = Shop()
    run = start(build(shop))
    waiting = dispatch(run, "refund_issue", REFUND, "c1")
    approve(run, DecisionOutcome.DENIED)
    assert resume(run, waiting["action_id"])["status"] == "refused"
    assert not shop.refunds


def test_resume_is_only_for_this_run_s_own_actions() -> None:
    shop = Shop()
    run = start(build(shop))
    waiting = dispatch(run, "refund_issue", REFUND, "c1")
    approve(run)
    other = run.platform.begin(
        principal=staff("agent-2", "care_agent"),
        workload=WorkloadIdentity("test", "1", "test"),
        purpose="customer_service",
    )
    assert resume(other, waiting["action_id"]) == resume(other, "act_invented")
    assert resume(other, waiting["action_id"])["status"] == "refused" and not shop.refunds


def test_losing_a_race_to_another_process_is_not_reported_as_nothing_happened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shop = Shop()
    run = start(build(shop))
    waiting = dispatch(run, "refund_issue", REFUND, "c1")
    approve(run)
    store = run.platform.store
    begin = store.begin_action

    def after_the_other(action_id: str, **rest: Any) -> Any:
        monkeypatch.setattr(store, "begin_action", begin)
        assert resume(run, action_id)["status"] == "done"
        return begin(action_id, **rest)

    monkeypatch.setattr(store, "begin_action", after_the_other)
    result = resume(run, waiting["action_id"])
    assert len(shop.refunds) == 1
    assert (result["status"], result["code"]) == ("done", "duplicate"), result
    record = store.action(waiting["action_id"])
    assert record.status is ActionStatus.SUCCEEDED, "the loser must not close the winner's action"
    assert run.platform.why(record.intent.action_id, reader=staff("ops", "operator"), reason="test")


def test_a_side_effect_without_a_call_id_is_refused() -> None:
    run = start(build())
    assert dispatch(run, "refund_issue", REFUND, "")["code"] == "invalid_request"
    assert not run.platform.store.actions()


@pytest.mark.parametrize(
    "arguments",
    [
        ["a", "list"],
        "text",
        None,
        {"order_id": "\ud800"},
        {1: "x"},
        {"order_id": float("nan")},
        {"order_id": object()},
        ORDER | {"principal": "root"},
        ORDER | {"order_id": {"$ne": None}},
        {},
    ],
)
def test_malformed_arguments_get_an_answer_and_never_an_exception(arguments: Any) -> None:
    result = dispatch(start(build()), "order_read", arguments, "c1")
    assert (result["status"], result["code"]) == ("refused", "invalid_request")
    assert "root" not in json.dumps(result)


def test_nesting_without_end_is_refused() -> None:
    deep: Any = "x"
    for _ in range(100_000):
        deep = [deep]
    result = dispatch(start(build()), "order_read", {"order_id": deep}, "c1")
    assert result["code"] == "invalid_request"


def test_an_unknown_outcome_says_do_not_repeat() -> None:
    def times_out(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        raise TimeoutError("10.0.0.7 did not answer for Robin Vale")

    run = start(with_handler(Shop(), times_out))
    waiting = dispatch(run, "refund_issue", REFUND, "c1")
    approve(run)
    result = resume(run, waiting["action_id"])
    assert (result["status"], result["code"]) == ("refused", "outcome_unknown")
    assert "Robin" not in json.dumps(result) and "10.0.0.7" not in json.dumps(result)


def test_a_handler_that_did_nothing_says_so_without_its_message() -> None:
    def declines(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        raise NotExecuted("account of Robin Vale is frozen")

    run = start(with_handler(Shop(), declines))
    waiting = dispatch(run, "refund_issue", REFUND, "c1")
    approve(run)
    result = resume(run, waiting["action_id"])
    assert result["code"] == "unavailable" and "Nothing has happened" in result["next"]
    assert "frozen" not in json.dumps(result)


def test_a_store_that_fails_after_the_effect_is_not_reported_as_nothing_happened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shop = Shop()
    run = start(build(shop))
    waiting = dispatch(run, "refund_issue", REFUND, "c1")
    approve(run)
    store = run.platform.store
    move = store.move_action

    def fails(action_id: str, *, expected: ActionStatus, **rest: Any) -> Any:
        if expected is ActionStatus.STARTED:
            raise StoreUnavailable("disk full")
        return move(action_id, expected=expected, **rest)

    monkeypatch.setattr(store, "move_action", fails)
    result = resume(run, waiting["action_id"])
    assert shop.refunds  # it did happen
    assert result["code"] == "outcome_unknown"


def test_a_used_up_budget_is_a_limit() -> None:
    run = start(build(), budget=replace(RunBudget(), max_tool_calls=1))
    assert dispatch(run, "order_read", ORDER, "c1")["status"] == "done"
    assert dispatch(run, "order_read", ORDER, "c2")["code"] == "limit_reached"
    before = len(run.platform.store.events())
    for number in range(5):
        assert dispatch(run, "no_such", {}, f"n{number}")["code"] == "limit_reached"
    assert len(run.platform.store.events()) == before  # and cannot fill the store


def test_results_are_plain_json() -> None:
    result = dispatch(start(build()), "order_read", ORDER, "c1")
    assert json.loads(json.dumps(result)) == result
    assert result["output"]["paid"] == "40"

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
READ_ONLY = frozenset({"order.read"})
REFUND_ONLY = frozenset({"refund.issue"})


def start(spec: AppSpec, **options: Any) -> AgentRun:
    options.setdefault("capabilities", REFUND_ONLY)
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
    run = start(build(), capabilities=READ_ONLY)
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
    run = start(build(), capabilities=READ_ONLY | REFUND_ONLY)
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
            capabilities=REFUND_ONLY,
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
        capabilities=REFUND_ONLY,
        subject="CUS-1001",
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
    store: Any = run.platform._store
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
    result = dispatch(start(build(), capabilities=READ_ONLY), "order_read", arguments, "c1")
    assert (result["status"], result["code"]) == ("refused", "invalid_request")
    assert "root" not in json.dumps(result)


def test_nesting_without_end_is_refused() -> None:
    deep: Any = "x"
    for _ in range(100_000):
        deep = [deep]
    run = start(build(), capabilities=READ_ONLY)
    result = dispatch(run, "order_read", {"order_id": deep}, "c1")
    assert result["code"] == "invalid_request"


def test_an_unknown_outcome_says_do_not_repeat() -> None:
    shop = Shop()

    def times_out(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        assert intent.idempotency_key and intent.resource and intent.amount
        assert shop.refund(intent.idempotency_key, intent.resource, intent.amount)
        raise TimeoutError("10.0.0.7 did not answer for Robin Vale")

    run = start(with_handler(shop, times_out))
    waiting = dispatch(run, "refund_issue", REFUND, "c1")
    approve(run)
    result = resume(run, waiting["action_id"])
    assert (result["status"], result["code"]) == ("unknown", "outcome_unknown")
    assert "Robin" not in json.dumps(result) and "10.0.0.7" not in json.dumps(result)
    assert "Do not call" in result["next"]
    assert run.platform.guard.reconcile(result["action_id"]).verified
    assert len(shop.refunds) == 1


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
    store: Any = run.platform._store
    move = store.move_action

    def fails(action_id: str, **rest: Any) -> Any:
        if store.action(action_id).status is ActionStatus.STARTED:
            raise StoreUnavailable("disk full")
        return move(action_id, **rest)

    monkeypatch.setattr(store, "move_action", fails)
    result = resume(run, waiting["action_id"])
    assert shop.refunds  # it did happen
    assert result["code"] == "outcome_unknown" and result["status"] == "unknown"


def test_a_used_up_budget_is_a_limit() -> None:
    run = start(build(), capabilities=READ_ONLY, budget=replace(RunBudget(), max_tool_calls=1))
    assert dispatch(run, "order_read", ORDER, "c1")["status"] == "done"
    assert dispatch(run, "order_read", ORDER, "c2")["code"] == "limit_reached"
    before = len(run.platform.store.events())
    for number in range(5):
        assert dispatch(run, "no_such", {}, f"n{number}")["code"] == "limit_reached"
    assert len(run.platform.store.events()) == before  # and cannot fill the store


def test_results_are_plain_json() -> None:
    result = dispatch(start(build(), capabilities=READ_ONLY), "order_read", ORDER, "c1")
    assert json.loads(json.dumps(result)) == result
    assert result["output"]["paid"] == "40"


def test_number_schema() -> None:
    from test_registry_touches import write

    count = ArgumentSpec("count", ArgumentType.INTEGER, "Count", minimum=1, maximum=3)
    dose = ArgumentSpec("dose", ArgumentType.DECIMAL, "Dose", minimum=0, maximum=Decimal("1.25"))
    tool, = export_tools([write(arguments=(count, dose))])
    props = tool.schema["properties"]
    assert (props["count"]["minimum"], props["count"]["maximum"]) == (1, 3)
    assert "minimum=0 maximum=1.25" in props["dose"]["description"]
    json.dumps(tool.schema)


def test_independent_approvals_in_one_session(desk: Any) -> None:
    from guard_kit import REFUND as deposit

    run = desk.run()
    one = dispatch(run, "refund_deposit", deposit, "one")
    two = dispatch(run, "refund_deposit", dict(deposit, amount="5"), "two")
    assert one["status"] == two["status"] == "needs_approval"
    assert one["action_id"] != two["action_id"]
    desk.vote(desk.store.action(one["action_id"]).approval_id, outcome=DecisionOutcome.DENIED)
    assert desk.status(one["action_id"]) is ActionStatus.DENIED
    assert desk.status(two["action_id"]) is ActionStatus.WAITING
    desk.vote(desk.store.action(two["action_id"]).approval_id)
    assert resume(run, two["action_id"])["status"] == "done"


def test_amount_ceiling() -> None:
    amount = export_tools(build().capabilities)[1].schema["properties"]["amount"]
    assert "maximum=100" in amount["description"]


def test_unknown_receipt(desk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.contracts.action import ResultClass
    from guard_kit import LEND

    run = desk.run()
    receipt = replace(run.act("lend_tool", LEND, key="one"),
                      result_class=ResultClass.UNKNOWN, verified=None)
    monkeypatch.setattr(AgentRun, "act", lambda *a, **kw: receipt)
    reply = dispatch(run, "lend_tool", LEND, "loan")
    assert reply["status"] == "unknown" and reply["code"] == "outcome_unknown"
    assert "Do not call" in reply["next"] and "output" not in reply


def test_lost_store() -> None:
    shop = Shop()
    run = start(build(shop))
    action = dispatch(run, "refund_issue", REFUND, "c1")["action_id"]
    approve(run)
    assert resume(run, action)["status"] == "done"
    assert dispatch(run, "refund_issue", REFUND, "c1")["code"] == "duplicate"
    run.platform.close()
    for result in (resume(run, action), dispatch(run, "refund_issue", REFUND, "c1")):
        assert result["status"] == "unknown"
        assert "Do not call" in result["next"]
    assert len(shop.refunds) == 1


def test_visible_name() -> None:
    from causeway.adapters.mcp import McpServer
    from causeway.adapters.session import Session
    from test_adapters_mcp import META

    spec = build()
    read, write = spec.capabilities
    retired = replace(write, id="order_read", risk_tier=RiskTier.R5_PROHIBITED, handler=None)
    run = start(replace(spec, capabilities=(read, write, retired)),
                capabilities=frozenset({read.id, retired.id}))
    (tool,) = export_tools([read, retired])
    assert dispatch(run, tool.name, ORDER, "call")["status"] == "done"
    assert dispatch(run, read.id, ORDER, "call2")["status"] == "done"
    held = run.delegation.body
    server = McpServer(run.platform, Session(held.principal, held.workload, held.purpose,
                       capabilities=held.capabilities, subject="CUS-1001"))
    params = {"name": tool.name, "arguments": ORDER, "_meta": META}
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    reply = server.answer(json.dumps(message).encode())
    assert reply and reply["result"]["structuredContent"]["status"] == "done"


def test_withheld_hint() -> None:
    from causeway.registry.capability import OutputSpec

    spec = build()
    read, write = spec.capabilities
    read = replace(read, outputs=(OutputSpec("name", "secret"), *read.outputs[1:]),
                   labels=read.labels | {"secret"})
    (tool,) = export_tools([read])
    run = start(replace(spec, capabilities=(read, write)), capabilities=READ_ONLY)
    reply = dispatch(run, tool.name, ORDER, "read")
    assert reply["output"]["name"] == "[withheld]"
    assert reply["output"]["email"].startswith("[PERSONAL:")
    assert "[withheld]" in tool.description and "token" in tool.description


@pytest.mark.parametrize("at", ["guard", "audit"])
def test_outage_during_repeat(monkeypatch: pytest.MonkeyPatch, at: str) -> None:
    shop = Shop()
    run = start(build(shop))
    action = dispatch(run, "refund_issue", REFUND, "c1")["action_id"]
    approve(run)
    assert resume(run, action)["status"] == "done"
    store = run.platform._store
    read, append = store.action, store.append
    calls = 0

    def lookup(key):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise StoreUnavailable("busy")
        return read(key)

    def record(event, **kwargs):
        if event.event_type == events.ACTION_DUPLICATE:
            raise StoreUnavailable("busy")
        return append(event, **kwargs)

    if at == "guard":
        monkeypatch.setattr(store, "action", lookup)
        result = resume(run, action)
    else:
        monkeypatch.setattr(store, "append", record)
        result = dispatch(run, "refund_issue", REFUND, "c1")
    if at == "guard":
        assert result["status"] == "unknown" and "Do not call" in result["next"]
    else:
        assert result["status"] == "done" and result["action_id"] == action
        assert result["code"] == PublicCode.DUPLICATE.value
    assert read(action).status is ActionStatus.SUCCEEDED and len(shop.refunds) == 1


def test_long_neighbour() -> None:
    spec = build()
    read, write = spec.capabilities
    other = replace(read, id="long." + "r" * 65)
    run = start(replace(spec, capabilities=(read, write, other)),
                capabilities=frozenset({read.id, other.id}))
    assert dispatch(run, "order_read", ORDER, "one")["status"] == "done"
    with pytest.raises(ConfigurationError, match="cannot be a tool name"):
        export_tools([read, other])


def test_stale_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.errors import PolicyDenied

    run = start(build(Shop()))
    action = dispatch(run, "refund_issue", REFUND, "c1")["action_id"]
    approve(run)
    assert resume(run, action)["status"] == "done"

    def deny(*args: Any, **kwargs: Any) -> None:
        refusal = PolicyDenied("policy changed", reason_code="stale_code")
        refusal.action_id = action
        refusal.disclosed = True
        raise refusal

    monkeypatch.setattr(AgentRun, "act", deny)
    result = dispatch(run, "refund_issue", REFUND, "c1")
    assert "Nothing" not in result["next"] and "new key" not in result["next"]

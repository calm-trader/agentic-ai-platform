"""Asking again: what counts as the same request, and what the answer gives away.

From the third attack. The other half of each finding is here too: what an honest client
that repeats itself must still get.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from causeway.adapters.mcp import CALL_KEY, CURRENT, McpServer
from causeway.adapters.session import Session
from causeway.contracts.action import ActionIntent, CredentialGrant, ResultClass
from causeway.contracts.delegation import Constraints
from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.policy import Obligation
from causeway.contracts.risk import RiskTier, Touches
from causeway.contracts.store import ActionStatus
from causeway.errors import ApprovalRequired, BudgetExhausted, ContractViolation, PolicyDenied
from causeway.evidence import hidden_values_written
from causeway.policy.pack import Rule, RuleEffect
from causeway.registry.capability import (
    OPEN,
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
    OutputSpec,
    Text,
)
from causeway.runtime.budgets import RunBudget
from causeway.runtime.workflow import RunStatus, Step, StepOutcome, Workflow, WorkflowRunner
from causeway.stores import MemoryStore, SqliteStore, _redact
from guard_kit import (
    AUDITOR,
    AUTHORITY,
    CLERK,
    LEND,
    MEMBER,
    READ,
    REFUND,
    SECOND_LEAD,
    TOOL,
    WORKLOAD,
    Desk,
    fields_only,
    raising,
)
from store_helpers import checkpoint as run_checkpoint

NAME, EMAIL = "Wilhelmina Ostrander", "wil@example.org"
"""What ``read_member`` holds and the agent only ever sees as tokens."""

PERSONAL = frozenset({"personal"})
BACK = {"member_id": "M-1001", "tool_id": "T-042"}


class Client:
    """One MCP client and its server, in this process."""

    def __init__(self, desk: Desk, **session: Any) -> None:
        about: dict[str, Any] = {
            "principal": CLERK,
            "workload": WORKLOAD,
            "purpose": "lending",
            "subject": "M-1001",
            "id": "s1",
            "capabilities": desk.platform.registry.ids(),
            **session,
        }
        self.server = McpServer(desk.platform, Session(**about))

    def call(self, name: str, arguments: Any, key: str | None = None) -> dict[str, Any]:
        meta: dict[str, Any] = {
            "io.modelcontextprotocol/protocolVersion": CURRENT,
            "io.modelcontextprotocol/clientCapabilities": {},
        }
        if key is not None:
            meta[CALL_KEY] = key
        params = {"name": name, "arguments": arguments, "_meta": meta}
        line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})
        answer = self.server.answer(line.encode())
        assert answer is not None
        if "error" in answer:
            return dict(answer["error"])
        found: dict[str, Any] = answer["result"]["structuredContent"]
        return found


@pytest.mark.parametrize("key", ["", None, "one"])
def test_client_call_key(desk: Desk, key: str | None) -> None:
    answer = Client(desk).call("lend_tool", LEND, key)
    if key == "":
        assert answer == {"code": -32602,
                          "message": "causeway/call-key must be a string of 1 to 200 characters"}
        assert not desk.library.landed
    else:
        assert answer["status"] == "done"
        assert desk.library.did("lend_tool") == 1


def takes_labels(item: Capability) -> Capability:
    """``lend_tool``, whose remark may hold a member's data."""
    return replace(
        item,
        arguments=tuple(
            replace(spec, accepts_labels=PERSONAL) if spec.name == "remark" else spec
            for spec in item.arguments
        ),
        limits=(),
    )


# -- 1. a used key does not tell a right guess from a wrong one -------------------


@pytest.mark.parametrize("first", ["token", "guess"])
def test_a_guess_under_a_used_key_is_always_another_request(first: str) -> None:
    desk = Desk(MemoryStore(), change=fields_only("lend_tool", takes_labels))
    run = desk.run()
    token = run.act("read_member", READ).output["name"]
    answers = set()
    for number, guess in enumerate(("Jane Doe", "Wilhelmina Smith", NAME)):
        words = [f"for {token}", f"for {guess}"]
        if first == "guess":
            words.reverse()
        run.act("lend_tool", {**LEND, "remark": words[0]}, key=f"k{number}")
        repeat = {**LEND, "remark": words[1]}
        why = desk.refused(lambda r=repeat, n=number: run.act("lend_tool", r, key=f"k{n}"))
        answers.add(why)
    assert answers == {"idempotency_key_conflict"}
    assert desk.library.did("lend_tool") == 3


def test_a_repeat_with_a_token_is_a_duplicate_however_it_is_spelled() -> None:
    desk = Desk(MemoryStore(), change=fields_only("lend_tool", takes_labels))
    run = desk.run()
    token = run.act("read_member", READ).output["name"]
    done = run.act("lend_tool", {**LEND, "remark": f"for {token}"}, key="k")
    padded = {**LEND, "remark": f" for {token} ", "tool_id": " T-042"}
    assert desk.refused(lambda: run.act("lend_tool", padded, key="k")) == "validation_failed"
    again = run.act("lend_tool", {**LEND, "remark": f" for {token} "}, key="k")
    assert again == replace(done, result_class=ResultClass.DUPLICATE)
    other = {**LEND, "remark": f"to {token}"}
    assert desk.refused(lambda: run.act("lend_tool", other, key="k")) == "idempotency_key_conflict"


def test_forty_and_forty_point_zero_are_one_request(desk: Desk) -> None:
    run, pause = desk.approved()
    for amount in ("40", "40.0", Decimal("40.00")):
        receipt = run.act("refund_deposit", {**REFUND, "amount": amount}, key="k-1")
        assert receipt.action_id == pause.action_id
    assert desk.library.did("refund_deposit") == 1


def test_a_repeat_from_another_run_or_process_brings_its_own_token(
    tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    """A token differs from run to run. What it stands for does not."""
    change = fields_only("lend_tool", takes_labels)
    desk = Desk(open_store(tmp_path / "s.db"), change=change)
    tokens = []
    for turn in range(3):
        if turn == 2:
            desk = Desk(open_store(tmp_path / "s.db"), library=desk.library, change=change)
        run = desk.run()
        tokens.append(run.act("read_member", READ).output["name"])
        receipt = run.act("lend_tool", {**LEND, "remark": f"for {tokens[-1]}"}, key="visit-7")
        assert (receipt.result_class is ResultClass.DUPLICATE) == (turn > 0)
    assert len(set(tokens)) == 3 and desk.library.did("lend_tool") == 1


@pytest.mark.parametrize("key", [None, "toolu_1"])
def test_a_client_that_asks_again_after_a_restart_gets_its_answer(
    tmp_path: Path, key: str | None, open_store: Callable[[Path], SqliteStore]
) -> None:
    """The session keeps its run, so once the record was read again the token is the same."""
    change = fields_only("lend_tool", takes_labels)
    library, answers = Desk(MemoryStore()).library, []
    for _ in range(2):
        client = Client(Desk(open_store(tmp_path / "s.db"), library=library, change=change))
        token = client.call("read_member", READ)["output"]["name"]
        answers.append(client.call("lend_tool", {**LEND, "remark": f"for {token}"}, key))
    first, again = answers
    assert first["status"] == "done" and again["code"] == "duplicate"
    assert (again["action_id"], again["output"]) == (first["action_id"], first["output"])
    assert library.did("lend_tool") == 1


def test_the_agents_own_words_as_a_token_do_not_stand_for_the_hidden_value() -> None:
    """Or an agent could have its guess turned into a token, and compare that."""
    desk = Desk(MemoryStore(), change=fields_only("lend_tool", takes_labels))
    run = desk.run()
    token = run.act("read_member", READ).output["email"]
    vault = desk.guard.vault(run.run_id)
    codes = set()
    for number, guess in enumerate(("bob@example.org", EMAIL)):
        own = vault.view({"n": guess}, {}, written=lambda _: True).data["n"]
        assert own.startswith("[PERSONAL:") and own != token
        run.act("lend_tool", {**LEND, "remark": token}, key=f"k{number}")
        repeat = {**LEND, "remark": own}
        codes.add(desk.refused(lambda r=repeat, n=number: run.act("lend_tool", r, key=f"k{n}")))
    assert codes == {"idempotency_key_conflict"}


def test_disposal_takes_the_agents_words_too() -> None:
    desk = Desk(MemoryStore(), change=fields_only("lend_tool", takes_labels))
    receipt = desk.run().act("lend_tool", {**LEND, "remark": "for my aunt"}, key="k")
    record = desk.store.action(receipt.action_id)
    assert record.written["remark"] == "for my aunt" and record.request_tag
    blank = _redact.action(record, action_digest=record.intent.digest)
    assert not blank.written and blank.request_tag == record.request_tag


# -- 1b. a handler that repeats the agent's words ---------------------------------


def echoing(say: Callable[[Mapping[str, Any]], Any]) -> Callable[[Capability], Capability]:
    def handler(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        return CapabilityResult({"said": say(intent.arguments)})

    return fields_only(
        "lend_tool",
        lambda item: replace(
            takes_labels(item), handler=handler, outputs=(OutputSpec("said", OPEN),)
        ),
    )


ECHOES: dict[str, Callable[[Mapping[str, Any]], Any]] = {
    "as it is": lambda a: a["remark"],
    "in a sentence": lambda a: f"Noted: {a['remark']} (7 days)",
    "in capitals": lambda a: a["remark"].upper(),
    "cut short": lambda a: a["remark"][:24] + "...",
    "in a list": lambda a: ["noted", a["remark"]],
}


@pytest.mark.parametrize("waits", [False, True], ids=["at once", "after approval"])
@pytest.mark.parametrize("how", ECHOES)
def test_an_echo_does_not_turn_a_right_guess_into_a_token(how: str, waits: bool) -> None:
    ask = Rule(
        "lead-agrees",
        RuleEffect.REQUIRE,
        capabilities=frozenset({"lend_tool"}),
        obligations=frozenset({Obligation.REQUIRE_HUMAN_APPROVAL}),
    )
    desk = Desk(MemoryStore(), rules=(ask,) if waits else (), change=echoing(ECHOES[how]))
    run = desk.run()
    run.act("read_member", READ)
    # Twice, because the first answer must not teach the vault that the value was shown.
    for number, guess in enumerate(("Wilhelmina Fitzgerald", NAME, NAME)):
        arguments = {**LEND, "remark": guess + ", as agreed"}
        if waits:
            desk.approved("lend_tool", arguments, run=run, key=f"k{number}")
        said = run.act("lend_tool", arguments, key=f"k{number}").output["said"]
        assert said == ECHOES[how](arguments)
    assert desk.store.add_run_labels(run.run_id, frozenset()) == frozenset()
    (row,) = hidden_values_written(desk.store)
    assert row.times == 2


def test_an_echoed_shape_gets_a_token_that_matches_no_other() -> None:
    desk = Desk(MemoryStore(), change=echoing(ECHOES["as it is"]))
    run = desk.run()
    token = run.act("read_member", READ).output["email"]
    for number, guess in enumerate(("bob@example.org", EMAIL)):
        said = run.act("lend_tool", {**LEND, "remark": guess}, key=f"k{number}").output["said"]
        assert said.startswith("[PERSONAL:") and said != token


def test_what_the_agent_did_not_type_is_still_masked_in_an_echo() -> None:
    """The real value behind a token, a value from the record, and a guess next to both."""
    desk = Desk(MemoryStore(), change=echoing(lambda a: f"{a['remark']} / {EMAIL} / {NAME}"))
    run = desk.run()
    seen = run.act("read_member", READ).output
    said = {}
    for number, guess in enumerate(("Jane Fitzgerald", NAME, "Wilhelmina")):
        remark = f"{seen['name']} or maybe {guess}"
        said[guess] = run.act("lend_tool", {**LEND, "remark": remark}, key=f"k{number}").output
        assert said[guess]["said"] == f"{remark} / {seen['email']} / {seen['name']}"


# -- 2. the key an MCP call gets ---------------------------------------------------


def payments(item: Capability) -> Capability:
    return replace(
        item,
        arguments=(
            MEMBER,
            ArgumentSpec("amount", ArgumentType.DECIMAL, "Amount"),
            ArgumentSpec(
                "email",
                ArgumentType.STRING,
                "Address on file",
                holds_address=True,
                pattern=r"[\w.-]{1,50}@[\w.-]{1,50}",
                accepts_labels=PERSONAL,
            ),
        ),
        touches=Touches.MONEY, irreversible=True, compensation_capability=None,
        risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
        bindings=ArgumentBindings(subject="member_id", resource="member_id",
                                  amount="amount", fixed_currency="EUR"),
        limits=(Limit(LimitScope.RESOURCE, timedelta(days=365), max_amount=Decimal(100)),),
    )


def test_an_amount_next_to_a_token_is_one_payment_in_every_spelling() -> None:
    desk = Desk(MemoryStore(), change=fields_only("lend_tool", payments))
    client = Client(desk)
    token = client.call("read_member", READ)["output"]["email"]
    codes = []
    for amount in ("40", "40.00", "40.0", "41"):
        args = {**READ, "amount": amount, "email": token}
        reply = client.call("lend_tool", args)
        if amount in {"40", "41"}:
            assert reply["status"] == "needs_approval"
            if amount == "40":
                approve_all(desk)
            else:
                # The first approval also covered an address write.
                desk.vote(desk.queue()[0].approval_id, SECOND_LEAD)
            reply = client.call("lend_tool", args)
        codes.append(reply.get("code"))
    assert codes == [None, "duplicate", "duplicate", None]
    assert desk.library.did("lend_tool") == 2


def test_a_validator_is_not_asked_about_a_token() -> None:
    when = ArgumentSpec(
        "when", ArgumentType.STRING, "Day", pattern=r"\d{4}-\d{2}-\d{2}", accepts_labels=PERSONAL
    )
    asked = []

    def is_a_day(arguments: Mapping[str, Any]) -> None:
        asked.append(arguments["when"])
        date.fromisoformat(arguments["when"])

    def change(item: Capability) -> Capability:
        if item.id == "read_member":
            def read(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
                return CapabilityResult(
                    {"name": "2026-05-06"}, subject="M-1001", tenant=CLERK.tenant
                )

            return replace(item, handler=read)
        if item.id == "lend_tool":
            return replace(item, arguments=(MEMBER, TOOL, when), semantic_validators=(is_a_day,))
        return item

    desk = Desk(MemoryStore(), change=change)
    client = Client(desk)
    token = client.call("read_member", READ)["output"]["name"]
    for tool in ("T-001", "T-002"):
        told = client.call("lend_tool", {**READ, "tool_id": tool, "when": token})
        assert told["status"] == "done"
    assert desk.library.did("lend_tool") == 2
    assert set(asked) == {"2026-05-06"}


# -- 3. a read that needs a person ------------------------------------------------


READS_WAIT = Rule(
    "lead-agrees-to-reads",
    RuleEffect.REQUIRE,
    capabilities=frozenset({"read_member"}),
    obligations=frozenset({Obligation.REQUIRE_HUMAN_APPROVAL}),
)


@pytest.fixture
def reading() -> Desk:
    return Desk(MemoryStore(), rules=(READS_WAIT,), change=lambda c: replace(c, approval=AUTHORITY))


def approve_all(desk: Desk, *, signed_in: datetime | None = None) -> None:
    for item in desk.queue():
        if not desk.store.approval(item.approval_id)[1]:
            desk.vote(item.approval_id, signed_in=signed_in)


def test_an_approved_read_finishes_over_mcp(reading: Desk) -> None:
    client = Client(reading)
    first = client.call("read_member", READ)
    early = client.call("read_member", READ)
    assert first["status"] == early["status"] == "needs_approval"
    assert first["action_id"] == early["action_id"]
    assert len(reading.store.actions(status=ActionStatus.WAITING)) == 1
    approve_all(reading)
    done = client.call("read_member", READ)
    assert (done["status"], done["action_id"]) == ("done", first["action_id"])
    # One yes is one read. The next one asks again, and is not answered from memory.
    assert client.call("read_member", READ)["status"] == "needs_approval"
    assert len(reading.library.grants) == 1


def test_an_approved_read_finishes_from_a_helper_in_a_workflow(reading: Desk) -> None:
    held = frozenset({"read_member"})

    def step(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        run.spawn(capabilities=held).act("read_member", READ)
        return StepOutcome.finish()

    steps = (Step("a", step, capabilities=held, terminal=True),)
    runner = WorkflowRunner(Workflow("w", "1", "a", steps))
    run = reading.run()
    assert runner.start(run).status is RunStatus.WAITING
    approve_all(reading)
    assert runner.resume(run).status is RunStatus.COMPLETED
    assert len(reading.library.grants) == 1


def test_an_approved_read_is_checked_again(reading: Desk) -> None:
    """Everything a resume checks, here by a switch that was pulled in the meantime."""
    client = Client(reading)
    first = client.call("read_member", READ)
    approve_all(reading)
    reading.store.set_switch("capability:read_member", off=True, by="ops", reason="test")
    assert client.call("read_member", READ)["code"] == "not_permitted"
    assert reading.status(first["action_id"]) is ActionStatus.WAITING
    assert reading.library.grants == []


def test_another_read_does_not_use_up_the_approval(reading: Desk) -> None:
    run = reading.run()
    with pytest.raises(ApprovalRequired) as pause:
        run.act("read_member", READ)
    approve_all(reading)
    narrow = run.spawn(
        capabilities=frozenset({"read_member"}),
        constraints=Constraints(max_risk_tier=RiskTier.R1_INTERNAL_READ),
    )
    others: tuple[Callable[[], object], ...] = (
        lambda: narrow.act("read_member", READ),
        lambda: reading.run().act("read_member", READ),
        lambda: run.spawn(capabilities=frozenset({"read_member"})).act(
            "read_member", {**READ, "fields": ["name"]}
        ),
    )
    for other in others:
        with pytest.raises(ApprovalRequired) as own:
            other()
        assert own.value.action_id != pause.value.action_id
    assert reading.library.grants == []


def test_a_waiting_read_does_not_confirm_a_guess() -> None:
    find = ArgumentSpec(
        "who", ArgumentType.STRING, "Name", accepts_labels=PERSONAL,
        text=Text.SEARCH_WORDS, max_length=100,
    )

    def change(item: Capability) -> Capability:
        if item.id != "change_address":
            return item
        return replace(
            item,
            risk_tier=RiskTier.R1_INTERNAL_READ,
            touches=Touches.NOTHING, irreversible=False, writes_facts=frozenset(),
            handler=lambda i, g: CapabilityResult(subject="M-1001", tenant=CLERK.tenant),
            arguments=(MEMBER, find),
            bindings=ArgumentBindings(subject="member_id"),
            compensation_capability=None,
        )

    rule = replace(READS_WAIT, capabilities=frozenset({"change_address"}))
    desk = Desk(MemoryStore(), rules=(rule,), change=change)
    client = Client(desk)
    token = client.call("read_member", READ)["output"]["name"]
    first = client.call("change_address", {**READ, "who": token})
    ids = [
        client.call("change_address", {**READ, "who": who})["action_id"]
        for who in ("Jo Doe", NAME)
    ]
    assert len({first["action_id"], *ids}) == 3


# -- 4. a new version of a capability ---------------------------------------------


def test_a_new_version_still_recognises_what_was_asked_before(
    tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    desk = Desk(open_store(tmp_path / "s.db"))
    client = Client(desk)
    done = client.call("lend_tool", LEND, "a")
    waiting = client.call("refund_deposit", REFUND, "b")
    approve_all(desk)
    desk.library.after = raising(TimeoutError())
    returns = Client(desk, id="returns")
    assert returns.call("take_back", BACK, "c")["code"] == "outcome_unknown"
    desk.library.after = lambda: None

    with pytest.warns(RuntimeWarning, match="take_back@1"):
        newer = Desk(
            open_store(tmp_path / "s.db"),
            library=desk.library,
            change=lambda item: replace(item, version="2"),
        )
    client = Client(newer)
    again = client.call("lend_tool", LEND, "a")
    assert (again["code"], again["action_id"]) == ("duplicate", done["action_id"])
    returns = Client(newer, id="returns")
    assert returns.call("take_back", BACK, "c")["code"] == "outcome_unknown"
    # What waited was approved for the old version. It goes stale, and can be asked anew.
    assert client.call("refund_deposit", REFUND, "b")["code"] == "not_permitted"
    assert newer.status(waiting["action_id"]) is ActionStatus.STALE
    assert newer.why(waiting["action_id"]) == "stale_version"
    fresh = client.call("refund_deposit", REFUND, "b")
    assert fresh["status"] == "needs_approval" and fresh["action_id"] != waiting["action_id"]
    assert [newer.library.did(n) for n in ("lend_tool", "take_back", "refund_deposit")] == [1, 1, 0]


# -- 5. a session whose run somebody ended ----------------------------------------


def test_a_call_after_the_end_is_refused_and_not_in_doubt(desk: Desk) -> None:
    client = Client(desk)
    assert client.call("lend_tool", LEND)["status"] == "done"
    desk.run(run_id=client.server.run_id).end(reason="stop")
    for name, arguments in (
        ("lend_tool", {**LEND, "days": 3}),
        ("read_member", READ),
        ("lend_tool", {**LEND, "remark": "\ud800"}),
    ):
        assert client.call(name, arguments)["code"] == "not_permitted"
    assert desk.library.did("lend_tool") == 1
    rejected = [
        desk.store.protected(event.protected_ref or "", reader=AUDITOR, reason="test")
        for event in desk.events("delegation.rejected")
    ]
    assert {detail["reason_code"] for detail in rejected[:2]} == {"run_ended"}


# -- 6. two servers on one session ------------------------------------------------


@pytest.mark.parametrize("ceilings", [(6, 6), (9, 6), (6, 9)])
def test_two_servers_share_one_budget(
    tmp_path: Path, ceilings: tuple[int, int], open_store: Callable[[Path], SqliteStore]
) -> None:
    clients = [
        Client(Desk(open_store(tmp_path / "s.db")), max_tool_calls=most) for most in ceilings
    ]
    done = [0, 0]

    def flood(which: int) -> None:
        for _ in range(8):
            done[which] += clients[which].call("read_member", READ)["status"] == "done"

    # The lower ceiling is on file as soon as its server has made one call.
    done[1] += clients[1].call("read_member", READ)["status"] == "done"
    threads = [threading.Thread(target=flood, args=(which,)) for which in (0, 1)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(done) == 6


def test_the_last_call_is_not_refused_for_a_later_one(desk: Desk) -> None:
    """Another server charges between the charge of this one and its answer."""
    one = desk.run(budget=RunBudget(max_tool_calls=1))
    one.keep_budget()
    raw = desk.store.load_run(f"{one.run_id}/tools")

    def charged_by_another() -> None:
        saved = desk.store.load_run(f"{one.run_id}/tools")
        assert saved is not None and saved["tool_calls"] == 1
        assert desk.store.swap_run(f"{one.run_id}/tools", {**saved, "tool_calls": 2}, was=saved)
        one.budget.snapshot()

    one.budget.keep = charged_by_another
    one.budget.charge_tool_call()
    assert raw is None or raw["tool_calls"] == 0
    one.budget.keep = None
    with pytest.raises(BudgetExhausted):
        one.budget.charge_tool_call()


def test_threads_of_one_run_do_not_lose_a_charge(desk: Desk) -> None:
    run = desk.run(budget=RunBudget(max_tool_calls=1000))
    run.keep_budget()

    def work() -> None:
        for _ in range(20):
            run.budget.charge_tool_call()

    threads = [threading.Thread(target=work) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    raw = desk.store.load_run(run.run_id)
    assert raw is not None and raw["budget"]["tool_calls"] == run.budget.tool_calls == 80


@pytest.mark.parametrize("kind", ["memory", "sqlite"])
def test_a_checkpoint_is_swapped_only_if_nobody_else_saved(
    kind: str, tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    store = MemoryStore() if kind == "memory" else open_store(tmp_path / "s.db")
    one, two = {"n": Decimal("1.0")}, {"n": 2}
    assert not store.swap_run("r", one, was=two)
    assert store.load_run("r") is None
    assert store.swap_run("r", one, was=None)
    assert not store.swap_run("r", two, was=None)
    assert store.load_run("r") == one
    run_checkpoint(store, "r", {**two}, "run.finished")
    with pytest.raises(ContractViolation, match="has ended"):
        store.swap_run("r", one, was=store.load_run("r"))
    stored = store.load_run("r")
    assert stored is not None and stored["status"] == "completed"


def test_a_charge_to_an_ended_run_says_that_it_ended(desk: Desk) -> None:
    run = desk.run()
    run.keep_budget()
    run.budget.charge_tool_call()
    desk.run(run_id=run.run_id).end()
    with pytest.raises(PolicyDenied) as refusal:
        run.act("lend_tool", LEND, key="k")
    assert refusal.value.reason_code == "run_ended"


def test_the_lower_ceiling_holds_before_the_first_call(
    tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    path = tmp_path / "s.db"
    higher = Client(Desk(open_store(path)), max_tool_calls=3)
    assert higher.call("read_member", READ)["status"] == "done"
    lower = Client(Desk(open_store(path)), max_tool_calls=2)
    assert higher.call("read_member", READ)["status"] == "done"
    assert higher.call("read_member", READ)["code"] == "limit_reached"
    assert lower.call("read_member", READ)["code"] == "limit_reached"


def test_a_repeat_after_restart_needs_no_live_token(
    tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    path = tmp_path / "session.db"
    desk = Desk(open_store(path))
    client = Client(desk)
    name = client.call("read_member", READ)["output"]["name"]
    args = {**READ, "address": f"c/o {name}, 4 Mill Lane"}
    first = client.call("change_address", args, "move")
    assert first["status"] == "needs_approval"
    second = Desk(open_store(path))
    approve_all(second)
    fresh = Client(second)
    changed = fresh.call("change_address", {**args, "address": "elsewhere"}, "move")
    assert changed["status"] == "refused"
    assert second.status(first["action_id"]) is ActionStatus.WAITING
    done = fresh.call("change_address", args, "move")
    assert done["status"] == "done" and done["action_id"] == first["action_id"]
    again = Client(Desk(open_store(path))).call("change_address", args, "move")
    assert again["code"] == "duplicate" and again["action_id"] == done["action_id"]
    assert second.library.did("change_address") == 1


def test_a_new_call_with_an_old_token_says_how_to_continue(desk: Desk) -> None:
    token = Client(desk).call("read_member", READ)["output"]["name"]
    fresh = Client(Desk(desk.store))
    refused = fresh.call("change_address", {**READ, "address": f"c/o {token}"})
    assert refused["code"] == "token_expired"
    assert "read the record again, then make the same call" in refused["next"].lower()
    assert desk.why(refused["action_id"]) == "token_expired"


def test_an_approval_outlives_the_session(desk: Desk) -> None:
    """Whoever approves may need longer than a sign-in lasts."""
    client = Client(desk)
    waiting = client.call("refund_deposit", REFUND)
    desk.wait(hours=2)
    assert "session has ended" in client.call("read_member", READ)["next"]
    assert desk.status(waiting["action_id"]) is ActionStatus.WAITING
    approve_all(desk, signed_in=desk.now)
    again = Client(desk, principal=replace(CLERK, authenticated_at=desk.now))
    assert again.call("refund_deposit", REFUND)["status"] == "done"
    desk.wait(hours=2)
    assert "session has ended" in again.call("read_member", READ)["next"]
    assert desk.store.load_run(again.server.run_id)["status"] == "completed"


def test_server_close_ends_the_session_once(desk: Desk) -> None:
    client = Client(desk)
    client.server.close()
    client.server.close()
    assert desk.store.load_run(client.server.run_id)["status"] == "completed"
    assert len(desk.events("run.finished")) == 1
    assert client.call("read_member", READ)["status"] == "refused"


def test_a_server_can_open_even_when_working_time_is_spent(desk: Desk) -> None:
    client = Client(desk)
    run = desk.run(run_id=client.server.run_id)
    run.budget.resume(now=desk.now)
    run.budget.pause(now=desk.now + timedelta(hours=1))
    restarted = Client(desk)
    assert restarted.call("read_member", READ)["code"] == "limit_reached"


def test_the_first_request_after_expiry_ends_the_session(desk: Desk) -> None:
    client = Client(desk)
    desk.wait(hours=1)
    client.server.answer(b'{"jsonrpc":"2.0","id":1,"method":"ping"}')
    assert desk.store.load_run(client.server.run_id)["status"] == "completed"


def test_a_landed_tool_reply_keeps_the_verdict(desk: Desk) -> None:
    from guard_kit import LEAD

    client = Client(desk)
    desk.library.after = raising(TimeoutError())
    first = client.call("lend_tool", LEND)
    assert first["code"] == "outcome_unknown"
    action = first["action_id"]
    desk.platform.approvals.settle(action_id=action, person=LEAD, happened=True, now=desk.now,
                                   reason="Checked the signed loan register")
    again = client.call("lend_tool", LEND)
    assert again["status"] == "done" and again["action_id"] == action
    assert again["verified"] is desk.store.action(action).receipt.verified
    assert "do not repeat" in again["next"].lower()
    assert desk.library.did("lend_tool") == 1


def rename(desk: Desk, **names: str) -> Any:
    from causeway.sdk import Platform

    def renamed(ids: frozenset[str]) -> frozenset[str]:
        return frozenset(names.get(n, n) for n in ids)

    spec = desk.platform.spec
    pack, = spec.domain_packs
    rules = tuple(replace(r, capabilities=renamed(r.capabilities)) for r in pack.rules)
    caps = []
    for cap in spec.capabilities:
        undo = cap.compensation_capability
        caps.append(replace(
            cap, id=names.get(cap.id, cap.id), formerly=(cap.id,) if cap.id in names else (),
            conflicts_with=renamed(cap.conflicts_with),
            compensation_capability=names.get(undo, undo) if undo else None,
        ))
    words = tuple(replace(w, about=names.get(w.about, w.about)) if w.about else w
                  for w in spec.statements)
    updated = replace(spec, capabilities=tuple(caps), statements=words,
                      domain_packs=(replace(pack, version=pack.version + ".1", rules=rules),))
    desk.platform = Platform.build(updated, store=desk.store, signer=desk.platform.signer,
                                   clock=lambda: desk.now)
    return desk.run(capabilities=desk.platform.registry.ids())


def test_renamed_payment(desk: Desk) -> None:
    from guard_kit import LEAD, MOVE, OTHER_CLERK

    _, move = desk.approved("change_address", MOVE, run=desk.run(OTHER_CLERK))
    desk.resume(move)
    run = rename(desk, change_address="register_address")
    same = desk.run(OTHER_CLERK, capabilities=desk.platform.registry.ids())
    assert desk.refused(lambda: same.act("refund_deposit", REFUND, key="a")) == (
        "separation_of_duties"
    )
    _, pause = desk.waiting(run=run)
    with pytest.raises(ContractViolation):
        desk.vote(pause.approval_id, LEAD)


def test_renamed_totals_and_keys(desk: Desk) -> None:
    for key in ("a", "b"):
        _, pause = desk.approved(key=key)
        desk.resume(pause)
    run = rename(desk, refund_deposit="repay")
    assert run.act("repay", REFUND, key="b").action_id == pause.action_id
    assert desk.refused(lambda: run.act("repay", REFUND, key="c")) == "limit_reached"
    _, rest = desk.approved("repay", dict(REFUND, amount="20"), run=run, key="d")
    assert desk.resume(rest).verified


def test_renamed_noes(desk: Desk) -> None:
    from guard_kit import LEAD
    from test_people import NO, refuse_refund

    for amount in ("30", "40"):
        refuse_refund(desk, desk.run(), amount, "Check the balance")
    run = rename(desk, refund_deposit="repay")
    _, pause = desk.waiting("repay", run=run)
    assert "2 earlier no" in str(desk.store.approval(pause.approval_id)[0].packet.facts)
    desk.vote(pause.approval_id, LEAD, NO)
    again = desk.run(capabilities=frozenset({"repay"}))
    assert desk.refused(lambda: again.act("repay", REFUND, key="last")) == "limit_reached"


def test_renamed_loan_and_return(store: Any) -> None:
    from test_speech import FIXED, office

    desk = office(replace(FIXED, about="lend_tool", text="You hold {resource}."), store=store)
    original = desk.run()
    loan = original.act("lend_tool", LEND, key="one")
    for key in ("two", "three"):
        original.act("lend_tool", LEND, key=key)
    reopened = desk.run(run_id=original.run_id)
    run = rename(desk, lend_tool="lend", take_back="give_back")
    assert run.say("hours", action=loan.action_id).text == "You hold T-042."
    assert desk.refused(lambda: run.act("lend", LEND, key="four")) == "limit_reached"
    run.act("give_back", BACK, key="return")
    assert desk.refused(lambda: run.say("hours", action=loan.action_id)) == "wrong_outcome"
    with pytest.raises(ContractViolation, match="run id: original details differ: reopen"):
        desk.run(run_id=original.run_id, capabilities=desk.platform.registry.ids())
    assert "Done, later undone" in original.report().text()
    assert "Done, later undone" in reopened.report().text()


def test_old_worker_cannot_repeat_a_renamed_payment(desk: Desk) -> None:
    old = desk.run()
    new = rename(desk, refund_deposit="repay")
    _, pause = desk.approved("repay", run=new)
    desk.resume(pause)
    assert desk.refused(lambda: old.act("refund_deposit", REFUND, key="k-1")) == "stale_code"
    assert new.act("repay", REFUND, key="k-1").action_id == pause.action_id
    assert len(desk.library.landed) == 1


def test_a_rename_keeps_the_original_lookup_key(desk: Desk) -> None:
    from test_guard_stuck import in_doubt

    action = in_doubt(desk)
    original = desk.store.action(action).intent
    rename(desk, lend_tool="lend")
    receipt = desk.guard.reconcile(action)
    assert receipt.verified and receipt.idempotency_key == original.idempotency_key
    assert receipt.capability == original.capability
    assert desk.library.did("lend_tool") == 1


def test_restoring_a_name_keeps_the_intervening_keys(desk: Desk) -> None:
    run = rename(desk, refund_deposit="repay")
    _, pause = desk.approved("repay", run=run)
    desk.resume(pause)
    back = rename(desk, repay="refund_deposit")
    assert back.act("refund_deposit", REFUND, key="k-1").action_id == pause.action_id
    assert len(desk.library.landed) == 1


def test_switch_holds_after_rename(desk: Desk) -> None:
    desk.platform.set_switch("capability:lend_tool", off=True, by="on-call", reason="repair")
    later = rename(desk, lend_tool="lend")
    assert desk.refused(lambda: later.act("lend", LEND, key="one")) == "kill_switch"


def test_a_read_keeps_no_undo_references(desk: Desk) -> None:
    result = desk.run().act("read_member", READ)
    assert result.output["email"]
    assert not desk.store.action(result.action_id).created_tags

"""Asking again: what counts as the same request, and what the answer gives away.

From the third attack. The other half of each finding is here too: what an honest client
that repeats itself must still get.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from causeway.adapters.mcp import CALL_KEY, CURRENT, McpServer
from causeway.adapters.session import Session
from causeway.contracts.action import ActionIntent, CredentialGrant, ResultClass
from causeway.contracts.delegation import Constraints
from causeway.contracts.policy import Obligation
from causeway.contracts.risk import RiskTier
from causeway.contracts.store import ActionStatus
from causeway.errors import ApprovalRequired, ContractViolation, PolicyDenied
from causeway.evidence import hidden_values_written
from causeway.policy.pack import Rule, RuleEffect
from causeway.registry.capability import (
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
    OutputSpec,
)
from causeway.runtime.budgets import RunBudget
from causeway.runtime.workflow import RunStatus, Step, StepOutcome, Workflow, WorkflowRunner
from causeway.stores import MemoryStore, SqliteStore, _redact
from guard_kit import (
    AUTHORITY,
    CLERK,
    LEND,
    MEMBER,
    READ,
    REFUND,
    TOOL,
    WORKLOAD,
    Desk,
    fields_only,
    raising,
)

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
            **session,
        }
        self.server = McpServer(desk.platform, Session(**about))

    def call(self, name: str, arguments: Any, key: str | None = None) -> dict[str, Any]:
        meta: dict[str, Any] = {
            "io.modelcontextprotocol/protocolVersion": CURRENT,
            "io.modelcontextprotocol/clientCapabilities": {},
        }
        if key:
            meta[CALL_KEY] = key
        params = {"name": name, "arguments": arguments, "_meta": meta}
        line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})
        answer = self.server.answer(line.encode())
        assert answer is not None
        found: dict[str, Any] = answer["result"]["structuredContent"]
        return found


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
    again = run.act(
        "lend_tool", {**LEND, "remark": f" for {token} ", "tool_id": " T-042"}, key="k"
    )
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
    assert not blank.written and not blank.request_tag


# -- 1b. a handler that repeats the agent's words ---------------------------------


def echoing(say: Callable[[Mapping[str, Any]], Any]) -> Callable[[Capability], Capability]:
    def handler(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        return CapabilityResult({"said": say(intent.arguments)})

    return fields_only(
        "lend_tool",
        lambda item: replace(takes_labels(item), handler=handler, outputs=(OutputSpec("said"),)),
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
                "Receipt to",
                pattern=r"[^@\s]+@[^@\s]+",
                accepts_labels=PERSONAL,
            ),
        ),
        bindings=ArgumentBindings(subject="member_id", amount="amount", fixed_currency="EUR"),
        limits=(),
    )


def test_an_amount_next_to_a_token_is_one_payment_in_every_spelling() -> None:
    desk = Desk(MemoryStore(), change=fields_only("lend_tool", payments))
    client = Client(desk)
    token = client.call("read_member", READ)["output"]["email"]
    codes = [
        client.call("lend_tool", {**READ, "amount": amount, "email": token}).get("code")
        for amount in ("40", "40.00", "40.0", "41")
    ]
    assert codes == [None, "duplicate", "duplicate", None]
    assert desk.library.did("lend_tool") == 2


def test_a_validator_is_not_asked_about_a_token() -> None:
    when = ArgumentSpec("when", ArgumentType.STRING, "Day", accepts_labels=PERSONAL)
    asked = []

    def is_a_day(arguments: Mapping[str, Any]) -> None:
        asked.append(arguments["when"])
        date.fromisoformat(arguments["when"])

    def change(item: Capability) -> Capability:
        if item.id == "read_member":
            return replace(item, handler=lambda i, g: CapabilityResult({"name": "2026-05-06"}))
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


def approve_all(desk: Desk) -> None:
    for item in desk.platform.approvals.pending():
        if not desk.store.approval(item.approval_id)[1]:
            desk.vote(item.approval_id)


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
    find = ArgumentSpec("who", ArgumentType.STRING, "Name", accepts_labels=PERSONAL)

    def change(item: Capability) -> Capability:
        if item.id != "take_back":
            return item
        return replace(
            item,
            risk_tier=RiskTier.R1_INTERNAL_READ,
            arguments=(MEMBER, find),
            bindings=ArgumentBindings(subject="member_id"),
            compensation_capability=None,
        )

    rule = replace(READS_WAIT, capabilities=frozenset({"take_back"}))
    desk = Desk(MemoryStore(), rules=(rule,), change=change)
    client = Client(desk)
    token = client.call("read_member", READ)["output"]["name"]
    first = client.call("take_back", {**READ, "who": token})
    ids = [client.call("take_back", {**READ, "who": who})["action_id"] for who in ("Jo Doe", NAME)]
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
    assert client.call("take_back", BACK, "c")["code"] == "outcome_unknown"
    desk.library.after = lambda: None

    newer = Desk(
        open_store(tmp_path / "s.db"),
        library=desk.library,
        change=lambda item: replace(item, version="2"),
    )
    client = Client(newer)
    again = client.call("lend_tool", LEND, "a")
    assert (again["code"], again["action_id"]) == ("duplicate", done["action_id"])
    assert client.call("take_back", BACK, "c")["code"] == "outcome_unknown"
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
        desk.store.protected(event.protected_ref or "", reader="auditor", reason="test")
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
    one, two = {"status": "running", "n": Decimal("1.0")}, {"status": "running", "n": 2}
    assert not store.swap_run("r", one, was=two)
    assert store.load_run("r") is None
    assert store.swap_run("r", one, was=None)
    assert not store.swap_run("r", two, was=None)
    assert store.load_run("r") == one
    assert store.swap_run("r", {**two, "status": "completed"}, was=store.load_run("r"))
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

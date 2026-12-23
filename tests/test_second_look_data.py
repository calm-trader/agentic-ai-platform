"""What the second look at f6a06ec found in masking, notes, searches, tools and commands.

Each test failed before its fix. Next to it is what an honest agent must still get.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Thread
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from apps.patient_access.app import PHYSICIAN
from apps.patient_access.app import WORKLOAD as CLINIC
from apps.patient_access.app import build as clinic
from tests.protect_support import NOW, envelope, vault
from tests.test_data_promises import NOTE, cleared_for
from tests.test_masking_attacks import PERSONAL, RECORD, echo_app, lend
from tests.test_memory_plane import plane, write

from causeway.adapters.mcp import McpServer
from causeway.adapters.session import Session, SessionRun
from causeway.adapters.tools import export_tools, tool_name
from causeway.cli.check import _prove
from causeway.cli.reading import StoreToCheck
from causeway.conformance import run_conformance
from causeway.contracts.evidence import EventDomain
from causeway.contracts.risk import RiskTier
from causeway.contracts.store import EventDraft
from causeway.errors import BudgetExhausted, ConfigurationError, PolicyDenied
from causeway.knowledge.memory import MemoryEntry, MemoryScope
from causeway.policy.diff import ChangeKind, diff, widens
from causeway.policy.pack import Rule, RuleEffect
from causeway.profiles import Coverage
from causeway.registry.capability import ArgumentBindings, ArgumentSpec, ArgumentType
from causeway.runtime.budgets import RunBudget
from causeway.sdk.platform import Platform
from causeway.stores import MemoryStore, SqliteStore
from causeway.templates.general.app import build, staff
from causeway.templates.government.facts import Agency
from guard_kit import READ, Desk
from policy_kit import guardrail

PREFERENCE = MemoryScope.USER_PREFERENCE


def said(field: str, value: Any, argument: str, say: Any) -> tuple[str, str, Any]:
    """The token of a hidden value, what comes back after it was sent, and what that is."""
    desk = Desk(MemoryStore(), change=echo_app(say, {**RECORD, field: value}))
    run = desk.run()
    token = run.act("read_member", READ).output[field]
    back = lend(run, "k", **{argument: token})
    assert isinstance(back, str)
    resolved, _ = desk.guard.vault(run.run_id).resolve_tree({"back": back})
    return token, back, resolved["back"]


# -- a token comes back only for its own value ------------------------------------


@pytest.mark.parametrize(
    ("hidden", "result", "real"),
    [
        ("-50", Decimal(50), "50"),
        ("50", Decimal(-50), "-50"),
        ("-500000", Decimal(500000), "500000"),
        ("-5200.50", "paid 5200.50", "paid 5200.50"),
        ("5200.50", "520050", "520050"),
        ("500000", "(500000)", "(500000)"),
        ("-50", "(50)", "(50)"),
        ("-50", "\u2212 50", "\u2212 50"),
    ],
)
def test_the_token_of_a_number_does_not_stand_for_another_one(
    hidden: str, result: Any, real: str
) -> None:
    token, back, resolved = said("balance", Decimal(hidden), "amount", lambda a: result)
    assert back != token
    assert str(resolved) == real
    assert "50" not in back  # still hidden, behind a token of its own


@pytest.mark.parametrize(
    ("hidden", "text"),
    [
        ("-50", "-50.00"),
        ("5200.50", "5200.5"),
        ("-5200.50", "-5,200.5"),
        ("50", "50.0"),
        ("-500000", "-500,000"),
    ],
)
def test_the_same_number_keeps_its_token(hidden: str, text: str) -> None:
    token, back, _ = said("balance", Decimal(hidden), "amount", lambda a: text)
    assert back == token


@pytest.mark.parametrize("ending", ["", "..."])
def test_a_shortened_value_is_not_the_token_of_the_whole(ending: str) -> None:
    token, back, resolved = said(
        "name", "Wilhelmina Ostrander", "remark", lambda a: a["remark"][:10] + ending
    )
    assert token not in back and "Wilhelmina" not in back
    assert resolved == "Wilhelmina" + ending


def test_a_sentence_cut_inside_a_token_does_not_give_the_whole_value() -> None:
    desk = Desk(MemoryStore(), change=echo_app(lambda a: a["remark"][:18]))
    run = desk.run()
    token = run.act("read_member", READ).output["name"]
    back = lend(run, "k", remark=f"Ask for {token}")
    assert token not in back and back.startswith("Ask for [")
    assert desk.guard.vault(run.run_id).resolve_tree({"a": back})[0]["a"] == "Ask for Wilhelmina"


def test_ab_is_not_the_token_of_ab_negative() -> None:
    token, back, resolved = said("blood_type", "AB-", "remark", lambda a: "type AB")
    assert token not in back and resolved == "type AB"


def test_a_shortened_guess_behind_a_token_is_not_confirmed() -> None:
    """The agent's own words keep a token apart, also when they come back cut or changed."""
    answers = []
    for number, guess in enumerate(("Wilhelmina Fitzgerald", RECORD["name"])):
        desk = Desk(MemoryStore(), change=echo_app(lambda a: a["remark"][:14]))
        run = desk.run()
        run.act("read_member", READ)
        box = desk.guard.vault(run.run_id)
        own = box.protect_all(guess, PERSONAL, written=True)
        back = lend(run, f"k{number}", remark=own)
        answers.append(back == box.protect_all(guess[:14], PERSONAL, written=True))
    assert answers == [True, True]


# -- a name that the code declares is not data -------------------------------------


@pytest.mark.parametrize("value", ["said", "SAID"])
def test_a_hidden_value_does_not_rename_an_output_field(value: str) -> None:
    desk = Desk(MemoryStore(), change=echo_app(lambda a: "fine", {**RECORD, "name": value}))
    run = desk.run()
    run.act("read_member", READ)
    assert lend(run, "k", remark="x") == "fine"


def test_a_hidden_value_called_query_does_not_stop_a_search() -> None:
    desk = Desk(MemoryStore(), change=echo_app(lambda a: "fine", {**RECORD, "name": "query"}))
    run = desk.run()
    run.act("read_member", READ)
    assert run.retrieve("ladder").chunks == ()


def test_a_name_that_is_data_is_still_hidden() -> None:
    box = vault()
    token = box.protect("Wilhelmina", "phi")
    table = {"Wilhelmina": 1, "beds": {"Wilhelmina": 2}}
    assert box.view(table, {}).data == {token: 1, "beds": {token: 2}}
    assert box.view(table, {}, fields={"beds"}).data == {token: 1, "beds": {token: 2}}


# -- searches and notes -----------------------------------------------------------


def test_a_search_that_the_budget_refuses_does_not_mark_the_run() -> None:
    platform = cleared_for(frozenset({"phi"}), knowledge=(NOTE,))
    run = platform.begin(
        principal=PHYSICIAN,
        workload=CLINIC,
        purpose="treatment",
        subject="PT-1001",
        budget=RunBudget(max_retrieved_chunks=0),
    )
    with pytest.raises(BudgetExhausted):
        run.retrieve("visit relapse", allowed_labels=frozenset({"phi"}))
    assert platform.store.add_run_labels(run.run_id, frozenset()) == frozenset()
    last = platform.store.events()[-1]
    assert (last.event_type, last.payload["returned"]) == ("retrieval.performed", 0)


def test_a_note_written_while_another_thread_cleans_up_is_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory, _ = plane()
    run = envelope()
    write(memory, run, PREFERENCE, key="old", ttl=timedelta(seconds=1))
    later, alive, threads = NOW + timedelta(seconds=5), MemoryEntry.is_live, list[Thread]()

    def slow(entry: MemoryEntry, now: datetime) -> bool:
        if not threads:
            threads.append(
                Thread(target=lambda: write(memory, run, PREFERENCE, key="b", now=later))
            )
            threads[0].start()
            threads[0].join(0.5)
        return alive(entry, now)

    monkeypatch.setattr(MemoryEntry, "is_live", slow)
    write(memory, run, PREFERENCE, key="a", now=later)
    threads[0].join(10)
    (notes,) = memory._entries.values()
    assert notes.keys() == {"a", "b"}


BERLIN = ZoneInfo("Europe/Berlin")
BEFORE_THE_CHANGE = datetime(2026, 10, 25, 2, 30, tzinfo=BERLIN)  # the clocks go back at 3
SPRING = datetime(2026, 3, 29, 1, 30, tzinfo=BERLIN)


@pytest.mark.parametrize("signed_in", [BEFORE_THE_CHANGE, SPRING])
def test_a_session_lasts_as_long_when_the_clocks_change(signed_in: datetime) -> None:
    now = [signed_in]
    session = Session(
        principal=replace(staff("agent-1", "care_agent"), authenticated_at=signed_in),
        workload=CLINIC,
        purpose="customer_service",
        subject="CUS-1001",
    )
    run = SessionRun(Platform.build(build(), clock=lambda: now[0]), session)
    start = signed_in.astimezone(UTC)
    now[0] = (start + session.lifetime - timedelta(minutes=1)).astimezone(BERLIN)
    run.current()
    now[0] = (start + session.lifetime).astimezone(BERLIN)
    with pytest.raises(PolicyDenied):
        run.current()


def test_a_session_needs_a_sign_in_with_a_time_zone() -> None:
    signed_in = datetime(2026, 3, 1, 9)
    session = Session(
        principal=replace(staff("agent-1", "care_agent"), authenticated_at=signed_in),
        workload=CLINIC,
        purpose="customer_service",
    )
    with pytest.raises(ConfigurationError, match="time zone"):
        SessionRun(Platform.build(build()), session)


def test_a_sign_in_is_kept_in_utc() -> None:
    """Its end is a sum, and in local time a sum can be an hour off."""
    person = replace(staff("a", "care_agent"), authenticated_at=BEFORE_THE_CHANGE)
    assert person.authenticated_at is not None and person.authenticated_at.tzinfo is UTC


# -- tools -------------------------------------------------------------------------


@pytest.mark.parametrize("odd", ["wipe." + "a" * 70, "wipe everything", "l\u00f6schen"])
def test_a_prohibited_capability_with_an_odd_id_does_not_stop_the_server(odd: str) -> None:
    app = build()
    reader, refunder = app.capabilities
    never = replace(refunder, id=odd, risk_tier=RiskTier.R5_PROHIBITED, handler=None)
    platform = Platform.build(replace(app, capabilities=(reader, refunder, never)))
    session = Session(
        principal=staff("agent-1", "care_agent"), workload=CLINIC, purpose="customer_service"
    )
    server = McpServer(platform, session)
    assert [tool["name"] for tool in server._tools] == ["order_read", "refund_issue"]
    call = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": odd.replace(".", "_"),
            "arguments": {},
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                "io.modelcontextprotocol/clientCapabilities": {},
            },
        },
    }
    answer = server.answer(json.dumps(call).encode())
    assert answer is not None and answer["error"]["message"] == "Unknown tool"
    assert platform.store.events()[-1].event_type == "policy.denied"
    with pytest.raises(ConfigurationError):
        tool_name(odd)


def takes(schema: Mapping[str, Any], value: Any) -> bool:
    """The few words of JSON Schema that the tools use."""
    if "anyOf" in schema:
        return any(takes(one, value) for one in schema["anyOf"])
    kinds = {"integer": int, "boolean": bool, "string": str, "array": list}
    if type(value) is not kinds[schema["type"]]:
        return False
    if isinstance(value, list):
        return all(takes(schema["items"], item) for item in value)
    return value in schema.get("enum", [value]) and (
        "pattern" not in schema or re.search(schema["pattern"], value) is not None
    )


@pytest.mark.parametrize(
    ("kind", "good", "bad"),
    [
        (ArgumentType.INTEGER, 7, "seven"),
        (ArgumentType.BOOLEAN, True, "yes"),
        (ArgumentType.ENUM, "a", "c"),
        (ArgumentType.STRING_LIST, ["a"], ["c"]),
        (ArgumentType.DECIMAL, "1.5", 1.5),
    ],
)
def test_the_schema_takes_a_token_wherever_the_guard_does(
    kind: ArgumentType, good: Any, bad: Any
) -> None:
    token = vault().protect("x", "phi")
    choices = ("a", "b") if kind in (ArgumentType.ENUM, ArgumentType.STRING_LIST) else ()
    for labels in (frozenset({"phi"}), frozenset[str]()):
        spec = ArgumentSpec("order_id", kind, "x", choices=choices, accepts_labels=labels)
        reader = build().capabilities[0]
        arguments = (spec, *reader.arguments[1:])
        item = replace(reader, arguments=arguments, bindings=ArgumentBindings())
        (tool,) = export_tools([item])
        schema = tool.schema["properties"]["order_id"]
        assert takes(schema, good) and not takes(schema, bad)
        assert takes(schema, token) is bool(labels)
        if kind is ArgumentType.STRING_LIST:
            assert takes(schema, [token, "a"]) is bool(labels)


def test_a_token_for_a_number_or_a_list_runs() -> None:
    """The guard's side of the same promise."""
    desk = Desk(MemoryStore(), change=echo_app(lambda a: str(sorted(a))))
    run = desk.run()
    seen = run.act("read_member", READ).output
    assert "count" in lend(run, "k", count=seen["age"], tags=seen["groups"])


# -- the command line --------------------------------------------------------------


def test_a_store_behind_a_link_is_read_to_its_last_event(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    link = tmp_path / "store.db"
    with closing(SqliteStore(tmp_path / "data" / "store.db")) as live:
        link.symlink_to(tmp_path / "data" / "store.db")
        for number in range(3):
            live.append(
                EventDraft(
                    domain=EventDomain.AGENT,
                    event_type=f"app.step{number}",
                    run_id="r",
                    tenant="t",
                    actor="a",
                    payload={},
                )
            )
        with closing(StoreToCheck(link)) as seen:
            assert seen.head() == live.head()


DENY = Rule("private", RuleEffect.DENY, capabilities=frozenset({"pay"}))
OPEN = Rule("open", RuleEffect.DENY, capabilities=frozenset({"send"}), disclose_reason=True)


def test_an_open_rule_for_other_actions_ends_no_silence() -> None:
    changes = diff(guardrail(DENY), guardrail(OPEN, DENY))
    assert not widens(changes)
    lab, ward = frozenset({"lab"}), frozenset({"ward"})
    apart = (replace(DENY, domains=lab), replace(OPEN, capabilities=frozenset(), domains=ward))
    assert {c.kind for c in diff(guardrail(*apart), guardrail(*apart[::-1]))} == {
        ChangeKind.NEUTRAL
    }


@pytest.mark.parametrize(
    "conditions",
    [
        {"capabilities": frozenset({"pay", "send"})},
        {"capabilities": frozenset()},
        # One person has several roles, one record several labels, and a purpose its parents.
        *(
            {"capabilities": frozenset(), name: frozenset({"other"})}
            for name in ("principal_roles", "labels", "purposes")
        ),
    ],
)
def test_an_open_rule_that_can_meet_a_private_one_is_a_widening(conditions: Any) -> None:
    name = next((n for n in conditions if n != "capabilities"), "principal_roles")
    private = replace(DENY, **{name: frozenset({"this"})})
    assert widens(diff(guardrail(private), guardrail(replace(OPEN, **conditions), private)))


def test_a_silence_that_ends_because_both_rules_change_is_a_widening() -> None:
    before = replace(DENY, capabilities=frozenset({"pay", "send"}))
    assert widens(diff(guardrail(before), guardrail(OPEN, DENY)))


def test_the_built_in_government_demo_works_on_any_day() -> None:
    left = Agency().ai_uses["AI-001"].approved_until - datetime.now(UTC).date()
    assert timedelta(days=89) <= left <= timedelta(days=90)


def test_controls_and_gate_agree_on_a_control_with_only_tests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text("def test_good(): pass\n")
    monkeypatch.chdir(tmp_path)
    app = clinic()
    asked = sorted(set().union(*run_conformance(app, only=()).facts.values()))[0]
    claim = next(c for c in app.profile.controls if c.id == "hipaa.authorization")
    for fact, expected in ((asked, "pass"), ("never.asked", "partly tested, no action here")):
        mine = replace(claim, checks=("tests/test_x.py::test_good",), facts=(fact,))
        others = [
            replace(c, coverage=Coverage.SUPPORTED) for c in app.profile.controls if c != claim
        ]
        spec = replace(app, profile=replace(app.profile, controls=(*others, mine)))
        alone, in_gate = _prove(spec), _prove(spec, run_conformance(app))
        assert alone == in_gate
        assert alone[claim.id].startswith(expected)

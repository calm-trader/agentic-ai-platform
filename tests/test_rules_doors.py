"""Declarations and requests at their public boundaries."""

import json
from dataclasses import replace
from enum import StrEnum
from pathlib import Path
from unittest.mock import Mock

import pytest

from causeway import strict
from causeway.adapters import dispatch
from causeway.adapters.session import load_session
from causeway.cli import CommandParser, build_parser, main
from causeway.contracts.delegation import Constraints
from causeway.contracts.human import EvidencePacket
from causeway.contracts.policy import BoardAdvice, BoardOutcome
from causeway.errors import (
    BudgetExhausted,
    ConfigurationError,
    ContractViolation,
    PolicyDenied,
    SignatureInvalid,
)
from causeway.evidence import anchor, events, forensic_package, history_for, verify_anchor
from causeway.human.decisions import HumanDecisionService
from causeway.runtime import RunBudget
from causeway.sdk import Step, StepOutcome
from causeway.stores import SqliteStore
from causeway.templates.general import app
from guard_kit import AUDITOR, READ, WORKLOAD
from store_helpers import SIGNER, approval_for, asked, move, reader, record


class Name(StrEnum):
    READ = "read_member"


def test_text():
    assert type(strict.text(Name.READ, "name")) is str
    bounds = Constraints(resources=frozenset({Name.READ}))
    assert type(next(iter(bounds.resources))) is str


def test_step_names():
    caps = {"r", "o"}
    step = Step("first", StepOutcome.finish, capabilities=caps, edges=["no"])
    caps.add("x")
    assert step.capabilities == frozenset({"r", "o"})
    assert step.edges == frozenset({"no"})
    for names in ({"r": 1}.keys(), iter(["r"])):
        assert Step("first", StepOutcome.finish, capabilities=names).capabilities == {"r"}


@pytest.mark.parametrize("key", ["capabilities", "edges"])
def test_step_scalar(key):
    for wrong in ("ro", b"ro", {"r": 1}, [" "]):
        with pytest.raises(ConfigurationError) as refused:
            Step("first", StepOutcome.finish, **{key: wrong})
        assert f"step.{key}" in str(refused.value)
        if isinstance(wrong, str):
            assert f'{key}=frozenset({{"read"}})' in str(refused.value)


@pytest.mark.parametrize("name", [None, [], b"read_member", " ", "\ud800"])
def test_bad_tool(desk, name):
    run = desk.run(budget=RunBudget(max_tool_calls=1))
    with pytest.raises(PolicyDenied) as refused:
        run.act(name, READ)
    assert str(refused.value) == "capability: invalid name: give a nonblank text id"
    assert refused.value.reason_code == "invalid_request"
    assert run.budget.tool_calls == 1
    assert len(run.report().lines) == 1 and not run.report().all_done
    with pytest.raises(BudgetExhausted):
        run.act(name, READ)
    assert not desk.library.grants


def test_tool(desk):
    run = desk.run()
    run.act(Name.READ, dict(READ, fields=["name"] * 10_000))
    assert run.budget.tool_calls == 1 and run.report().all_done
    assert dispatch(run, [], READ, "one")["status"] == "refused"
    assert run.budget.tool_calls == 2 and not run.report().all_done


def test_imitation_switch():
    with pytest.raises(ConfigurationError):
        replace(WORKLOAD, attested=Mock(spec=bool))


def test_name_on_record(desk):
    run = desk.run()
    with pytest.raises(PolicyDenied):
        run.act(["secret"], READ)
    event, = desk.events("delegation.rejected")
    info = desk.store.protected(event.protected_ref, reader=AUDITOR, reason="audit")
    assert info["capabilities"] == ["<invalid>"]


def test_unprintable_name(desk):
    class Unprintable:
        def __repr__(self):
            raise ValueError("no repr")

    run = desk.run()
    for name in (10**5000, Unprintable()):
        with pytest.raises(PolicyDenied):
            run.act(name, READ)
        assert dispatch(run, name, READ, "one")["status"] == "refused"
    assert len(run.report().lines) == 4


def test_false_attestation():
    for flag in ("false", 1, None):
        with pytest.raises(ConfigurationError) as stopped:
            replace(WORKLOAD, attested=flag)
        assert str(stopped.value) == "workload.attested: invalid switch: expected true or false"


def test_text_export(desk):
    run = desk.run()
    run.record("app.review", protected={"note": "restricted"})
    head = desk.store.head()
    with pytest.raises(ConfigurationError) as stopped:
        forensic_package(desk.store, run.run_id, reader=AUDITOR, reason="review",
                         include_protected="false")
    assert str(stopped.value) == "include_protected: invalid switch: expected true or false"
    assert desk.store.head() == head


def test_switches(desk):
    for flag in (False, True):
        run = desk.run(workload=replace(WORKLOAD, attested=flag))
        run.record("app.review", protected={"note": "private words"})
        packet = forensic_package(desk.store, run.run_id, reader=AUDITOR, reason="review",
                                  include_protected=flag)
        assert ("private words" in str(packet["events"])) is flag


def test_no_subject(desk):
    desk.run().act("read_member", READ)
    for ref in (None, b"id", " \n"):
        with pytest.raises(ConfigurationError) as stopped:
            history_for(desk.store, ref)
        assert str(stopped.value) == (
            "subject_ref from an event about this person: expected non-empty text: "
            "supply a word or phrase"
        )


def test_history(desk):
    first = desk.run()
    first.act("read_member", READ)
    desk.run(subject="M-1002").record("app.review")
    known = next(e.subject_ref for e in desk.store.events(run_id=first.run_id) if e.subject_ref)
    entries = history_for(desk.store, known)
    assert {entry.run_id for entry in entries} == {first.run_id}
    missing = events.subject_ref(desk.platform.signer, tenant=first.tenant, subject="no-match")
    assert history_for(desk.store, missing) == ()
    with pytest.raises(ContractViolation, match=r"subject_ref must come from events\.subject_ref"):
        history_for(desk.store, "no-match")


def test_no_anchor(store):
    with pytest.raises(SignatureInvalid) as stopped:
        verify_anchor(store, None, None)
    assert str(stopped.value) == "verify_anchor: missing anchor: give the anchor and signer"
    with pytest.raises(SignatureInvalid):
        verify_anchor(store, None, SIGNER)
    with pytest.raises(SignatureInvalid):
        verify_anchor(store, anchor(store, SIGNER), None)


def test_with_anchor(store):
    verify_anchor(store, anchor(store, SIGNER), SIGNER)


def test_blank_selector(tmp_path, capsys):
    path = tmp_path / "route.py"
    path.write_text("value = 1\n")
    for command in (["lint", str(path)], ["evidence", "verify", "--store", "db"],
                    ["evidence", "export", "out", "--store", "db", "--by", "r", "--reason", "x"]):
        for value in ("", "   "):
            assert main([*command, "--app", value, "--json"]) == 2
            assert json.loads(capsys.readouterr().out)["could_not_run"] == (
                "--app: blank selector: give MODULE:NAME"
            )


def test_typed_selector():
    parser = CommandParser()
    parser.add_argument("--store", type=Path)
    parser.add_argument("--only", type=int, action="append")
    try:
        parsed = parser.parse_args(["--store", "北.db", "--only", "0", "--only", "2"])
    except AttributeError as exc:
        pytest.fail(f"typed selector treated as text: {exc}")
    assert parsed.store == Path("北.db")
    assert parsed.only == [0, 2]


def test_blank_source(capsys):
    for options in (["lint", ""], ["gate", "--app", "x:y", "--source", ".", "--source", "  "],
                    ["evidence", "verify", "", "--store", "db"]):
        assert main([*options, "--json"]) == 2
        assert "blank selector" in json.loads(capsys.readouterr().out)["could_not_run"]


def test_lint_path(tmp_path, capsys):
    path = tmp_path / "route.py"
    path.write_text("value = 1\n")
    assert main(["lint", str(path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"]


def test_old_key(capsys):
    assert main(["evidence", "anchor", "out", "--public-key", "key.pem", "--app", "x:y",
                 "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["could_not_run"] == (
        "--public-key: removed for signing: use evidence anchor DIR --bundle "
        "with a new directory for both files"
    )


def test_verify_key():
    args = build_parser().parse_args(["evidence", "verify", "out", "--public-key", "key.pem",
                                      "--anchor", "note"])
    assert args.public_key == "key.pem"


def test_packet_reopened(tmp_path):
    file = tmp_path / "desk.db"
    item = record(requested_fields=frozenset({"email"}))
    base = approval_for(item).packet
    packet = EvidencePacket(
        base.title, base.capability, base.risk_tier, base.arguments, base.purpose,
        base.requested_by, base.policy_rationale, None, None, None, None, (), (), None, (),
        ("email",), "undo", {"recipient": "desk"},
    )
    approval = approval_for(item, packet=packet, packet_digest=packet.digest)
    with SqliteStore(file) as store:
        store.create_action(item, asked(item))
        move(store, item, "human.approval_requested", approval=approval)
    with SqliteStore(file) as store:
        service = HumanDecisionService(store=store, signer=SIGNER, build="payments-v1")
        saved = service.look(approval.approval_id, reader=reader(), reason="review").packet
        assert saved.releases == ("email",) and saved.board is None
        assert saved.rollback == "undo" and saved.preview == {"recipient": "desk"}


def test_board():
    advice = BoardAdvice(outcome=BoardOutcome.CLEAR, concern=0, confidence=1,
                         disagreement=0, case_id="review")
    base = approval_for(record()).packet
    packet = replace(base, board=advice, releases=("email",))
    assert packet.releases == ("email",) and packet.board == advice
    assert packet.digest != replace(packet, board=None).digest


def session_file(path, **changes):
    source = Path(app.__file__).with_name("session.json")
    path.write_bytes((json.dumps(json.loads(source.read_text()) | changes) + "\r\n").encode())
    return load_session(path)


def test_bound(tmp_path):
    file = tmp_path / "session.json"
    for name in ("resources", "destinations"):
        ids = ["ORD-É001", "ORD-東001", "ORD-#001"]
        session = session_file(file, **{name: ids})
        bounds = Constraints(**{name: frozenset(ids)})
        assert getattr(session, name) == getattr(bounds, name)
        for wrong in (" ", 4):
            with pytest.raises(ConfigurationError):
                replace(session, **{name: frozenset({wrong})})


def test_plain_bound(tmp_path):
    file = tmp_path / "session.json"
    assert session_file(file).resources is None
    session = session_file(file, resources=["ORD-1001"])
    assert session.resources == {"ORD-1001"}
    assert replace(session, resources=frozenset()).resources == frozenset()


def test_empty_bound(tmp_path):
    for name in ("resources", "destinations"):
        with pytest.raises(ConfigurationError) as stopped:
            session_file(tmp_path / "session.json", **{name: []})
        assert str(stopped.value) == (
            f"session.json.{name}: empty list: list permitted IDs or remove the capability "
            "if none are permitted. Omit this key only to add no restriction"
        )

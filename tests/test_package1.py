"""Ordinary work at the boundaries of release, vote, receipt and reading history."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from causeway.adapters.mcp import McpServer
from causeway.adapters.session import Session
from causeway.contracts.human import ApprovalRequirement
from causeway.errors import ConfigurationError, OutcomeUnknown
from causeway.knowledge import MemoryScope
from causeway.profiles import load_profile
from causeway.registry import Capability, CapabilityResult
from causeway.stores import MemoryStore, SqliteStore
from guard_kit import CLERK, LEND, NOTICE, NOW, READ, REFUND, SELL, WORKLOAD, Desk
from test_limits import quantity
from test_security_team import REFERENCE, answering, ask, page


def test_overlap_bounds() -> None:
    desk = Desk(MemoryStore())
    spec = desk.platform.spec
    assert spec.overlap == timedelta(0)
    week = timedelta(days=7)
    for invalid in (-timedelta.resolution, timedelta.resolution, week, week + timedelta.resolution):
        with pytest.raises(ConfigurationError, match=r"remove overlap.*finish waiting work"):
            replace(spec, overlap=invalid)
    desk.platform.close()


def test_units_after_reopen(tmp_path: Path) -> None:
    path = tmp_path / "loans.db"
    desk = Desk(SqliteStore(path), change=quantity)
    loan = desk.run().act("lend_tool", dict(SELL, quantity=7), key="out")
    desk.run().act("take_back", dict(SELL, quantity=2, return_of=loan.action_id), key="first")
    desk.platform.close()
    again = Desk(SqliteStore(path), desk.library, change=quantity)
    args = dict(SELL, quantity=5, return_of=loan.action_id)
    assert again.run().act("take_back", args, key="rest").verified
    again.platform.close()


def test_default_pace() -> None:
    desk = Desk(MemoryStore())
    _, pause = desk.waiting()
    assert desk.store.approval(pause.approval_id)[0].requirement.max_per_hour == 60
    desk.platform.close()


@pytest.mark.parametrize("restart", [False, True])
def test_late_decimal_after_restart(tmp_path: Path, restart: bool) -> None:
    path = tmp_path / "tools.db"
    desk = Desk(SqliteStore(path))
    session = Session(principal=CLERK, workload=WORKLOAD, purpose="lending",
                      subject="M-1001", capabilities=frozenset({"refund_deposit"}), id="desk")
    server = McpServer(desk.platform, session)
    desk.wait(minutes=50)
    for amount in ("30", "10"):
        assert ask(server, dict(REFUND, amount=amount), amount)["status"] == "needs_approval"
    if restart:
        desk.platform.close()
        desk = Desk(SqliteStore(path), desk.library, now=desk.now)
        server = McpServer(desk.platform, session)
    desk.wait(minutes=15)
    for item in desk.queue():
        desk.vote(item.approval_id, signed_in=desk.now)
    fresh = replace(session, principal=replace(CLERK, authenticated_at=desk.now))
    renewed = McpServer(desk.platform, fresh)
    for amount in ("30", "10"):
        args = dict(REFUND, amount=amount + ".00")
        assert "sign in again" in ask(server, args, amount)["next"].lower()
        assert ask(renewed, args, amount)["status"] == "done"
    assert desk.library.did("refund_deposit") == 2
    desk.platform.close()


def test_hour_boundary_after_restart(tmp_path: Path) -> None:
    requirement = ApprovalRequirement("desk-leads", frozenset({"lead"}), max_per_hour=1)

    def one(cap: Capability) -> Capability:
        return replace(cap, approval=requirement) if cap.id == "send_notice" else cap

    path = tmp_path / "votes.db"
    desk = Desk(SqliteStore(path), change=one)
    _, first = desk.approved("send_notice", NOTICE, key="first")
    desk.resume(first)
    desk.platform.close()
    again = Desk(SqliteStore(path), desk.library, change=one)
    again.wait(hours=1)
    _, second = again.approved("send_notice", NOTICE, key="second", signed_in=again.now)
    assert again.resume(second).verified
    again.platform.close()


def test_many_rows() -> None:
    rows = ["bin\r\nA"] * 10_000
    desk = Desk(MemoryStore(), change=answering(tools_out=rows))
    result = desk.run().act("read_member", READ)
    assert list(result.output["tools_out"]) == ["bin\nA"] * len(rows)
    desk.platform.close()


@pytest.mark.parametrize("last", ["A", "B"])
def test_row_labels(last: str) -> None:
    rows = {"bin\r\nA": 11, f"bin\n{last}": 17}
    desk = Desk(MemoryStore(), change=answering(tools_out=rows))
    assert "tools_out" not in desk.run().act("read_member", READ).output
    desk.platform.close()
    desk = Desk(MemoryStore(), change=answering(tools_out=list(rows)))
    result = desk.run().act("read_member", READ)
    assert list(result.output["tools_out"]) == ["bin\nA", f"bin\n{last}"]
    desk.platform.close()


def test_reference_after_restart(tmp_path: Path) -> None:
    check_reference(tmp_path, REFERENCE, REFERENCE)


@pytest.mark.parametrize("reference", [0, 712, "712", "00712", 4111111111111111])
def test_typed_reference(tmp_path: Path, reference: str | int) -> None:
    check_reference(tmp_path, reference, reference)


def test_boolean_is_no_reference(tmp_path: Path) -> None:
    check_reference(tmp_path, False, None)


def check_reference(
    tmp_path: Path, given: str | int, expected: str | int | None,
) -> None:
    answers: list[str | int | None] = []

    def verify(intent: Any, result: CapabilityResult) -> bool:
        answers.append(result.external_ref)
        if len(answers) == 1:
            raise TimeoutError
        return result.external_ref == expected and type(result.external_ref) is type(expected)

    def change(cap: Capability) -> Capability:
        if cap.id != "lend_tool":
            return cap
        return replace(
            cap, verifier=verify, reconciler=None,
            handler=lambda intent, grant: CapabilityResult(
                subject=intent.subject, tenant=intent.tenant, external_ref=given,
            ),
        )

    path = tmp_path / "receipts.db"
    desk = Desk(SqliteStore(path), change=change)
    with pytest.raises(OutcomeUnknown) as lost:
        desk.run().act("lend_tool", LEND, key="late")
    desk.platform.close()
    again = Desk(SqliteStore(path), change=change)
    for _ in range(2):
        receipt = again.guard.reconcile(lost.value.action_id)
        assert receipt.verified and answers == [expected, expected]
        if expected in (REFERENCE, 4111111111111111):
            assert receipt.external_ref and "4111" not in receipt.external_ref
        else:
            assert receipt.external_ref == (None if expected is None else str(expected))
    again.platform.close()


def test_receipt_disposal() -> None:
    check_disposal(REFERENCE)


def test_number_disposal() -> None:
    check_disposal(712)


def check_disposal(ref: str | int) -> None:
    def change(cap: Capability) -> Capability:
        if cap.id != "read_member":
            return cap
        handler = answering()(cap).handler
        assert handler is not None
        return replace(cap, handler=lambda intent, grant: replace(
            handler(intent, grant), external_ref=ref,
        ))

    now = NOW
    store = MemoryStore(clock=lambda: now)
    profile = load_profile("general")
    schedule = tuple(replace(rule, days=30) for rule in profile.retention)
    desk = Desk(store, change=change, profile=replace(profile, retention=schedule))
    desk.platform.retrieval.ingest(page("Delivery by courier."))
    run = desk.run()
    run.retrieve("courier")
    read = run.act("read_member", READ)
    _, pause = desk.approved(run=run)
    desk.resume(pause)
    run.end()
    record = store.action(read.action_id)
    assert record.given_ref == ref
    assert store.approval(pause.approval_id)[0].packet.read_before
    now += timedelta(days=32)
    for kind in {record.retention_class for record in store.actions()}:
        assert kind is not None
        store.dispose(before=NOW + timedelta(days=1), retention_class=kind, authority="schedule")
    blank = store.action(read.action_id)
    assert blank.redacted and blank.given_ref is None
    assert blank.receipt is not None and blank.receipt.external_ref is None
    assert not store.approval(pause.approval_id)[0].packet.read_before
    desk.platform.close()


def test_packet_after_restart(tmp_path: Path) -> None:
    path = tmp_path / "pages.db"
    desk = Desk(SqliteStore(path))
    desk.platform.retrieval.ingest(page("Delivery by courier."))
    run = desk.run()
    assert run.retrieve("courier").chunks
    desk.platform.close()
    again = Desk(SqliteStore(path))
    continued = again.run(run_id=run.run_id)
    _, pause = again.waiting(run=continued)
    packet = again.store.approval(pause.approval_id)[0].packet
    assert packet.read_before == ("page a page that is no longer loaded",)
    again.platform.close()


def test_missing_note() -> None:
    desk = Desk(MemoryStore())
    run = desk.run()
    assert desk.platform.memory.read(
        scope=MemoryScope.TASK, key="empty", delegation=run.delegation,
        vault=desk.guard.vault(run.run_id), now=desk.now,
    ) is None
    _, pause = desk.waiting(run=run)
    assert not desk.store.approval(pause.approval_id)[0].packet.read_before
    desk.platform.close()


@pytest.mark.parametrize("when", ["live", "late"])
def test_implicit_decimal(when: str) -> None:
    desk = Desk(MemoryStore())
    session = Session(principal=CLERK, workload=WORKLOAD, purpose="lending",
                      subject="M-1001", capabilities=frozenset({"refund_deposit"}), id="desk")
    server = McpServer(desk.platform, session)
    desk.wait(minutes=50)
    assert ask(server, dict(REFUND, amount="30"))["status"] == "needs_approval"
    desk.vote(desk.queue()[0].approval_id, signed_in=desk.now)
    if when == "late":
        desk.wait(minutes=15)
        late = ask(server, dict(REFUND, amount="30.00"))
        assert "sign in again" in late["next"].lower()
        fresh = replace(session, principal=replace(CLERK, authenticated_at=desk.now))
        server = McpServer(desk.platform, fresh)
    assert ask(server, dict(REFUND, amount="30.00"))["status"] == "done"
    assert desk.library.did("refund_deposit") == 1
    desk.platform.close()

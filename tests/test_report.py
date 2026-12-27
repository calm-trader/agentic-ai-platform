"""A closing report has no input from the model."""

import inspect

from causeway.sdk import When
from causeway.stores import MemoryStore
from guard_kit import LEND, READ, Desk


def test_report_equals_record() -> None:
    desk = Desk(MemoryStore())
    run = desk.run()
    desk.run().act("read_member", READ)
    run.act("read_member", READ)
    run.act("lend_tool", LEND, key="k", note="omit this")
    assert run.report().all_done
    desk.waiting(run=run)
    report = run.report()
    assert not inspect.signature(run.report).parameters
    assert not inspect.signature(report.text).parameters
    assert not report.all_done
    assert report.run_id == run.run_id
    assert [line.action_id for line in report.lines] == [
        item.intent.action_id for item in desk.store.actions() if item.intent.run_id == run.run_id
    ]
    assert [line.outcome for line in report.lines] == [When.DONE, When.DONE, When.WAITING]
    assert "omit this" not in report.text()
    assert "Waiting" in report.text()


def test_historical_report() -> None:
    from dataclasses import replace

    from test_speech import FIXED, office

    store = MemoryStore()
    caps = frozenset({"say.hours"})
    run = office(FIXED, store=store).run(capabilities=caps)
    run.say("hours")
    original = run.report()
    later = office(replace(FIXED, version="2", summary="Tuesday hours", text="Open Tuesday."),
                   store=store)
    again = later.run(capabilities=caps, run_id=run.run_id)
    assert again.report() == original
    assert original.lines[0].summary == FIXED.summary
    assert original.lines[0].capability_version == "1"


def test_early_refusal() -> None:
    import pytest

    from causeway.errors import AuthorityError, PolicyDenied

    desk = Desk(MemoryStore())
    run = desk.run()
    with pytest.raises(PolicyDenied):
        run.act("read_member", {"member_id": "a private value"})
    with pytest.raises(AuthorityError):
        run.act("private name", {})
    assert not desk.store.actions()
    report = run.report()
    assert not report.all_done and len(report.lines) == 2
    assert all(line.outcome is When.NOT_DONE for line in report.lines)
    assert "private" not in repr(report) and "Refused" in report.text()
    assert desk.run(run_id=run.run_id).report() == report
    run.act("read_member", READ)
    outcomes = [line.outcome for line in run.report().lines]
    assert outcomes == [When.NOT_DONE, When.NOT_DONE, When.DONE]


def test_report_flags_follow_the_record() -> None:
    from dataclasses import replace

    from causeway.contracts.store import Undo
    from causeway.sdk import ReportLine

    desk = Desk(MemoryStore())
    run = desk.run()
    run.act("lend_tool", LEND, key="loan")
    line, = run.report().lines
    assert replace(line, undo=Undo.ALL).undone
    assert replace(line, outcome=When.PART_DONE).part
    assert isinstance(ReportLine.undone, property) and isinstance(ReportLine.part, property)

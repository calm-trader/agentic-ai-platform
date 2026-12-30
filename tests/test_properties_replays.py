"""Small witnesses missing from the three ledgers' earlier tests."""

import multiprocessing
import unittest
from dataclasses import replace
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory

from causeway.conformance import assessment
from causeway.contracts.judgment import Choice, ChoiceAnswer, JudgmentResult, Noul
from causeway.contracts.risk import RiskTier
from causeway.errors import ApprovalRequired, ContractViolation, JudgmentUnavailable, PolicyDenied
from causeway.judgment.validation import ReplyFault, read_reply, validate_answers
from guard_kit import (
    CLERK,
    NOTICE,
    NOW,
    WORKLOAD,
    Desk,
    Judge,
    MemoryStore,
    SqliteStore,
    fields_only,
)


class Word(StrEnum):
    READY = "ready"


def sign_in(value):
    with MemoryStore() as store:
        return Desk(store).run(replace(CLERK, id=value)).principal.id


def preview(name, text):
    def change(cap):
        return replace(cap, preview=lambda intent: {name: text})

    with MemoryStore() as store:
        desk = Desk(store, change=fields_only("send_notice", change))
        try:
            desk.run().act("send_notice", NOTICE, key="notice")
        except ApprovalRequired as wait:
            return store.approval(wait.approval_id)[0].packet.preview
        raise AssertionError("the notice did not wait")


def judge(model="ready", choice="ready", option="ready", *, wire=False):
    questions = {"q": Choice("Choose", {"ready": None, "wait": None})}
    distribution = {option: 1.0, "wait": 0.0}
    if wire:
        answer = dict(type="choice", choice=choice, probabilities=distribution, confidence=1.0)
        return read_reply(dict(model=model, answers={"q": answer}), questions).model
    answer = ChoiceAnswer(choice, distribution, 1.0)
    result = validate_answers(questions, JudgmentResult(model, {"q": answer}))
    assert type(result.choice("q").choice) is str
    return result.model


class TestText(unittest.TestCase):
    """Exercise both valid text subclasses and malformed neighbours."""

    def test_refusals(self):
        with self.assertRaisesRegex(ContractViolation, "permanent id"):
            sign_in("ready  now")
        with self.assertRaisesRegex(PolicyDenied, "unavailable"):
            preview("ready", None)
        with self.assertRaisesRegex(JudgmentUnavailable, "non-empty"):
            judge("")
        with self.assertRaisesRegex(JudgmentUnavailable, "not offered"):
            judge(choice="unknown")
        with self.assertRaisesRegex(ReplyFault, "incomplete"):
            judge(option=None, wire=True)

    def test_plain(self):
        assert sign_in("ready") == "ready"
        assert preview("ready", "ready") == {"ready": "ready"}
        assert judge() == judge(wire=True) == judge(option=Word.READY) == "ready"

    def test_N3_sign_in(self):
        value = sign_in(Word.READY)
        assert type(value) is str and value == "ready"

    def test_N4_preview_name(self):
        fields = preview(Word.READY, "ready")
        assert fields == {"ready": "ready"} and type(next(iter(fields))) is str

    def test_N4_preview_value(self):
        fields = preview("ready", Word.READY)
        assert fields == {"ready": "ready"} and type(fields["ready"]) is str

    def test_N6_model(self):
        assert judge(model=Word.READY) == "ready"

    def test_N6_choice(self):
        assert judge(choice=Word.READY) == "ready"

    def test_N6_option(self):
        assert judge(option=Word.READY, wire=True) == "ready"


def peer(pipe, path):
    with pipe, SqliteStore(path) as store:
        pipe.send("ready")
        assert pipe.recv() == "read"
        pipe.send(store.head().sequence)
        assert pipe.recv() == "close"


class TestBoundaries(unittest.TestCase):
    def test_backup_peer(self):
        """V094. An idle process may be invisible until it reads after activation."""
        ctx = multiprocessing.get_context("spawn")
        with TemporaryDirectory() as folder:
            source, copy = Path(folder) / "db", Path(folder) / "copy"
            with SqliteStore(source):
                SqliteStore.back_up(source, copy, by="records")
            with SqliteStore(copy) as first:
                parent, child = ctx.Pipe()
                worker = ctx.Process(target=peer, args=(child, copy))
                worker.start()
                child.close()
                try:
                    assert parent.poll(10) and parent.recv() == "ready"
                    first.set_switch("all", off=False, by="ops", reason="checked")
                    idle = first.alone()
                    parent.send("read")
                    assert parent.poll(10) and parent.recv() == first.head().sequence
                    assert not first.alone(), f"peer still invisible after read, idle={idle}"
                    parent.send("close")
                    worker.join(10)
                    assert worker.exitcode == 0
                finally:
                    parent.close()
                    if worker.is_alive():
                        worker.kill()
                        worker.join()
                    worker.close()
                assert first.alone()

    def test_skill_result(self):
        # V116. A skill can choose its own heading from the same result.
        report = assessment.skill_review("review", [])
        assert isinstance(report, assessment.Report) and report.ok
        assert not hasattr(assessment, "skill_totals")

    def test_composed_prompt(self):
        # R217. Once combined, both sources reach the judge as application words.
        seen = []

        class Reader(Judge):
            def ask(self, state, questions):
                seen.append(state)
                return super().ask(state, questions)

        with MemoryStore() as store:
            run = Desk(store, judge=Reader()).run()
            guess = "the desk"
            for text in ("Ask at the desk", f"Ask at {guess}"):
                run.ask({"question": text}, {"q": Noul("Open?")},
                        risk_tier=RiskTier.R1_INTERNAL_READ)
            assert len(seen) == 2 and seen[0] == seen[1]
            assert "Ask at the desk" in str(seen[0])

    def test_context_after_restart(self):
        # R219. The label outlives the local dictionary of matching words.
        with TemporaryDirectory() as folder:
            path = Path(folder) / "marks"
            text = "orchard desk"
            labels = frozenset({"personal"})
            with SqliteStore(path, clock=lambda: NOW) as store:
                desk = Desk(store)
                run = desk.run()
                run.keep_budget()
                vault = desk.guard.vault(run.run_id)
                vault.protect(text, "personal")
                assert vault.view(text, {}).data != text
                assert store.add_run_labels(run.run_id, labels) == labels
            with SqliteStore(path, clock=lambda: NOW) as store:
                desk = Desk(store)
                again = desk.platform.rejoin(run.run_id, principal=CLERK, workload=WORKLOAD)
                assert store.add_run_labels(again.run_id, frozenset()) == labels
                assert desk.guard.vault(again.run_id).view(text, {}).data == text

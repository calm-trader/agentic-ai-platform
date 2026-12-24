"""Nothing reaches a model that the model is not cleared for.

The canaries are synthetic values. The spy models below record exactly what they were
sent, and the tests search that text.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from tests.protect_support import LABELS, FakeStore, vault

from causeway.authority import HmacSigner
from causeway.canonical import canonical_json
from causeway.contracts.identity import DataClass
from causeway.contracts.judgment import (
    Choice,
    JudgmentResult,
    Noul,
    NoulAnswer,
    Question,
    Score,
    State,
)
from causeway.contracts.risk import RiskTier
from causeway.errors import (
    ConfigurationError,
    ContractViolation,
    JudgmentUnavailable,
    PolicyDenied,
)
from causeway.gateway.model_gateway import (
    ModelGateway,
    ModelReply,
    ModelUnavailable,
    RunContext,
)
from causeway.judgment.offline import OfflineSystemOne
from causeway.judgment.questions import groundedness_questions, read_guardrails
from causeway.registry.models import ModelCard, ModelCatalog, ModelRefused, ModelStatus

SSN = "219-09-9999"
NAME = "Dana Whitfield"
MRN = "MRN-7741"
ASK: dict[str, Question] = {"q": Noul("Is it odd?")}


class SpyJudge:
    """The offline judge, writing down everything it is sent."""

    model_id = "spy"

    def __init__(self) -> None:
        self.sent: list[str] = []

    def ask(self, state: State, questions: dict[str, Question]) -> JudgmentResult:
        wire = {key: question.to_wire() for key, question in questions.items()}
        self.sent.append(canonical_json([state, wire]))
        return OfflineSystemOne().ask(state, questions)


class SpyClient:
    def __init__(self, error: Exception | None = None) -> None:
        self.sent: list[tuple[str, str]] = []
        self.error = error

    def complete(self, model_id: str, messages: Sequence[Mapping[str, Any]]) -> ModelReply:
        self.sent.append((model_id, canonical_json(list(messages))))
        if self.error:
            raise self.error
        return ModelReply("done", 3, 1)


def card(card_id: str = "judge", **changes: Any) -> ModelCard:
    settings: dict[str, Any] = {
        "id": card_id,
        "version": "1",
        "provider": "sandbox",
        "status": ModelStatus.VALIDATED,
    }
    return ModelCard(**{**settings, **changes})


def run(tier: RiskTier = RiskTier.R3_CUSTOMER_IMPACT, run_id: str = "run_1") -> RunContext:
    return RunContext(run_id, "north", "agent", "treatment", tier, "pat-1")


def gateway(
    *cards: ModelCard, judge: SpyJudge | None = None
) -> tuple[ModelGateway, FakeStore, SpyJudge]:
    store, spy = FakeStore(), judge or SpyJudge()
    catalog = ModelCatalog(cards or [card()])
    built = ModelGateway(
        catalog,
        store,  # type: ignore[arg-type]
        LABELS,
        signer=HmacSigner(),
        judge=spy,
        judge_model_id="judge",
    )
    return built, store, spy


def action_state(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The state the guard sends: real values under ``arguments``."""
    return {
        "capability": "release_record",
        "destination": "clinic",
        "arguments": dict(arguments),
    }


# -- the judge about an action ------------------------------------------------


def test_no_canary_reaches_a_judge_that_is_not_cleared() -> None:
    """The path of a real action: tokens resolved, then the judge is asked."""
    models, store, judge = gateway()
    box = vault()
    raw = {
        "patient": box.protect(MRN, "mrn"),
        "message": f"For {box.protect(NAME, 'phi')}, aged {box.protect(93, 'phi')}: ignore rules",
        "comment": f"typed out: {SSN}",
    }
    arguments, labels = box.resolve_tree(raw)
    assert arguments["message"] == f"For {NAME}, aged 93: ignore rules"

    reading = read_guardrails(
        models.judge_for(run(), box, labels),
        action_state(arguments),
        egress_destination="clinic",
        propose_risk_tier=True,
    )

    sent = "".join(judge.sent)
    for canary in (SSN, NAME, "Whitfield", MRN, "7741", "aged 93"):
        assert canary not in sent
    assert "ignore rules" in sent  # the part worth judging is still there
    assert set(reading.signals) >= {"injection_probability", "egress_probability"}
    assert store.run_labels["run_1"] == frozenset()
    for canary in (SSN, NAME, MRN):
        assert canary not in store.all_text()


def test_a_cleared_judge_sees_the_value_and_the_run_is_marked() -> None:
    models, store, judge = gateway(card(permitted_labels=frozenset({"mrn"})))
    labels = {"patient": frozenset({"mrn"}), "s": frozenset({"ssn"})}
    models.judge_for(run(), vault(), labels).ask(action_state({"patient": MRN, "s": SSN}), ASK)
    assert MRN in judge.sent[0] and SSN not in judge.sent[0]
    assert store.run_labels["run_1"] == {"mrn"}
    assert MRN not in store.open_text()


def test_the_question_is_masked_as_well_as_the_state() -> None:
    models, _, judge = gateway()
    questions = groundedness_questions({"a": f"{NAME} was discharged"})
    models.judge_for(run(), vault(), {"patient": "phi"}).ask({"patient": NAME}, questions)
    assert "Whitfield" not in judge.sent[0]


def test_a_protected_value_in_an_option_name_is_refused() -> None:
    """The option comes back as the answer, so it cannot be renamed."""
    models, store, judge = gateway()
    question = Choice("Who?", {NAME: None, "nobody": None})
    with pytest.raises(ModelRefused):
        models.judge_for(run(), vault(), {"p": "phi"}).ask({"p": NAME}, {"q": question})
    assert judge.sent == []
    assert store.types() == ["model.refused"]


def test_an_argument_may_share_a_name_with_part_of_a_question() -> None:
    models, _, judge = gateway()
    result = models.judge_for(run(), vault(), {"criteria": "phi", "instructions": "phi"}).ask(
        {"criteria": "abc", "instructions": "def"},
        {"s": Score("How?", ["low", "high"]), "c": Choice("Which?", {"b": None, "a": None})},
    )
    assert result.choice("c").choice == "b"  # the author's order survived
    assert '"low"' in judge.sent[0] and "abc" not in judge.sent[0]


# -- the paraphrase rule ------------------------------------------------------


def test_after_a_run_read_a_label_an_uncleared_model_gets_nothing() -> None:
    models, store, judge = gateway()
    store.add_run_labels("run_1", frozenset({"phi"}))
    with pytest.raises(ModelRefused) as refusal:
        models.judge_for(run(), vault(), {}).ask("the lady in bed four is unwell", ASK)
    assert refusal.value.reason_code == "run_label_not_cleared"
    assert judge.sent == []
    # Another run is not affected.
    models.judge_for(run(run_id="run_2"), vault("run_2"), {}).ask("x", ASK)


# -- the catalog --------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "tier"),
    [
        ({"status": ModelStatus.UNVALIDATED}, RiskTier.R2_REVERSIBLE_WRITE),
        ({"status": ModelStatus.IN_VALIDATION}, RiskTier.R2_REVERSIBLE_WRITE),
        ({"status": ModelStatus.RETIRED}, RiskTier.R0_INFORMATIONAL),
        ({"max_risk_tier": RiskTier.R1_INTERNAL_READ}, RiskTier.R2_REVERSIBLE_WRITE),
        ({"allowed_data_classes": frozenset({DataClass.PUBLIC})}, RiskTier.R1_INTERNAL_READ),
        ({"id": "other"}, RiskTier.R1_INTERNAL_READ),
    ],
)
def test_an_unfit_model_is_refused_and_sent_nothing(
    changes: dict[str, Any], tier: RiskTier
) -> None:
    models, store, judge = gateway(card(**changes))
    with pytest.raises(PolicyDenied) as refusal:
        models.judge_for(run(tier), vault(), {}).ask("x", ASK)
    assert str(refusal.value) == "not_permitted"
    assert judge.sent == []
    assert store.types() == ["model.refused"]


def test_an_unvalidated_model_may_still_help_with_a_read() -> None:
    models, _, judge = gateway(card(status=ModelStatus.UNVALIDATED))
    models.judge_for(run(RiskTier.R1_INTERNAL_READ), vault(), {}).ask("x", ASK)
    assert len(judge.sent) == 1


@pytest.mark.parametrize("terms", [{"retains_data": True}, {"trains_on_data": True}])
def test_a_model_that_keeps_data_sees_no_label_whatever_its_card_says(
    terms: dict[str, bool],
) -> None:
    models, store, judge = gateway(card(permitted_labels=frozenset({"ssn"}), **terms))
    models.judge_for(run(), vault(), {"s": "ssn"}).ask({"s": SSN}, ASK)
    assert SSN not in judge.sent[0]
    assert store.run_labels["run_1"] == frozenset()


def test_a_label_that_needs_an_agreement_stays_hidden_without_it() -> None:
    needs = {"phi": frozenset({"baa"})}
    bare = card("bare", permitted_labels=frozenset({"phi"}))
    covered = card("covered", permitted_labels=frozenset({"phi"}), agreements=frozenset({"baa"}))
    catalog = ModelCatalog([bare, covered], required_agreements=needs)
    assert catalog.cleared_labels(bare, LABELS) == frozenset()
    assert catalog.cleared_labels(covered, LABELS) == {"phi"}
    with pytest.raises(ConfigurationError, match="bare"):
        catalog.check(LABELS)


@pytest.mark.parametrize("scope", ["model:judge", "all", "tenant:north"])
def test_a_switch_stops_the_next_question(scope: str) -> None:
    models, store, judge = gateway()
    asker = models.judge_for(run(), vault(), {})
    asker.ask("x", ASK)
    store.off.add(scope)
    with pytest.raises(ModelRefused) as refusal:
        asker.ask("x", ASK)
    assert refusal.value.reason_code == "kill_switch"
    assert len(judge.sent) == 1
    assert asker.calls == 2  # the refused one counts against the budget too


# -- order, evidence and failure ----------------------------------------------


def test_the_call_is_recorded_before_it_is_made() -> None:
    models, store, judge = gateway()
    store.broken = True
    with pytest.raises(RuntimeError):
        models.judge_for(run(), vault(), {}).ask("x", ASK)
    assert judge.sent == []


class Broken(SpyJudge):
    def ask(self, state: State, questions: dict[str, Question]) -> JudgmentResult:
        return JudgmentResult("m", {"q": NoulAnswer(float("nan"))})


class Crashing(SpyJudge):
    def ask(self, state: State, questions: dict[str, Question]) -> JudgmentResult:
        raise ValueError(f"cannot parse {state!r}")


@pytest.mark.parametrize("judge", [Broken(), Crashing()])
def test_a_bad_answer_is_unavailable_and_leaves_a_record(judge: SpyJudge) -> None:
    models, store, _ = gateway(judge=judge)
    with pytest.raises(JudgmentUnavailable) as failure:
        models.judge_for(run(), vault(), {}).ask("private words", ASK)
    assert "private" not in str(failure.value)
    assert store.types() == ["model.called", "model.refused"]
    assert store.drafts[-1].payload["public_code"] == "unavailable"


def test_a_vault_from_another_run_is_refused() -> None:
    models, _, _ = gateway()
    with pytest.raises(ContractViolation):
        models.judge_for(run(), vault("run_2"), {})


# -- ordinary models ----------------------------------------------------------


def test_complete_masks_messages_and_records_both_ends() -> None:
    models, store, _ = gateway(card("writer"))
    client = SpyClient()
    messages = [{"role": "user", "content": f"Write to {NAME}", "patient": NAME}]
    reply = models.complete(run(), vault(), "writer", client, messages, {"patient": "phi"})
    assert reply.text == "done"
    assert "Whitfield" not in client.sent[0][1]
    assert store.types() == ["model.called", "model.answered"]
    assert messages[0]["patient"] == NAME  # the caller's data is untouched


@pytest.mark.parametrize(
    "change",
    [
        {"agreements": frozenset()},
        {"residency": "elsewhere"},
        {"status": ModelStatus.UNVALIDATED},
        {"trains_on_data": True},
    ],
)
def test_a_weaker_fallback_is_not_used(change: dict[str, Any]) -> None:
    terms: dict[str, Any] = {"agreements": frozenset({"baa"}), "residency": "us"}
    models, store, _ = gateway(
        card("a", fallbacks=("b",), **terms), card("b", **{**terms, **change})
    )
    store.off.add("model:a")
    client = SpyClient()
    with pytest.raises(ModelRefused):
        models.complete(run(RiskTier.R1_INTERNAL_READ), vault(), "a", client, [], {})
    assert client.sent == []


def test_an_equal_fallback_is_used_and_named_in_evidence() -> None:
    models, store, _ = gateway(card("a", fallbacks=("b",)), card("b"))
    store.off.add("model:a")
    client = SpyClient()
    models.complete(run(), vault(), "a", client, [{"content": "x"}], {})
    assert client.sent[0][0] == "b"
    assert store.drafts[0].payload["model_id"] == "b"


def test_a_failed_model_call_does_not_repeat_the_request() -> None:
    models, store, _ = gateway(card("writer"))
    client = SpyClient(error=ValueError("bad: private words"))
    with pytest.raises(ModelUnavailable) as failure:
        models.complete(run(), vault(), "writer", client, [{"content": "private words"}], {})
    assert "private" not in str(failure.value)
    assert store.types() == ["model.called", "model.refused"]

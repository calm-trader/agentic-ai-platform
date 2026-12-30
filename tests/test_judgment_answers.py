"""A judge's reply is used only if it answers exactly what was asked."""

from __future__ import annotations

from typing import Any

import pytest

from causeway.contracts.judgment import (
    Answer,
    Choice,
    ChoiceAnswer,
    JudgmentResult,
    Noul,
    NoulAnswer,
    Question,
    Score,
    ScoreAnswer,
)
from causeway.contracts.risk import RiskTier
from causeway.errors import BudgetExhausted, JudgmentUnavailable
from causeway.judgment import (
    CountingJudge,
    HostedSystemOne,
    OfflineSystemOne,
    default_judge,
    validate_answers,
)
from causeway.verify import (
    DomainSupervisor,
    FalsificationSuite,
    FalsificationSupervisor,
    Falsifier,
    ReviewCase,
    SafetySupervisor,
    SupervisorBoard,
)

QUESTIONS: dict[str, Question] = {
    "n": Noul("Is it?"),
    "c": Choice("Which?", {"left": None, "right": None}),
    "s": Score("How much?", ["none", "some", "all"]),
}

GOOD: dict[str, Answer] = {
    "n": NoulAnswer(0.2),
    "c": ChoiceAnswer("left", {"left": 0.7, "right": 0.3}, 0.4),
    "s": ScoreAnswer(1.1, {"0": 0.2, "1": 0.5, "2": 0.3}, {}, 0.4),
}


def check(**changes: Answer) -> None:
    validate_answers(QUESTIONS, JudgmentResult("m", {**GOOD, **changes}))


def test_a_proper_reply_passes_and_so_does_the_offline_judge() -> None:
    check()
    validate_answers(QUESTIONS, OfflineSystemOne().ask("x", QUESTIONS))


@pytest.mark.parametrize(
    "bad",
    [
        {"n": NoulAnswer(float("nan"))},
        {"n": NoulAnswer(float("inf"))},
        {"n": NoulAnswer(1.2)},
        {"n": NoulAnswer(-0.1)},
        {"n": NoulAnswer(True)},
        {"n": NoulAnswer("0.1")},
        {"n": GOOD["c"]},
        {"c": ChoiceAnswer("up", {"left": 0.7, "right": 0.3}, 0.4)},
        {"c": ChoiceAnswer("left", {"left": 1.0}, 0.4)},
        {"c": ChoiceAnswer("left", {"left": 0.7, "right": 0.3, "up": 0.0}, 0.4)},
        {"c": ChoiceAnswer("left", {"left": 0.7, "right": 0.9}, 0.4)},
        {"c": ChoiceAnswer("left", {"left": 0.7, "right": 0.3}, float("nan"))},
        {"s": ScoreAnswer(2.5, {"0": 0.2, "1": 0.5, "2": 0.3}, {}, 0.4)},
        {"s": ScoreAnswer(-1.0, {"0": 0.2, "1": 0.5, "2": 0.3}, {}, 0.4)},
        {"s": ScoreAnswer(1.0, {"0": 0.5, "1": 0.5}, {}, 0.4)},
        {"extra": NoulAnswer(0.1)},
    ],
)
def test_a_faulty_answer_rejects_the_whole_reply(bad: dict[str, Answer]) -> None:
    with pytest.raises(JudgmentUnavailable):
        check(**bad)


def test_a_missing_answer_rejects_the_whole_reply() -> None:
    with pytest.raises(JudgmentUnavailable):
        validate_answers(QUESTIONS, JudgmentResult("m", {"n": GOOD["n"]}))


class Client:
    """Stands in for the provider's SDK, which is outside this package."""

    def __init__(self, answers: Any = None, error: Exception | None = None) -> None:
        self.answers, self.error = answers, error

    def system_one(self, *, state: Any, questions: Any) -> Any:
        if self.error:
            raise self.error
        return {"model": "m-1", "answers": self.answers, "usage": {"input_tokens": 7}}


WIRE: dict[str, Any] = {
    "n": {"type": "noul", "noul": 0.2},
    "c": {
        "type": "choice",
        "choice": "left",
        "probabilities": {"left": 0.7, "right": 0.3},
        "confidence": 0.4,
    },
    "s": {
        "type": "score",
        "score": 1.1,
        "probabilities": {"0": 0.2, "1": 0.5, "2": 0.3},
        "confidence": 0.4,
    },
}


def test_the_hosted_adapter_maps_a_proper_reply() -> None:
    result = HostedSystemOne(client=Client(WIRE)).ask("x", QUESTIONS)
    assert result.noul("n").noul == 0.2
    assert result.usage.input_tokens == 7


@pytest.mark.parametrize(
    "answers",
    [
        None,
        {},
        {"n": WIRE["n"]},
        {**WIRE, "x": WIRE["n"]},
        {**WIRE, "n": {"type": "noul"}},
        {**WIRE, "n": {"type": "noul", "noul": "high"}},
        {**WIRE, "n": {"type": "essay", "text": "fine"}},
        {**WIRE, "c": {k: v for k, v in WIRE["c"].items() if k != "confidence"}},
        {**WIRE, "c": {k: v for k, v in WIRE["c"].items() if k != "probabilities"}},
        {**WIRE, "c": {**WIRE["c"], "choice": "up"}},
    ],
)
def test_the_hosted_adapter_never_fills_a_gap(answers: Any) -> None:
    with pytest.raises(JudgmentUnavailable):
        HostedSystemOne(client=Client(answers)).ask("x", QUESTIONS)


def test_a_provider_error_does_not_carry_the_request_into_a_log() -> None:
    error = ValueError("bad request: patient Dana Whitfield")
    with pytest.raises(JudgmentUnavailable) as caught:
        HostedSystemOne(client=Client(error=error)).ask("x", QUESTIONS)
    assert "Whitfield" not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__context__ is None


def test_an_api_key_in_the_environment_does_not_choose_the_judge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TYPESAFE_API_KEY", "set-for-something-else")
    assert isinstance(default_judge(), OfflineSystemOne)


SUITE = FalsificationSuite("s", "", (Falsifier("f", "claim", "Is it wrong?"),))


def test_a_suite_and_a_board_report_every_call() -> None:
    assert SUITE.run(OfflineSystemOne(), "x").judge_calls == 1
    board = SupervisorBoard(
        [
            SafetySupervisor(),
            FalsificationSupervisor(SUITE),
            DomainSupervisor("d", "", {"q": "Is it odd?"}),
        ]
    )
    case = ReviewCase.build({"x": 1}, risk_tier=RiskTier.R2_REVERSIBLE_WRITE)
    outer = CountingJudge(OfflineSystemOne())
    assert board.deliberate(case, outer).judge_calls == 3
    assert outer.calls == 3


def test_a_spent_budget_stops_the_call_before_it_is_made() -> None:
    def charge(_: int) -> None:
        raise BudgetExhausted("spent")

    inner = CountingJudge(OfflineSystemOne())
    judge = CountingJudge(inner, charge=charge)
    with pytest.raises(BudgetExhausted):
        judge.ask("x", QUESTIONS)
    assert inner.calls == 0 and judge.calls == 0


def test_only_an_explicit_promise_means_not_sent() -> None:
    from socket import gaierror

    from causeway.errors import NotSent

    with pytest.raises(NotSent, match="check the endpoint") as error:
        HostedSystemOne(client=Client(error=NotSent("private"))).ask("x", QUESTIONS)
    assert "private" not in str(error.value) and error.value.__context__ is None
    for failure in (ConnectionRefusedError("private"), gaierror("private"), TimeoutError(),
                    ConnectionResetError(), ConnectionError("refused")):
        with pytest.raises(JudgmentUnavailable) as refused:
            HostedSystemOne(client=Client(error=failure)).ask("x", QUESTIONS)
        assert not isinstance(refused.value, NotSent)


def test_refusal_after_a_timeout_is_still_uncertain() -> None:
    from causeway.errors import NotSent

    failure = ConnectionRefusedError()
    failure.__cause__ = TimeoutError()
    with pytest.raises(JudgmentUnavailable) as error:
        HostedSystemOne(client=Client(error=failure)).ask("x", QUESTIONS)
    assert not isinstance(error.value, NotSent)


def test_half_level() -> None:
    assert ScoreAnswer(2.5, {}, {}, 0).level == 3


def test_impossible_score() -> None:
    with pytest.raises(JudgmentUnavailable):
        check(s=ScoreAnswer(0, {"0": 0, "1": 0, "2": 1}, {}, 1))


def test_impossible_choice() -> None:
    with pytest.raises(JudgmentUnavailable):
        check(c=ChoiceAnswer("left", {"left": 0, "right": 1}, 1))


def test_rounded_score() -> None:
    answer = ScoreAnswer(1.0, dict.fromkeys(("0", "1", "2"), 0.333333), {}, 0)
    check(s=answer)
    assert answer.level == 1


def hosted(fault: str = "", *, objects: bool = True) -> JudgmentResult:
    from types import SimpleNamespace

    def wire(**values: Any) -> Any:
        return SimpleNamespace(**values) if objects else values

    probabilities: dict[Any, float] = {"None": 1, "other": 0}
    row: dict[str, Any] = dict(type="choice", choice="None", probabilities=probabilities,
                               confidence=1)
    if fault == "missing-choice":
        del row["choice"]
    if fault == "null-choice":
        row["choice"] = None
    if fault == "key":
        probabilities[None] = 0
    rows = {"q": wire(**row)}
    if fault == "extra":
        rows["unexpected"] = rows["q"]
    reply = {"model": "m", "answers": wire(**rows)}
    if fault == "missing":
        del reply["model"]
    if fault == "blank":
        reply["model"] = " "
    if fault == "usage":
        reply["usage"] = wire(input_tokens=False)
    client = SimpleNamespace(system_one=lambda **kwargs: wire(**reply))
    question = Choice("Which?", {"None": None, "other": None})
    return HostedSystemOne(client=client).ask("x", {"q": question})


@pytest.mark.parametrize("fault", ["missing", "blank", "missing-choice", "null-choice",
                                   "key", "extra", "usage"])
def test_hosted_gaps(fault: str) -> None:
    for objects in True, False:
        with pytest.raises(JudgmentUnavailable):
            hosted(fault, objects=objects)


def test_literal_choice() -> None:
    for objects in True, False:
        result = hosted(objects=objects)
        assert result.choice("q").choice == "None"
        assert result.model == "m"
        assert result.usage.input_tokens is result.usage.output_tokens is None


def test_object_extra() -> None:
    class Answers:
        extra = WIRE["n"]

        def __init__(self) -> None:
            self.n = WIRE["n"]

    class Property:
        n = WIRE["n"]

        @property
        def extra(self) -> Any:
            return WIRE["n"]

    for reply in Answers(), Property():
        with pytest.raises(JudgmentUnavailable):
            HostedSystemOne(client=Client(reply)).ask("x", {"n": QUESTIONS["n"]})


def test_object_answers() -> None:
    from typing import NamedTuple

    class Slotted:
        __slots__ = ("n",)

        def __init__(self) -> None:
            self.n = WIRE["n"]

    class Record(NamedTuple):
        n: Any

    class Property:
        @property
        def n(self) -> Any:
            return WIRE["n"]

    for reply in Slotted(), Record(WIRE["n"]), Property():
        result = HostedSystemOne(client=Client(reply)).ask("x", {"n": QUESTIONS["n"]})
        assert result.noul("n").noul == .2


@pytest.mark.parametrize("name", ["extra", "_extra"], ids=["public", "private"])
def test_slot_extra(name: str) -> None:
    class Answers:
        __slots__ = ("n", name)

        def __init__(self) -> None:
            self.n = WIRE["n"]
            setattr(self, name, WIRE["n"])

    client = Client(Answers())
    with pytest.raises(JudgmentUnavailable):
        HostedSystemOne(client=client).ask("x", {"n": QUESTIONS["n"]})

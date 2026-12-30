"""The board aggregates deterministically, and one reviewer can still matter."""

from __future__ import annotations

from dataclasses import dataclass, replace

import pytest

from causeway.contracts.judgment import (
    JudgmentResult,
    Question,
    Score,
    ScoreAnswer,
    State,
    SystemOne,
)
from causeway.contracts.policy import BoardAdvice
from causeway.contracts.risk import RiskTier
from causeway.errors import ConfigurationError, ContractViolation
from causeway.judgment.offline import OfflineSystemOne
from causeway.judgment.questions import GuardrailReading, risk_tier_question, routing_question
from causeway.verify.falsify import FalsificationSuite, Falsifier, Severity
from causeway.verify.roles import (
    DomainSupervisor,
    FalsificationSupervisor,
    GroundednessSupervisor,
    RiskSupervisor,
    SafetySupervisor,
)
from causeway.verify.supervisors import (
    BoardOutcome,
    Position,
    ReviewCase,
    SupervisorBoard,
    SupervisorFinding,
    SupervisorVerdict,
)


@dataclass(frozen=True, slots=True)
class Fixed:
    """A supervisor that always returns the verdict it was constructed with."""

    id: str
    charter: str = "fixture"
    veto_from: RiskTier | None = None
    weight: float = 1.0
    position: Position = Position.CLEAR
    concern: float = 0.0
    confidence: float = 1.0
    with_finding: bool = False

    def review(self, case: ReviewCase, judge: SystemOne) -> SupervisorVerdict:
        """Return the fixed verdict."""
        findings = (
            (SupervisorFinding(code=f"{self.id}_finding", detail="x", severity=Severity.CONCERN),)
            if self.with_finding
            else ()
        )
        return SupervisorVerdict(
            supervisor_id=self.id,
            charter=self.charter,
            position=self.position,
            concern=self.concern,
            confidence=self.confidence,
            findings=findings,
        )


JUDGE = OfflineSystemOne()
CASE = ReviewCase.build(subject={"x": 1}, risk_tier=RiskTier.R3_CUSTOMER_IMPACT)


def test_a_veto_holder_blocking_is_decisive() -> None:
    """One reviewer who is certain outranks a quiet majority."""
    board = SupervisorBoard(
        [
            Fixed(
                id="safety",
                veto_from=RiskTier.R2_REVERSIBLE_WRITE,
                position=Position.BLOCK,
                concern=1.0,
            ),
            Fixed(id="a"),
            Fixed(id="b"),
            Fixed(id="c"),
        ]
    )
    decision = board.deliberate(CASE, JUDGE)
    assert decision.outcome is BoardOutcome.BLOCK
    assert "safety" in decision.rationale


def test_a_block_without_veto_authority_does_not_block() -> None:
    """Veto is narrow on purpose: a board where everyone can veto blocks everything."""
    board = SupervisorBoard(
        [
            Fixed(id="advisor", position=Position.BLOCK, concern=0.9, with_finding=True),
            Fixed(id="a"),
        ]
    )
    decision = board.deliberate(CASE, JUDGE)
    assert decision.outcome is BoardOutcome.REVIEW


def test_veto_only_applies_at_or_above_its_tier() -> None:
    """A supervisor that vetoes from R4 cannot veto an R1 read."""
    low_case = ReviewCase.build(subject={}, risk_tier=RiskTier.R1_INTERNAL_READ)
    board = SupervisorBoard(
        [
            Fixed(
                id="model_risk",
                veto_from=RiskTier.R4_HIGH_CONSEQUENCE,
                position=Position.BLOCK,
                concern=0.2,
            )
        ]
    )
    assert board.deliberate(low_case, JUDGE).outcome is not BoardOutcome.BLOCK


def test_a_named_finding_cannot_be_averaged_away() -> None:
    """Five quiet supervisors must not erase one reviewer's concrete objection."""
    board = SupervisorBoard(
        [
            Fixed(id="finder", concern=0.9, position=Position.CONCERN, with_finding=True),
            *[Fixed(id=f"quiet{index}") for index in range(5)],
        ]
    )
    decision = board.deliberate(CASE, JUDGE)
    assert decision.concern == 0.9
    assert decision.outcome is BoardOutcome.REVIEW


def test_a_supervisor_without_findings_only_moves_the_mean() -> None:
    """The floor comes from findings, not from a bare concern score."""
    board = SupervisorBoard(
        [
            Fixed(id="worried", concern=0.9, position=Position.CONCERN, with_finding=False),
            *[Fixed(id=f"quiet{index}") for index in range(5)],
        ]
    )
    decision = board.deliberate(CASE, JUDGE)
    assert decision.concern < 0.9


def test_low_confidence_routes_to_a_human() -> None:
    """"We are not sure" is a reason to ask someone, not a reason to proceed."""
    board = SupervisorBoard([Fixed(id="a", confidence=0.2), Fixed(id="b")])
    assert board.deliberate(CASE, JUDGE).outcome is BoardOutcome.REVIEW


def test_strong_disagreement_routes_to_a_human() -> None:
    """A board split between 0.1 and 0.9 has found something averaging destroys."""
    board = SupervisorBoard(
        [Fixed(id="a", concern=0.9), Fixed(id="b"), Fixed(id="c"), Fixed(id="d"), Fixed(id="e")],
        review_threshold=0.9,
    )
    decision = board.deliberate(CASE, JUDGE)
    assert decision.outcome is BoardOutcome.REVIEW
    assert decision.disagreement >= 0.5


def test_a_clear_board_is_possible() -> None:
    """A board that can never clear is decoration."""
    board = SupervisorBoard([Fixed(id="a"), Fixed(id="b")])
    assert board.deliberate(CASE, JUDGE).outcome is BoardOutcome.CLEAR


def test_aggregation_is_deterministic() -> None:
    """The same verdicts always produce the same outcome."""
    supervisors = [Fixed(id="a", concern=0.4), Fixed(id="b", concern=0.2)]
    first = SupervisorBoard(supervisors).deliberate(CASE, JUDGE)
    second = SupervisorBoard(supervisors).deliberate(CASE, JUDGE)
    assert (first.outcome, first.concern, first.confidence) == (
        second.outcome,
        second.concern,
        second.confidence,
    )


def test_the_board_only_exports_two_signals() -> None:
    """Both scores now travel in the same advice as the verdict."""
    decision = SupervisorBoard([Fixed(id="a")]).deliberate(CASE, JUDGE)
    advice = decision.advice()
    assert (advice.concern, advice.confidence) == (decision.concern, decision.confidence)
    assert advice.outcome is BoardOutcome.CLEAR
    assert (advice.case_id, advice.disagreement) == (decision.case_id, decision.disagreement)


class Observe(OfflineSystemOne):
    seen: State

    def ask(self, state: State, questions: dict[str, Question]) -> JudgmentResult:
        self.seen = state
        return super().ask(state, questions)


def test_ordinary_draft() -> None:
    judge = Observe()
    case = replace(CASE, claims={"a": "late"}, sources=("record",))
    GroundednessSupervisor().review(case, judge)
    assert isinstance(judge.seen, dict)
    assert judge.seen["claims"] == case.claims and judge.seen["sources"] == ["record"]


def test_draft_cannot_supply_evidence() -> None:
    judge = Observe()
    draft = {"sources": ["draft"], "claims": {"a": "on time"}, "text": "行\n二"}
    case = replace(CASE, subject=draft, claims={"a": "late"}, sources=("record",))
    SupervisorBoard([GroundednessSupervisor()]).deliberate(case, judge)
    assert judge.seen == {"claims": {"a": "late"}, "sources": ["record"], "proposal": draft}


def test_low_blocking_refutation() -> None:
    loss = Falsifier("loss", "All safe", "Data lost?", threshold=0.2, severity=Severity.BLOCKING)
    seat = FalsificationSupervisor(FalsificationSuite("s", "loss", (loss,)))
    board = SupervisorBoard([seat])
    assert board.deliberate(CASE, JUDGE).outcome is BoardOutcome.CLEAR
    result = board.deliberate(CASE, OfflineSystemOne(noul_bias=-1.15))
    assert result.verdicts[0].position is Position.BLOCK and result.concern < 0.25
    assert result.outcome is BoardOutcome.REVIEW
    assert "falsification" in result.rationale


def test_one_concern() -> None:
    seat = Fixed("a", position=Position.CONCERN, concern=0.4)
    decision = SupervisorBoard([seat, Fixed("b")]).deliberate(CASE, JUDGE)
    assert decision.concern == 0.2 and decision.outcome is BoardOutcome.REVIEW


def test_board_advice() -> None:
    for seat, outcome in (
        (Fixed("a", concern=0.6), BoardOutcome.REVIEW),
        (Fixed("a", position=Position.BLOCK, veto_from=CASE.risk_tier), BoardOutcome.BLOCK),
    ):
        result = SupervisorBoard([seat, Fixed("b")]).deliberate(CASE, JUDGE)
        assert result.advice() == BoardAdvice(
            outcome=outcome, concern=seat.concern / 2, confidence=1.0,
            disagreement=seat.concern, case_id=CASE.case_id,
        )


def _risk(score: float) -> SupervisorVerdict:
    class Judge(OfflineSystemOne):
        def ask(self, state: State, questions: dict[str, Question]) -> JudgmentResult:
            n = int(score)
            p = score - n
            # https://docs.typesafe.ai/primitives/score.md gives a probability for every level.
            question = questions["proposed_risk_tier"]
            assert isinstance(question, Score)
            probabilities = dict.fromkeys(map(str, range(len(question.criteria))), 0.0)
            probabilities[str(n)], probabilities[str(n + 1)] = 1 - p, p
            answer = ScoreAnswer(score, probabilities, {}, 0.8)
            return JudgmentResult("local", {"proposed_risk_tier": answer})

    return RiskSupervisor().review(replace(CASE, risk_tier=RiskTier(int(score))), Judge())


@pytest.mark.parametrize("score", [2.5, 3.5, 4.5])
def test_risk_ties(score: float) -> None:
    reading = GuardrailReading({"proposed_risk_tier": score}, {}, "local")
    assert reading.proposed_tier is RiskTier(int(score) + 1)
    verdict = _risk(score)
    assert verdict.position is Position.CONCERN and verdict.confidence == 0.8
    assert verdict.findings[0].probability is None


def test_risk_below_half() -> None:
    assert _risk(2.16).position is Position.CLEAR


def test_duplicate_seats() -> None:
    with pytest.raises(ConfigurationError, match="duplicate id: use a different supervisor id"):
        SupervisorBoard([SafetySupervisor(), RiskSupervisor(id="safety")])


def test_wrong_seat() -> None:
    class Renamed(Fixed):
        def review(self, case: ReviewCase, judge: SystemOne) -> SupervisorVerdict:
            return replace(super().review(case, judge), supervisor_id="other")

    for veto in (None, CASE.risk_tier):
        board = SupervisorBoard([Renamed("one", veto_from=veto), Fixed("other")])
        with pytest.raises(ContractViolation, match="wrong supervisor: return the seated id"):
            board.deliberate(CASE, JUDGE)


@pytest.mark.parametrize("bad", [
    {"position": "block"}, {"position": "other"}, {"concern": True},
    {"confidence": False}, {"confidence": float("nan")}, {"concern": 2},
])
def test_invalid_verdict(bad) -> None:
    with pytest.raises(ConfigurationError):
        replace(Fixed("a").review(CASE, JUDGE), **bad)


@pytest.mark.parametrize("bad", [
    {"review_threshold": 50}, {"review_threshold": True}, {"min_confidence": 0},
    {"disagreement_threshold": float("nan")},
])
def test_invalid_board_settings(bad) -> None:
    with pytest.raises(ConfigurationError):
        SupervisorBoard([Fixed("a")], **bad)


@pytest.mark.parametrize("weight", [float("nan"), True, 0, -1, float("inf")])
def test_invalid_weight(weight) -> None:
    with pytest.raises(ConfigurationError, match="weight"):
        SupervisorBoard([Fixed("a", weight=weight)])


def test_large_weights() -> None:
    votes = [Fixed("a", weight=1e308, concern=1), Fixed("b", weight=1e308, concern=0)]
    board = SupervisorBoard(votes, review_threshold=1, disagreement_threshold=1)
    assert board.deliberate(CASE, JUDGE).concern == 0.5


@pytest.mark.parametrize("make", [
    lambda: SafetySupervisor(block_at=70),
    lambda: GroundednessSupervisor(floor=0),
    lambda: DomainSupervisor("a", "", {}),
    lambda: DomainSupervisor("a", "", {"q": " "}),
    lambda: DomainSupervisor("a", "", {"q": "?"}, concern_at=float("nan")),
    lambda: DomainSupervisor("a", "", {"q": "?"}, block_at=0.8),
    lambda: DomainSupervisor("a", "", {"q": "?"}, veto_from=CASE.risk_tier, block_at=0.1),
])
def test_invalid_role_settings(make) -> None:
    with pytest.raises(ConfigurationError):
        make()


def test_domain_advice() -> None:
    seat = DomainSupervisor("a", "", {"q": "Concern?"})
    decision = SupervisorBoard([seat]).deliberate(CASE, OfflineSystemOne(noul_bias=100))
    assert decision.verdicts[0].position is Position.CONCERN
    assert decision.outcome is BoardOutcome.REVIEW


def test_domain_veto() -> None:
    judge = OfflineSystemOne(noul_bias=100)
    seat = DomainSupervisor("a", "", {"q": "Concern?"}, veto_from=CASE.risk_tier, block_at=1)
    board = SupervisorBoard([seat])
    assert board.deliberate(CASE, judge).outcome is BoardOutcome.BLOCK
    low = replace(CASE, risk_tier=RiskTier.R1_INTERNAL_READ)
    assert board.deliberate(low, judge).outcome is BoardOutcome.REVIEW
    assert board.deliberate(CASE, OfflineSystemOne(noul_bias=1)).outcome is BoardOutcome.REVIEW


@pytest.mark.parametrize("seat", [RiskSupervisor, GroundednessSupervisor])
def test_advisory_seats(seat) -> None:
    with pytest.raises(TypeError, match="veto_from"):
        seat(veto_from=CASE.risk_tier)


def test_separate_review_copies() -> None:
    class Editor(Fixed):
        def review(self, case: ReviewCase, judge: SystemOne) -> SupervisorVerdict:
            case.subject["a"][0] = "edited"
            case.claims["c"] = "edited"
            return super().review(case, judge)

    original = {"a": ["first"]}
    case = ReviewCase.build(original, risk_tier=CASE.risk_tier, claims={"c": "first"})
    original["a"][0] = "caller"
    assert case.subject == {"a": ["first"]}
    judge = Observe()
    SupervisorBoard([Editor("editor"), GroundednessSupervisor()]).deliberate(case, judge)
    assert isinstance(judge.seen, dict)
    assert judge.seen["proposal"] == {"a": ["first"]}
    assert judge.seen["claims"] == {"c": "first"}


def test_one_rubric_per_question() -> None:
    key = "proposed_risk_tier"
    first = risk_tier_question()[key]
    second = risk_tier_question()[key]
    assert first.criteria is not second.criteria
    first.criteria[0] = "edited"
    assert risk_tier_question()[key] == second


def test_routing_uses_the_supplied_options() -> None:
    criteria = {"a": None, "b": None}
    result = JUDGE.ask({}, routing_question(criteria)).choice("capability")
    assert result.choice in criteria and result.confidence == 0


def test_groundedness_keeps_dotted_labels() -> None:
    from tests.protect_support import vault
    from tests.test_model_gateway import card, gateway, run

    models, _, spy = gateway(card(permitted_labels=frozenset({"mrn"})))
    labels = {"record.note": "phi", "proposal.record.note": "mrn"}
    case = replace(
        CASE, claims={"a": "late"}, sources=("record",),
        subject={"record": {"note": "specialist visit", "day": "Tuesday"}},
    )
    supervisor = GroundednessSupervisor()
    SupervisorBoard([supervisor]).deliberate(case, models.judge_for(run(), vault(), labels))
    assert "specialist visit" not in spy.sent[0] and "Tuesday" in spy.sent[0]


def test_other_questions_keep_their_own_paths() -> None:
    from tests.protect_support import vault
    from tests.test_model_gateway import ASK, gateway, run

    models, _, spy = gateway()
    judge = models.judge_for(run(), vault(), {"record.note": "phi"})
    state = {"proposal": {"record": {"note": "public note"}}, "claims": {}, "sources": []}
    judge.ask(state, ASK)
    assert "public note" in spy.sent[0]


def test_explicit_veto() -> None:
    with pytest.raises(ConfigurationError, match="block_at"):
        DomainSupervisor("veto", "", {"q": "Concern?"}, veto_from=CASE.risk_tier)


def test_board_tier(desk) -> None:
    from causeway.registry.models import ModelCatalog, ModelRefused

    run = desk.run()
    judge, = desk.platform.catalog.all()
    desk.platform.models._catalog = ModelCatalog([
        replace(judge, max_risk_tier=RiskTier.R1_INTERNAL_READ),
    ])
    with pytest.raises(ModelRefused):
        run.deliberate(CASE, [SafetySupervisor()])
    assert not run.model_use.calls
    run.deliberate(replace(CASE, risk_tier=RiskTier.R1_INTERNAL_READ), [SafetySupervisor()])
    assert run.model_use.calls == 1

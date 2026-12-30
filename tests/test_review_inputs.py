"""The judge receives a reference to each claim and the actual channel limit."""

from dataclasses import replace
from decimal import Decimal

import pytest

from causeway.authority import HmacSigner
from causeway.contracts.identity import DataClass
from causeway.contracts.judgment import NoulAnswer
from causeway.contracts.risk import RiskTier
from causeway.errors import ApprovalRequired, ConfigurationError, PolicyDenied
from causeway.judgment import OfflineSystemOne
from causeway.registry.capability import ArgumentSpec, ArgumentType, Text
from causeway.registry.models import ModelCatalog
from causeway.sdk import Platform
from causeway.sdk.platform import offline_catalog
from causeway.stores import MemoryStore
from causeway.verify import (
    BoardOutcome,
    DomainSupervisor,
    FalsificationSuite,
    FalsificationSupervisor,
    Falsifier,
    Finding,
    GroundednessSupervisor,
    Position,
    ReviewCase,
    SafetySupervisor,
    Severity,
    SupervisorBoard,
    SupervisorFinding,
    Verdict,
)
from guard_kit import CLERK, KEY, NOTICE, NOW, WORKLOAD, Desk, fields_only

R1 = RiskTier.R1_INTERNAL_READ
R3 = RiskTier.R3_CUSTOMER_IMPACT


def test_grounding_by_key(store):
    received = []

    class Capture(OfflineSystemOne):
        def ask(self, state, questions):
            received.append((state, questions))
            return super().ask(state, questions)

    spec = Desk(MemoryStore()).platform.spec
    card, = offline_catalog(spec).all()
    card = replace(card, permitted_labels=frozenset(), validation=None,
                   max_risk_tier=R1, allowed_data_classes=frozenset({DataClass.INTERNAL}))
    platform = Platform.build(spec, store=store, signer=HmacSigner({"k1": KEY}, "k1"),
                              clock=lambda: NOW, judge=Capture(), catalog=ModelCatalog([card]))
    claims = {"code": "Q7", "room": "Crème\tbleue", "phrase": "Violet\nroom"}
    for items in (claims, dict(reversed(claims.items())), {"code": "Q7"}):
        run = platform.begin(principal=CLERK, workload=WORKLOAD, purpose="lending",
                             subject="M-1001", capabilities=frozenset({"read_member"}))
        case = ReviewCase.build({"sources": ["draft"]}, risk_tier=R1, claims=items,
                                sources=("original book",))
        run.deliberate(case, [GroundednessSupervisor()],
                       labels={f"claims.{key}": frozenset({"personal"}) for key in items})
        state, questions = received.pop()
        assert state["sources"] == ["original book"] and state["proposal"] == case.subject
        assert len(questions) == len(items)
        for key, value in items.items():
            assert state["claims"][key].startswith("[PERSONAL:")
            text = questions[f"grounded__{key}"].instructions
            assert value not in text and repr(value) not in text
            assert f"claims.{key}" in text


def notice_desk(store):
    def channels(cap):
        message = ArgumentSpec("message", ArgumentType.STRING, "Message",
                               text=Text.FOR_A_PERSON, max_length=500)
        return replace(cap, arguments=(*cap.arguments, message), destinations={
            "letter": DataClass.PUBLIC, "member-portal": DataClass.INTERNAL,
        })

    class Reader(OfflineSystemOne):
        def ask(self, state, questions):
            result = super().ask(state, questions)
            text = questions["egress_above_class"].instructions
            result.answers["egress_above_class"] = NoulAnswer(.01 if "'internal'" in text else .99)
            return result

    return Desk(store, change=fields_only("send_notice", channels), judge=Reader())


def test_internal_channel(store):
    desk = notice_desk(store)
    message = dict(NOTICE, channel="member-portal", message="Internal desk rota starts Monday")
    run = desk.run()
    with pytest.raises(ApprovalRequired) as waiting:
        run.act("send_notice", message, key="inside")
    desk.vote(waiting.value.approval_id)
    run.act("send_notice", message, key="inside")
    assert desk.library.did("send_notice") == 1


def test_public_channel(store):
    desk = notice_desk(store)
    with pytest.raises(PolicyDenied):
        desk.run().act("send_notice", dict(NOTICE, message="Internal desk rota starts Monday"),
                       key="outside")
    assert desk.library.did("send_notice") == 0


class Exact(OfflineSystemOne):
    def ask(self, state, questions):
        result = super().ask(state, questions)
        result.answers.update({key: NoulAnswer(.7) for key in questions})
        return result


def votes(limit):
    case = ReviewCase.build({}, risk_tier=R3, claims={"a": "Open"}, sources=("Hours",))
    test = Falsifier("gap", "Complete", "Missing?", threshold=limit, severity=Severity.BLOCKING)
    suite = FalsificationSuite("s", "Checks", (test,))
    safety = SafetySupervisor(block_at=limit)
    seat = FalsificationSupervisor(suite, veto_from=R1)
    domain = DomainSupervisor("desk", "Check", {"q": "Gap?"}, veto_from=R1,
                              concern_at=limit, block_at=limit)
    grounded = GroundednessSupervisor(floor=limit)
    assert all(type(number) is float for number in (
        test.threshold, safety.block_at, domain.concern_at, domain.block_at, grounded.floor,
    ))
    return SupervisorBoard([seat, safety, domain, grounded]).deliberate(case, Exact())


def test_decimal_votes():
    result = votes(Decimal("0.7"))
    assert result.outcome is BoardOutcome.BLOCK
    assert result.reports[0].verdict is Verdict.REFUTED
    assert [v.position for v in result.verdicts] == [Position.BLOCK] * 3 + [Position.CLEAR]


def test_float_controls():
    assert votes(.7).outcome is BoardOutcome.BLOCK
    result = votes(.71)
    assert result.outcome is BoardOutcome.REVIEW
    assert result.reports[0].verdict is Verdict.SURVIVED


@pytest.mark.parametrize("value", [2, 2.0, True, "BLOCKING", None])
def test_real_severity_only(value):
    with pytest.raises(ConfigurationError, match=r"severity: invalid: use Severity\.BLOCKING"):
        Falsifier("gap", "Complete", "Missing?", severity=value)


def test_reload_during_judgment(store):
    checks = [Falsifier("gap", "Complete", "Missing?", severity=Severity.BLOCKING)]
    suite = FalsificationSuite("s", "Checks", checks)

    class Reload(Exact):
        def ask(self, state, questions):
            checks.clear()
            return super().ask(state, questions)

    run = Desk(store, judge=Reload()).run()
    result = run.falsify(suite, "check", risk_tier=R1)
    assert result.verdict is Verdict.REFUTED and len(result.blocking_refutations) == 1
    checks.append(Falsifier("next", "Closed", "Open?"))
    assert set(suite.questions()) == {"gap"}
    assert set(replace(suite, falsifiers=checks).questions()) == {"next"}


def test_criteria_are_owned():
    criteria = {"true": "Fermé\n受付"}
    check = Falsifier("hours", "Open", "Closed?", criteria=criteria)
    criteria.clear()
    first = check.to_question()
    assert first.criteria == {"true": "Fermé\n受付"}
    first.criteria.clear()
    assert check.to_question().criteria == {"true": "Fermé\n受付"}


def test_finding_boundary():
    finding = Finding("gap", "Complete", "Missing?", .7, Decimal("0.7"), Severity.CONCERN, .4)
    assert finding.refuted
    assert not replace(finding, threshold=Decimal("0.71")).refuted


def test_severity_of_findings():
    with pytest.raises(ConfigurationError, match="severity: invalid"):
        Finding("gap", "Complete", "Missing?", .7, .7, 2, .4)
    with pytest.raises(ConfigurationError, match="severity: invalid"):
        SupervisorFinding("gap", "Missing", 2)


def test_criteria_only_hold_text():
    with pytest.raises(ConfigurationError, match="criteria: invalid: use text keys and values"):
        Falsifier("hours", "Open", "Closed?", criteria={"true": ["closed"]})


def test_cues_match_the_referenced_field():
    from causeway.contracts.judgment import Noul
    from causeway.judgment import Cue, groundedness_questions

    judge = OfflineSystemOne(cues=(Cue("cited sources in the state support.*Open", "hours", 4),))
    claims = {"one": "Open", "two": "Unknown"}
    questions = groundedness_questions(claims)
    state = {"claims": claims, "sources": ["hours"]}
    answer = judge.ask(state, questions)
    assert answer.noul("grounded__one").noul > .8
    assert answer.noul("grounded__two").noul < .2
    claims["one"] = "[PERSONAL:abcdefabcd]"
    assert judge.ask(state, questions).noul("grounded__one").noul < .2
    claims["one"] = "Open"
    other = {"grounded__one": Noul("Do the cited sources in the state support this?")}
    assert judge.ask(state, other).noul("grounded__one").noul < .2

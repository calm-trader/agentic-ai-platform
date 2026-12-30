"""Declare what can be used. Check the values that actually arrive."""

from dataclasses import replace
from decimal import Decimal

import pytest
from apps.sparring_partner.sandbox import STRONG_PROPOSAL
from apps.sparring_partner.scenarios import Office
from tests.protect_support import NOW, Tags, vault
from tests.test_judgment_answers import QUESTIONS, WIRE, Client, check
from tests.test_retrieval_gateway import chunk
from tests.test_supervisors import CASE, JUDGE

from causeway.contracts import FactCondition, Obligation
from causeway.contracts.judgment import ChoiceAnswer, ScoreAnswer
from causeway.errors import ConfigurationError, JudgmentUnavailable, PolicyDenied, ValidationFailed
from causeway.judgment import HostedSystemOne, OfflineSystemOne
from causeway.policy import Rule, RuleEffect, load_pack
from causeway.profiles import load_profile
from causeway.protect import TokenVault
from causeway.protect.detect import Detector, detect, links_in
from causeway.registry import ArgumentSpec, ArgumentType, CapabilityRegistry
from causeway.verify.falsify import FalsificationSuite, Falsifier, Severity, Verdict
from causeway.verify.roles import FalsificationSupervisor
from causeway.verify.supervisors import BoardOutcome, Position, SupervisorBoard
from guard_kit import (
    LEND,
    NOTICE,
    READ,
    Desk,
    MemoryStore,
    ToolLibrary,
    fields_only,
    tool_capabilities,
)


def test_record():
    hint = "Check the delivery status before you promise a date."
    data = {"customer": {"status": "gold", "delivery": "5 Elm Row"}, "hint": hint}
    for record in True, False:
        box = vault()
        box.view(hint, {})
        fields = {("customer", "status"), ("customer", "delivery")} if record else set()
        shown = box.view(data, {"customer": "phi"}, fields=fields).data
        assert (shown["hint"] == hint) == record
        assert bool(box.resolve_tree({"body": hint})[1]) != record
        assert "gold" not in box.view("gold", {}).data
        assert box.resolve_tree(shown)[0] == data


def test_collision():
    cards = ("4111 1111 1111 1111", "5500 0000 0000 0004")
    with pytest.raises(ValidationFailed, match=r"put protected values in rows"):
        vault().view(dict.fromkeys(cards, 1), {})
    rows = vault().view([{"card": card} for card in cards], {}).data
    assert rows == [{"card": "[withheld]"}] * 2


def test_shorthand():
    for text in ("Use (Ms. Moss/Mr. Vale).", "Open Mon.Tues/Wed only.", "Sat.Sun/Mon.Tue",
                 "Take 1 tab.Morning/evening.", "Bring ID.Passport/licence is fine."):
        assert not links_in({"text": text})
        assert all(hit.detector is not Detector.LINK for hit in detect(text))
    for link in ("dr.health/Dr.Moss", "https://Ms.Moss/Mr.Vale", "Mon.Tues/Wed?q=1"):
        assert links_in({"text": link})


@pytest.mark.parametrize("p", [.33, .333, .3333, .33333, .333333])
def test_rounding(p):
    row = dict(WIRE["s"], score=1.0, probabilities=dict.fromkeys("012", p))
    judge = HostedSystemOne(client=Client({"s": row}))
    assert judge.ask("x", {"s": QUESTIONS["s"]}).score("s").score == 1


def test_contradiction():
    for score, p in [(1.02, .33), (.99, .333333), (1.0003, .333433)]:
        with pytest.raises(JudgmentUnavailable):
            check(s=ScoreAnswer(score, dict.fromkeys("012", p), {}, .5))


def test_choice():
    for p in (.01, .5):
        check(c=ChoiceAnswer("left", {"left": p, "right": 1-p}, .9))


def board(judge):
    loss = Falsifier("f", "c", "q?", severity=Severity.BLOCKING)
    seat = FalsificationSupervisor(FalsificationSuite("s", "d", (loss,)))
    return SupervisorBoard([seat], min_confidence=.01).deliberate(CASE, judge)


def test_inconclusive():
    decision = board(OfflineSystemOne(noul_bias=-.1))
    assert decision.reports[0].verdict is Verdict.INCONCLUSIVE
    assert decision.verdicts[0].position is Position.CONCERN
    assert decision.outcome is BoardOutcome.REVIEW


def test_quiet():
    assert board(JUDGE).outcome is BoardOutcome.CLEAR


def test_claim():
    office = Office()
    try:
        _, state = office.session(dict(STRONG_PROPOSAL, claims={"claim 1": "Late"}))
        assert state.history == ["intake", "refuse"]
        assert state.data.get("reason") == "claim id: invalid spelling: use an id like c1"
    finally:
        office.platform.close()


@pytest.mark.parametrize("bad", [{"classification": "internal"}, {"updated_at": None},
                                 {"updated_at": NOW.replace(tzinfo=None)}],
                         ids=["class", "missing", "naive"])
def test_bad_page(bad):
    with pytest.raises(ConfigurationError, match=r"chunk\.(classification|updated_at):"):
        chunk(**bad)


def test_blank_page():
    with MemoryStore() as store:
        desk = Desk(store)
        run = desk.run()
        blank, page = (chunk(name, text=text, tenant=run.tenant)
                       for name, text in (("blank", ""), ("page", "drill")))
        for one in blank, page:
            desk.platform.retrieval.ingest(one)
        assert run.retrieve("drill").chunks == (page,)


@pytest.mark.parametrize("word,query", [("café", "cafe\u0301"), ("cafe\u0301", "café")])
def test_accent(word, query):
    with MemoryStore() as store:
        desk = Desk(store)
        run = desk.run()
        page = chunk(text=word, tenant=run.tenant)
        desk.platform.retrieval.ingest(page)
        assert run.retrieve(query).chunks == (page,)


READS = frozenset({"read_member"})
KEY = frozenset({Obligation.REQUIRE_IDEMPOTENCY_KEY})


def test_phone():
    phone = frozenset({"lending_phone"})
    allow = Rule("phone-lend", RuleEffect.ALLOW, purposes=phone,
                 capabilities=frozenset({"lend_tool"}))
    duty = Rule("phone-key", RuleEffect.REQUIRE, purposes=phone, obligations=KEY)
    with MemoryStore() as store:
        desk = Desk(store, rules=(allow, duty))
        assert desk.run().act("read_member", READ).output["tools_out"] == 2
        with pytest.raises(PolicyDenied):
            desk.run(purpose="lending_phone").act("read_member", READ)
        assert desk.run(purpose="lending_phone").act("lend_tool", LEND, key="one").verified
    with MemoryStore() as store, pytest.raises(ConfigurationError, match=r"a read never"):
        Desk(store, rules=(replace(duty, purposes=frozenset({"lending"})),))


def test_denied():
    labels = frozenset({"personal"})
    stop = Rule("no-personal", RuleEffect.DENY, capabilities=READS, labels=labels)
    ask = Rule("consent", RuleEffect.REQUIRE, capabilities=READS, labels=labels,
               facts=(FactCondition("personal_consent"),))
    with MemoryStore() as store:
        desk = Desk(store, rules=(stop, ask))
        assert desk.run().act("read_member", dict(READ, fields=["tools_out"])).output
        with pytest.raises(PolicyDenied):
            desk.run().act("read_member", dict(READ, fields=["name"]))
    with MemoryStore() as store, pytest.raises(ConfigurationError, match=r"personal_consent"):
        Desk(store, rules=(ask,))


def capability(name):
    return next(c for c in tool_capabilities(ToolLibrary()) if c.id == name)


def test_retired():
    read = capability("read_member")
    with pytest.raises(ConfigurationError, match=r"read_member.fields:.*name only outputs"):
        replace(read, outputs=read.outputs[:-1])


def test_packet():
    asked = []

    class Books(ToolLibrary):
        def fetch(self, request):
            if request.capability == "read_member":
                asked.append(request.fields)
            return super().fetch(request)

    review = Rule("read-vote", RuleEffect.REQUIRE, capabilities=READS,
                  obligations=frozenset({Obligation.REQUIRE_HUMAN_APPROVAL}),
                  facts=(FactCondition("address_confirmed"),))
    with MemoryStore() as store:
        desk = Desk(store, Books(), rules=(review,))
        _, pause = desk.approved("read_member", dict(READ, fields=["tools_out"]))
        packet = store.approval(pause.approval_id)[0].packet
        assert set(packet.releases) == {"tools_out"}
        assert set(desk.resume(pause).output) == {"tools_out"}
        assert desk.library.grants[-1].fields == {"tools_out"}
        assert asked and all(set(fields) == {"tools_out"} for fields in asked)


@pytest.mark.parametrize("bad", [60.0, True, Decimal("-1")])
def test_cap(bad):
    with pytest.raises(ConfigurationError, match=r"max_amount"):
        replace(capability("refund_deposit"), max_amount=bad)


def test_refund():
    with MemoryStore() as store:
        change = fields_only("refund_deposit", lambda c: replace(c, max_amount=Decimal("60")))
        desk = Desk(store, change=change)
        _, pause = desk.approved()
        assert desk.resume(pause).verified


def channel(words, multilingual):
    def change(cap):
        dest = replace(cap.arguments[1], choices=words, any_script=multilingual)
        return replace(cap, arguments=(cap.arguments[0], dest, cap.arguments[2]),
                       destinations=frozenset(words))
    return change


@pytest.mark.parametrize("words", [("télécopie",), ("letter", "télécopie")])
def test_bad_channel(words):
    with pytest.raises(ConfigurationError, match=r"channel.*any_script=True"):
        channel(words, False)(capability("send_notice"))


@pytest.mark.parametrize("word", ["letter", "télécopie"])
def test_channel(word):
    with MemoryStore() as store:
        change = fields_only("send_notice", channel((word,), not word.isascii()))
        desk = Desk(store, change=change)
        _, pause = desk.approved("send_notice", dict(NOTICE, channel=word))
        assert desk.resume(pause).verified


@pytest.mark.parametrize("kwargs", [{}, {"choices": ()}])
def test_empty(kwargs):
    state = ArgumentSpec("state", ArgumentType.ENUM, "State", **kwargs)
    cap = capability("lend_tool")
    with pytest.raises(ConfigurationError, match=r"state.choices:.*give a nonempty tuple"):
        replace(cap, arguments=(*cap.arguments, state))


def test_duplicate():
    cap = capability("lend_tool")
    registry = CapabilityRegistry([cap])
    second = replace(cap, version="2")
    with pytest.raises(ConfigurationError, match=r"use a fresh registry"):
        registry.register(second)
    assert CapabilityRegistry([second]).get(cap.id) == second


def fresh_pack(seconds):
    rule = {"id": "fresh", "effect": "require", "capabilities": ["read_member"],
            "facts": [{"name": "address_confirmed", "max_age_seconds": seconds}]}
    return load_pack({"name": "policy", "kind": "guardrail", "version": "1", "rules": [rule]})


def test_age():
    with pytest.raises(ConfigurationError, match=r"max_age.*100000"):
        fresh_pack(315360000001)


def test_daily():
    with MemoryStore() as store:
        desk = Desk(store, rules=fresh_pack(86400).rules)
        assert desk.run().act("read_member", READ).output


@pytest.mark.parametrize("name,ordinary,special", [
    ("government", "cui_basic", "law_enforcement"), ("financial", "npi", "mnpi"),
    ("healthcare", "phi", "phi.part2")])
def test_controls(name, ordinary, special):
    profile = load_profile(name)
    box = TokenVault(Tags(), "example", profile.labels)
    assert box.protect("sample", special) == "[withheld]"
    assert box.protect("sample", ordinary).startswith("[")
    assert box.protect("sample", ordinary) != "[withheld]"
    assert any("token" in c.mechanism and "withheld" in c.mechanism for c in profile.controls)


def test_refill():
    from apps.patient_access.scenarios import Clinic, refill_waits_for_prescriber

    clinic = Clinic()
    try:
        order = clinic.records.prescriptions["RX-3001"]
        assert order.refills_left == 2
        refill_waits_for_prescriber(clinic)
        assert order.refills_left == 1
        controls = clinic.platform.spec.profile.controls
        control = next(c for c in controls if c.id == "clinical.orders")
        assert "same dose" in control.mechanism and "one refill" in control.mechanism
    finally:
        clinic.platform.close()


def test_literal_field():
    box = vault()
    data = {"table": {"Robin Vale": 2}, "table.Robin Vale": "other", "memo": "Robin Vale"}
    shown = box.view(data, {"table": "phi", "table.Robin Vale": "phi"}, fields=data.keys())
    assert "Robin" not in shown.data["memo"]
    rows = {"customer": [{"status": "gold"}], "memo": "status"}
    view = vault().view(rows, {"customer": "phi"}, fields={("customer", "status")})
    assert view.data["memo"] == "status"


def test_mixed_places():
    check(s=ScoreAnswer(1.52, {"0": .121, "1": .235, "2": .644}, {}, .8))


def test_title_host():
    for link in ("Dr.Health/Dr.Moss", "Ms.Com/Mr.Vale", "https://Dr.Moss/Dr.Vale"):
        assert any(hit.detector is Detector.LINK for hit in detect(link))
        assert links_in({"text": link})


@pytest.mark.parametrize("bad", [{"owner": None}, {"resource": ["a"]}, {"text": None},
                                 {"label": []}, {"subject": False}])
def test_page_parts(bad):
    with pytest.raises(ConfigurationError, match=r"chunk"):
        chunk(**bad)


def test_removed():
    from causeway.contracts import operations
    from causeway.knowledge import MemoryPlane, RetrievalGateway
    from causeway.registry.models import ModelStatus

    assert not hasattr(RetrievalGateway, "_query")
    assert not hasattr(MemoryPlane, "_curate")
    assert not hasattr(ModelStatus, "IN_VALIDATION")
    assert not hasattr(FalsificationSupervisor, "subject_key")
    for name in ("Live", "ReleaseKey", "Deadline", "Observation", "StartEvidence", "Manifest"):
        assert not hasattr(operations, name)


def test_limited_menu():
    def restrict(cap):
        member, fields = cap.arguments
        menu = replace(fields, required=True, choices=("tools_out",))
        return replace(cap, arguments=(member, menu))

    ask = Rule("consent", RuleEffect.REQUIRE, capabilities=READS, labels=frozenset({"personal"}),
               facts=(FactCondition("personal_consent"),), obligations=KEY)
    with MemoryStore() as store:
        desk = Desk(store, rules=(ask,), change=fields_only("read_member", restrict))
        assert desk.run().act("read_member", dict(READ, fields=["tools_out"])).output


@pytest.mark.parametrize("role", ["clerk", "lead"])
def test_role_deny(role):
    from causeway.sdk import Platform

    labels = frozenset({"personal"})
    stop = Rule("no-personal", RuleEffect.DENY, capabilities=READS, labels=labels,
                principal_roles=frozenset({role}))
    ask = Rule("consent", RuleEffect.REQUIRE, capabilities=READS, labels=labels,
               facts=(FactCondition("personal_consent"),))
    if role == "lead":
        ask = replace(ask, principal_roles=stop.principal_roles)
    with MemoryStore() as store:
        spec = Desk(store).platform.spec
        pack, = spec.domain_packs
        for pair in (stop, ask), (ask, stop):
            new = replace(pack, rules=(*pack.rules, *pair))
            with Platform.build(replace(spec, roles=frozenset({"clerk", "lead"}), custody_role=None,
                                        domain_packs=(new,))):
                pass


def test_ambiguous_titles():
    for text in ("Use (Ms.Com/Mr.Vale).", "See (Dr.Health/Dr.Moss).", "(Ms.Moss/Mr.Vale)"):
        assert links_in({"body": text})
        assert any(hit.detector is Detector.LINK for hit in detect(text))


def test_greek():
    from unicodedata import normalize

    word = "\u03b1\u0345\u0301"
    test_accent(word, normalize("NFC", word))


def test_hidden_channel():
    for name in ("tel\rletter", "letter\0", "tel\u034fletter"):
        with pytest.raises(ConfigurationError, match=r"channel.*invisible"):
            channel((name,), True)(capability("send_notice"))


def test_public_read():
    from causeway.contracts.policy import Effect
    from causeway.contracts.risk import RiskTier
    from causeway.registry import OPEN, ArgumentBindings, OutputSpec
    from policy_kit import Case, engine
    from policy_kit import capability as make

    fields = ArgumentSpec("fields", ArgumentType.STRING_LIST, "columns", choices=("count",))
    cap = make(RiskTier(0), arguments=(fields,), bindings=ArgumentBindings(fields="fields"),
               outputs=(OutputSpec("count", OPEN), OutputSpec("name", "contact")))
    assert Case(capability=cap).decide(engine()).effect is Effect.DENY


def test_tenths():
    check(s=ScoreAnswer(1.0, dict.fromkeys("012", .3), {}, .5))


def test_output_names():
    from causeway.registry import OPEN, OutputSpec
    from causeway.registry.capability import CapabilityResult

    def result(intent, grant):
        return CapabilityResult(values, subject=intent.subject, tenant=intent.tenant)

    def declare(cap):
        outputs = tuple(OutputSpec(k, OPEN if k == "hint" else "personal") for k in values)
        return replace(cap, arguments=cap.arguments[:1], handler=result, outputs=outputs,
                       bindings=replace(cap.bindings, fields=None))

    hint = "Check the delivery status."
    for record in True, False:
        fields = {"delivery": "5 Elm Row", "status": "gold"}
        values = dict(fields if record else {"table": fields}, hint=hint)
        with MemoryStore() as store:
            run = Desk(store, change=fields_only("read_member", declare)).run()
            shown = run.act("read_member", READ).output
            assert (shown["hint"] == hint) == record
            assert "5 Elm Row" not in str(shown)

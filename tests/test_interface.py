"""The shared signatures, refusals and records of the public interface."""

from __future__ import annotations

from dataclasses import fields, replace
from datetime import UTC, datetime
from decimal import Decimal
from importlib import import_module
from inspect import Parameter, signature
from typing import Any, get_type_hints

import pytest

from causeway import contracts, gateway, policy, registry, sdk
from causeway.adapters.session import Session
from causeway.canonical import digest
from causeway.contracts import (
    ActionIntent,
    ActionStatus,
    CredentialGrant,
    DataClass,
    EvidencePacket,
    ExecutionReceipt,
    FactProvider,
    FactRequest,
    LimitCheck,
    PolicyDecision,
    Principal,
    PrincipalKind,
    ResultClass,
    RiskTier,
    Store,
)
from causeway.contracts.store import (
    COUNTS_TOWARD_LIMITS,
    HOLDS_KEY,
    SETTLED,
    TOLD_BY,
    StartConditions,
)
from causeway.errors import (
    AttenuationViolation,
    CapabilityNotRegistered,
    ConfigurationError,
    CredentialUnavailable,
    LimitReached,
)
from causeway.evidence import events
from causeway.gateway import COMMIT_STEPS, ENTRY_STEPS, LocalCredentialBroker, TransactionGuard
from causeway.gateway.model_gateway import ModelClient, ModelReply
from causeway.knowledge import SHARED, Chunk, MemoryPlane
from causeway.policy import PackKind, PolicyEngine, PolicyPack, Reason, Rule, RuleEffect
from causeway.profiles import Profile
from causeway.protect import Detector, check_egress
from causeway.registry import (
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityRegistry,
    CapabilityResult,
    ModelCard,
    ModelCatalog,
)
from causeway.registry.capability import ArgumentBindings, OutputSpec
from causeway.sdk import AgentRun, AppSpec, Platform
from causeway.stores import MemoryStore, codec
from guard_kit import CLERK, WORKLOAD, Desk

NOW = datetime(2026, 1, 1, tzinfo=UTC)
EMPTY = frozenset()


def test_exports() -> None:
    for package, module, names in [
        (contracts, "risk", "Touches FLOOR"),
        (contracts, "identity", "SignInVerifier"),
        (registry, "capability", "OPEN Text OutputSpec ArgumentBindings"),
        (registry, "models", "Validation"),
        (registry, "code", "CodeDigest code_digest"),
        (policy, "pack", "NoPerson"),
        (policy, "grounds", "ungrounded"),
        (gateway, "model_gateway", "ModelClient ModelReply"),
        (sdk, "speech", "When Statement Said StatementResolver"),
        (sdk, "report", "ReportLine RunReport"),
        (sdk, "release", "ReleaseProof"),
        (sdk, "app", "Daily MANY Many NOBODY Nobody"),
    ]:
        implementation = import_module(f"{package.__name__}.{module}")
        for name in names.split():
            assert name in package.__all__
            assert getattr(package, name) is getattr(implementation, name)
    import_module("causeway.failures.checks")


def test_choices() -> None:
    assert [(t.value, contracts.FLOOR[t]) for t in contracts.Touches] == [
        ("nothing", 1), ("record", 2), ("message", 3), ("money", 3),
        ("right", 3), ("care", 3), ("system", 3),
    ]
    assert list(registry.Text) == ["for_a_person", "search_words"]
    assert list(sdk.When) == ["done", "waiting", "not_done", "part_done", "unknown"]
    assert Detector.LINK == "link" and Detector.CREDENTIAL == "credential"
    for code in (
        "ungrounded_effect", "stale_code", "waiver_ended", "wrong_record", "grant_mismatch",
        "egress_class_refused", "link_not_allowed", "unproven_person", "unknown_tenant",
        "model_changed", "too_many_items", "duplicate_item", "stopped_part_way", "daily_runs",
        "daily_tokens", "no_such_action", "action_of_another", "wrong_outcome", "value_missing",
        "value_wrong_form", "stale_source", "source_not_reviewed", "reference_unresolved",
    ):
        assert Reason[code.upper()].value == code
    for error in LimitReached, CredentialUnavailable:
        assert error("message", reason_code="test").reason_code == "test"
        assert error("message").reason_code == error.reason_code
        assert signature(error).parameters["reason_code"].kind is Parameter.KEYWORD_ONLY


def test_events_and_steps() -> None:
    part = ActionStatus.PART_DONE
    assert part == ResultClass.PART_DONE == "part_done"
    assert all(part in states for states in (SETTLED, HOLDS_KEY, COUNTS_TOWARD_LIMITS))
    assert TOLD_BY[ActionStatus.STARTED, part] == events.ACTION_PART_DONE == "tool.action_part_done"
    for start in ActionStatus.UNKNOWN, ActionStatus.UNVERIFIED:
        assert TOLD_BY[start, part] == events.ACTION_RECONCILED
    assert events.ITEM_DONE == "tool.item_done"
    assert events.open_fields(events.ITEM_DONE) == {"index", "outcome", "duration_ms"}
    assert "waiver" in events.open_fields(events.ACTION_STARTED)
    assert {"code", "waivers", "waivers_ended", "proof", "waiting_under_other_build"} <= (
        events.open_fields(events.PLATFORM_STARTED)
    )
    assert ENTRY_STEPS[ENTRY_STEPS.index("match_subject") + 1] == "resolve_statement"
    assert COMMIT_STEPS[COMMIT_STEPS.index("run_handler") + 1] == "check_result"


def test_records() -> None:
    for cls, names in [
        (registry.CodeDigest, "declarations files packages python all"),
        (registry.Validation, "report_digest sample_size by on until"),
        (policy.NoPerson, "id capability owner reason until"),
        (sdk.Statement, "id version owner summary domain text about when slots channels "
                        "approval deliver limits"),
        (sdk.Said, "text for_agent action_id statement sources"),
        (sdk.ReportLine, "action_id capability summary outcome at capability_version "
                         "settled_by_person undo shared_return retried status"),
        (sdk.RunReport, "run_id lines all_done"),
        (sdk.Daily, "runs model_tokens"),
        (sdk.ReleaseProof, "app version profile code policy_digest parts not_here adapters "
                           "waivers lint_comments made_at causeway_version"),
        (CapabilityResult, "output external_ref disclosed subject tenant"),
    ]:
        assert list(signature(cls).parameters) == names.split()
        assert [f.name for f in fields(cls)] == names.split()
    statement = sdk.Statement("hello", "1", "team", "Say hello", "d", "Hello")
    assert statement.about is statement.approval is statement.deliver is None
    assert statement.when is sdk.When.DONE and statement.slots == {}
    assert statement.channels == {"reply"}
    assert statement.limits == ()
    assert sdk.Daily() == sdk.Daily(200, 5_000_000)
    assert get_type_hints(LimitCheck)["capability"] == str | None
    assert get_type_hints(gateway.CredentialBroker)["sandbox"] is bool
    assert LocalCredentialBroker.sandbox is True


def test_defaults() -> None:
    from causeway.required import UNSET

    for method, expected in [
        (OutputSpec, dict(label=UNSET)),
        (ArgumentSpec, dict(text=None, links=EMPTY, holds_address=False, resolves=None,
                            names_party=None)),
        (ArgumentBindings, dict(items=None)),
        (Capability, dict(touches=UNSET, risk_tier=None, max_items=None, destinations=None)),
        (CapabilityResult, dict(external_ref=None, disclosed=(), subject=None, tenant=None)),
        (ModelCard, dict(validation=None, serves=EMPTY, retired=False)),
        (ModelReply, dict(input_tokens=None, output_tokens=None, served_by=UNSET)),
        (Rule, dict(touches=EMPTY)),
        (PolicyPack, dict(no_person=())),
        (PolicyEngine, dict(retention_days=None, general_facts=EMPTY, covers_amount=EMPTY)),
        (PolicyDecision, dict(waiver=None, waiver_ends_at=None)),
        (Profile, dict(general_facts=EMPTY)),
        (FactRequest, dict(amount=None, currency=None)),
        (ActionIntent, dict(build="", item=None, item_index=None)),
        (ExecutionReceipt, dict(build="", items=None, items_done=None)),
        (CredentialGrant, dict(environment="")),
        (EvidencePacket, dict(links=())),
        (TransactionGuard, dict(build="", statements=None)),
        (Chunk, dict(tenant=UNSET, reviewed_until=None)),
        (check_egress, dict(run_class=DataClass.PUBLIC)),
        (AppSpec, dict(tenants=UNSET, statements=(), daily=sdk.Daily(), code_roots=())),
        (Platform.build, dict(sign_in=None, release=None, shares_store_with=EMPTY)),
        (Platform.begin, dict(capabilities=UNSET, subject=UNSET, constraints=None, budget=None,
                              emergency=None, run_id=None)),
        (Principal, dict(proof="")),
        (Session, dict(subject=UNSET, capabilities=UNSET, resources=None, destinations=None)),
        (Store.swap_run, dict(event=None, alive=None)),
        (StartConditions, dict(build=Parameter.empty, waiver_ends_at=Parameter.empty)),
        (AgentRun.say, dict(action=None, channel="reply", key=None)),
        (AgentRun.quote, dict(channel="reply", key=None)),
    ]:
        params = signature(method).parameters
        for name, default in expected.items():
            assert params[name].default == default, (method, name)
    assert all(p.kind == Parameter.KEYWORD_ONLY for p in signature(Capability).parameters.values())
    assert "compiled" not in signature(Capability).parameters
    assert "status" not in signature(ModelCard).parameters
    assert "free_text" not in signature(ArgumentSpec).parameters
    assert signature(ModelReply).parameters["served_by"].kind == Parameter.KEYWORD_ONLY
    assert "scope" not in signature(MemoryPlane.write).parameters


def test_methods() -> None:
    for method, before, after in [
        (registry.code_digest, "spec registry", "environment"),
        (Capability.class_for, "self destination", ""),
        (ModelCard.status_on, "self day", ""),
        (ModelClient.complete, "self model_id messages", "max_tokens"),
        (policy.ungrounded, "capabilities packs labels", "general covers_amount purposes"),
        (sdk.StatementResolver.resolve, "self intent", "now"),
        (contracts.SignInVerifier.verify, "self token", "now"),
        (sdk.RunReport.text, "self", ""),
        (AgentRun.say, "self statement", "action channel key"),
        (AgentRun.quote, "self citation", "channel key"),
        (AgentRun.report, "self", ""),
        (Platform.sign_in, "self token", ""),
        (Platform.begin, "self", "principal workload purpose capabilities subject constraints "
                                 "budget emergency run_id"),
        (Store.marks_since, "self tenant principal_id subject since", ""),
        (Store.stamp, "self app environment shares_with", ""),
        (Store.swap_run, "self run_id state", "was event alive"),
        (check_egress, "capability destination argument_labels run_labels run_class", ""),
    ]:
        params = signature(method).parameters
        assert list(params) == before.split() + after.split()
        assert all(params[n].kind == Parameter.KEYWORD_ONLY for n in after.split())
        assert all(params[n].kind == Parameter.POSITIONAL_OR_KEYWORD for n in before.split())
    assert signature(ModelClient.complete).parameters["max_tokens"].default is Parameter.empty


QUERY = ArgumentSpec("q", ArgumentType.STRING, "Query", text=registry.Text.SEARCH_WORDS,
                     max_length=80)
UNBOUNDED = ArgumentSpec("q", ArgumentType.STRING, "Query")


def read(**options: Any) -> Capability:
    return Capability(
        id="read", version="1", owner="team", domain="d", summary="Read",
        touches=options.pop("touches", contracts.Touches.NOTHING),
        arguments=options.pop("arguments", (QUERY,)),
        destinations=options.pop("destinations", registry.INSIDE),
        outputs=(OutputSpec("value", options.pop("label", "personal")),),
        handler=CapabilityResult, **options,
    )


def test_existing_digests() -> None:
    intent = ActionIntent("a", "r", "t", "read", "1", {}, "p", "u", "s")
    question = FactRequest("known", "t", "u", "read", "p", NOW)
    packet = EvidencePacket("Read", "read", RiskTier(1), {}, "p", "u", "ok", salt="s")
    person = Principal("u", PrincipalKind.HUMAN, "t")
    pack = PolicyPack("test", "1", PackKind.DOMAIN, (Rule("no", RuleEffect.DENY),), frozenset("d"))
    values = [
        intent.digest, intent.effect_digest, question.digest,
        CapabilityRegistry([read(risk_tier=RiskTier(1))]).digest,
        ModelCatalog([ModelCard("test", "1", "local")]).digest,
        packet.digest, digest(person), digest(codec.dumps((intent, packet, person))),
        pack.artifact_digest,
    ]
    assert values == [
        "sha256:e862aebc177b83b38f631f702c376f1965fb21dec53710bff9017920e97fb4a9",
        "sha256:933a9a549c5dcf8460909bfe98c7fa67971a2e7d217168aae85da184d7a6381d",
        "sha256:2a929393c62e0480d23065ad700f3e62a5073fb70c0f6b36cd0b16a077f102ff",
        "sha256:e790442ca7bf5f6bdc4c64f689f01ccebefa0cf68ea4644fcb5b0ab2ae18193b",
        "sha256:07a80b4cbb936ccfaa74fd2493d19ed24915d9bc7d70f003368c01347c12c7fb",
        "sha256:a19d2f68f2bf17d4762bd7d99bac00aa13d65e376311edb4dbe47261f9f3fc56",
        "sha256:f0afd2005feb4675c2b04badcc1b6b8b1447a9ca40273fe7ab6c192ec80c5e29",
        "sha256:260703c04ef53da9e57b02f60ec5964e04c02e94cb94948d6acb32448464b471",
        "sha256:89af3eeafd6245692bc3f7faae0951be80e7a9a8a285e21c6289e7df09faba5d",
    ]
    assert replace(intent, build="v").digest != intent.digest
    assert replace(intent, build="v").effect_digest == intent.effect_digest
    assert replace(packet, links=("example.org",)).digest != packet.digest
    assert replace(packet, bounds={"days": "minimum=1 maximum=7"}).digest != packet.digest
    assert digest(replace(person, proof="signed")) != digest(person)
    assert replace(intent, item="x", item_index=0).digest == intent.digest
    assert replace(question, amount=Decimal(0)).digest != question.digest
    assert replace(question, currency="USD").digest != question.digest


def test_required_choices() -> None:
    from causeway.required import UNSET, missing

    assert UNSET is not None
    with pytest.raises(TypeError):
        bool(UNSET)
    assert str(missing("test", "missing: write it")) == "test: missing: write it"
    desk = Desk(MemoryStore())
    spec = desk.platform.spec
    run = dict(principal=CLERK, workload=WORKLOAD, purpose="lending")
    for call, message in [
        (lambda: OutputSpec("email"),
         "output 'email': say who may read 'email': a label of the profile, or OPEN"),
        (lambda: read(touches=UNSET, arguments=(UNBOUNDED,)),
         "capability 'read': say what it touches: touches=Touches.NOTHING for a read, "
         "or one or more of RECORD, MESSAGE, MONEY, RIGHT, CARE, SYSTEM; "
         "'q' is a string with no pattern: give it a pattern if it is an id, "
         "or text=Text.FOR_A_PERSON with max_length if a person reads it"
        ". If it names a payee, give it a pattern"
        r". Examples: [a-z]{1,32}, PT-\d{1,12}."),
        (lambda: Chunk("c", "", "s", "1", "team", DataClass.PUBLIC, NOW),
         "chunk 'c': say whose document this is: tenant='...', or tenant=SHARED"),
        (lambda: AppSpec("demo", "1", spec.profile, spec.use_case, (), ()),
         "app 'demo': say which tenants may use it: tenants=frozenset({...}), or tenants=MANY"),
        (lambda: desk.platform.begin(**run),
         "begin: say what this run may use: capabilities=frozenset({...})"),
        (lambda: desk.platform.begin(**run, capabilities=EMPTY),
         "begin: say whom the run is about: subject='CUS-1001', or subject=NOBODY"),
        (lambda: Session(CLERK, WORKLOAD, "lending"),
         "session: say what this run may use: capabilities=frozenset({...})"),
        (lambda: Session(CLERK, WORKLOAD, "lending", capabilities=EMPTY),
         "session: say whom the run is about: subject='CUS-1001', or subject=NOBODY"),
        (lambda: ModelReply("text"),
         "model reply: say which model answered: served_by='...'"),
        (lambda: Platform.build(spec, credentials=object()),
         "credential broker: say whether it is for a sandbox: set sandbox=True or sandbox=False"),
        (lambda: Platform.build(spec, environment="production"),
         "production: in production a person comes from a sign-in: pass sign_in=YourVerifier()"),
        (lambda: Platform.build(spec, environment="production", sign_in=object()),
         "production: a release proof is missing: run `causeway gate --app ... --proof "
         "release.json` on this build and pass release='release.json'"),
    ]:
        with pytest.raises(ConfigurationError) as caught:
            call()
        if message.startswith("production:"):
            # Production reports every problem together.
            assert f"- {message}" in str(caught.value).splitlines()
        else:
            assert str(caught.value) == message
    cap = read(
        label=registry.OPEN, touches=contracts.Touches.NOTHING,
        arguments=(ArgumentSpec("q", ArgumentType.STRING, "Query", pattern="desk"),),
    )
    assert not cap.compiled and cap.risk_tier is RiskTier(1)
    assert cap.touches == frozenset({contracts.Touches.NOTHING})
    assert cap.outputs[0].said and cap.outputs[0].label is None
    assert cap.class_for("elsewhere") is DataClass.PUBLIC
    assert ModelReply("text", served_by="local").served_by == "local"
    desk.platform.begin(**run, capabilities=frozenset({"read_member"}), subject=sdk.NOBODY)


def test_unbuilt_operations() -> None:
    desk = Desk(MemoryStore())
    run = desk.run()
    spec = desk.platform.spec
    assert registry.code_digest(spec, desk.platform.registry).all
    assert ModelCard("test", "1", "local").status_on(NOW.date()) is registry.ModelStatus.UNVALIDATED
    assert not read().asks_a_person
    with pytest.raises(ConfigurationError, match="bind items"):
        read(max_items=2)
    address = ArgumentSpec("email", ArgumentType.STRING, "Email", pattern=r"\S+@\S+",
                           holds_address=True)
    assert address.holds_address
    with pytest.raises(CapabilityNotRegistered, match=r"say\.hello.*not registered"):
        run.say("hello")
    with pytest.raises(AttenuationViolation, match=r"does not hold.*say\.quote"):
        run.quote("source")
    report = run.report()
    assert not report.all_done and [line.summary for line in report.lines] == ["Refused"] * 2
    assert desk.run().report().lines == ()
    assert sdk.RunReport("run", (), False).text() == ""


def test_start_operations() -> None:
    desk = Desk(MemoryStore())
    spec = desk.platform.spec
    with pytest.raises(ConfigurationError, match="causeway gate"):
        Platform.build(spec, release="proof")
    with pytest.raises(ConfigurationError, match="sign_in=YourVerifier"):
        desk.platform.sign_in("token")
    assert isinstance(Platform.code_digest, property)
    desk.store.stamp(spec.name, "sandbox", EMPTY)
    assert desk.store.marks_since("t", "p", None, NOW) == (EMPTY, DataClass.PUBLIC)
    assert desk.store.swap_run("r", {}, was=None, alive="r")


def test_optional_provider_words() -> None:
    class Earlier:
        names = frozenset({"known"})

        def fetch(self, request: FactRequest) -> None:
            return None

    assert isinstance(Earlier(), FactProvider)


def test_new_declarations_keep_their_values() -> None:
    cap = read(
        touches={contracts.Touches.NOTHING},
        bindings=ArgumentBindings(destination="q"),
        destinations={"desk": DataClass.INTERNAL},
        arguments=(ArgumentSpec("q", ArgumentType.STRING, "To", pattern="desk"),),
    )
    assert cap.destinations == frozenset({"desk"})
    assert replace(cap, version="2").class_for("desk") is DataClass.INTERNAL
    value = replace(QUERY, text=registry.Text.FOR_A_PERSON)
    assert value.text is registry.Text.FOR_A_PERSON
    assert replace(value, text=None, pattern="desk").text is None
    card = ModelCard("test", "1", "local")
    proof = registry.Validation("digest", 1, "team", NOW.date(), NOW.date())
    other = replace(card, validation=proof, serves=frozenset({"local"}))
    assert ModelCatalog([card]).digest != ModelCatalog([other]).digest
    rule = Rule("no", RuleEffect.DENY, touches=frozenset({contracts.Touches.MONEY}))
    pack = PolicyPack("test", "1", PackKind.DOMAIN, (rule,), frozenset({"d"}))
    assert policy.load_pack(pack.to_document()) == pack


def test_run_class_reaches_egress(monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.gateway import transaction_guard
    from guard_kit import READ

    desk = Desk(MemoryStore())
    run = desk.run()
    desk.store.raise_run_class(run.run_id, DataClass.REGULATED)
    seen = []

    def observe(*args: Any, **kwargs: Any) -> None:
        seen.append(signature(check_egress).bind(*args, **kwargs).arguments["run_class"])
        check_egress(*args, **kwargs)

    monkeypatch.setattr(transaction_guard, "check_egress", observe)
    run.act("read_member", READ)
    assert seen == [DataClass.REGULATED]


def test_existing_field_lists() -> None:
    from causeway.canonical import canonical_json

    assert canonical_json(OutputSpec("value", registry.OPEN)) == '{"_label":null,"name":"value"}'
    assert canonical_json(OutputSpec("value", "email")) == '{"_label":"email","name":"value"}'
    assert '"text":"search_words"' in canonical_json(QUERY)
    assert '"touches":[]' in canonical_json(Rule("no", RuleEffect.DENY))
    assert '"served_by":"local"' in canonical_json(ModelReply("hello", served_by="local"))
    chunk = Chunk("c", "", "s", "1", "team", DataClass.PUBLIC, NOW, tenant=SHARED)
    assert '"tenant":"*"' in canonical_json(chunk)


def test_types_for_later_packages() -> None:
    hints = get_type_hints(Capability)
    assert hints["touches"] == frozenset[contracts.Touches]
    assert hints["risk_tier"] is RiskTier
    assert hints["destinations"] == frozenset[str] | None
    assert get_type_hints(ModelClient.complete)["max_tokens"] is int
    assert get_type_hints(contracts.SignInVerifier.verify)["return"] is Principal
    assert get_type_hints(sdk.StatementResolver.resolve)["return"] is str
    assert get_type_hints(Store.marks_since)["return"] == tuple[frozenset[str], DataClass]


def test_unavailable_options_are_not_lost() -> None:
    query = ArgumentSpec("q", ArgumentType.STRING, "Source", pattern=r"S-\d+",
                         resolves="source.exists")
    assert query.resolves == "source.exists"
    desk = Desk(MemoryStore())
    spec = desk.platform.spec
    assert ArgumentBindings(items="ids").items == "ids"
    assert ModelCard("test", "1", "local", retired=True).status is registry.ModelStatus.RETIRED
    assert Platform.build(replace(spec, daily=sdk.Daily(runs=1))).spec.daily.runs == 1
    with pytest.raises(ConfigurationError, match="code_roots"):
        registry.code_digest(replace(spec, code_roots=(object(),)), desk.platform.registry)
    with pytest.raises(ConfigurationError, match="give a Statement with an id other than quote"):
        Platform.build(replace(spec, statements=(object(),)))


def test_start_options() -> None:
    spec = Desk(MemoryStore()).platform.spec
    with pytest.raises(ConfigurationError, match="sign_in=YourVerifier"):
        Platform.build(spec, sign_in=object())
    with Platform.build(spec, shares_store_with=frozenset({"other"})) as platform:
        assert platform.spec == spec
    session = Session(
        CLERK, WORKLOAD, "lending", capabilities=frozenset({"read_member"}), subject="M-1001",
        resources=EMPTY, destinations=EMPTY,
    )
    assert session.resources == session.destinations == EMPTY


def test_a_client_that_requires_the_new_keyword_gets_the_reservation() -> None:
    from test_model_gateway import card, gateway, run, vault

    class Client:
        def complete(self, model_id: str, messages: Any, *, max_tokens: int) -> ModelReply:
            assert max_tokens == 1000
            return ModelReply("done", 3, 1, served_by=model_id)

    models, store, _ = gateway(card("writer"))
    reply = models.complete(run(), vault(), "writer", Client(), [], {})
    assert reply.served_by == "writer"
    assert store.types() == ["model.called", "model.answered"]


@pytest.mark.parametrize("text", registry.Text)
def test_prose(text: registry.Text) -> None:
    from tests.protect_support import LABELS

    from causeway.protect import ProtectionRefused, check_arguments, imply_labels

    arg = ArgumentSpec("q", ArgumentType.STRING, "Query", pattern=".*", text=text, max_length=100)
    cap = read(arguments=(arg,))
    with pytest.raises(ProtectionRefused, match="not_permitted") as caught:
        check_arguments(cap, {"q": "219-09-9999"}, {}, LABELS)
    assert caught.value.reason_code == "label_not_accepted"
    labelled = read(arguments=(replace(arg, accepts_labels=frozenset({"phi"})),))
    assert not imply_labels(labelled, {"q": "hello"}, {})
    for pattern in (".*", None):
        declared = read(arguments=(replace(arg, pattern=pattern),))
        assert declared.normalise({"q": "hello there"}) == {"q": "hello there"}


def test_replace_prose() -> None:
    plain = replace(QUERY, text=None, pattern="desk")
    for text in registry.Text:
        explicit = replace(plain, text=text)
        assert replace(explicit, pattern=None).text is text
        assert digest(explicit) != digest(plain)
        cleared = replace(explicit, text=None)
        assert cleared == plain
        assert digest(cleared) == digest(plain)


def test_output_choice() -> None:
    public = OutputSpec("x", registry.OPEN)
    assert public.label is None and public.said
    assert replace(public, name="y").said
    assert digest(replace(public)) == digest(public)
    protected = replace(public, label="phi")
    assert protected.said and protected.label == "phi"
    assert digest(protected) != digest(public)
    assert replace(protected, label=registry.OPEN) == public
    for call in (lambda: OutputSpec("x", None), lambda: replace(public, label=None)):
        with pytest.raises(ConfigurationError) as caught:
            call()
        assert str(caught.value) == (
            "output 'x': say who may read 'x': a label of the profile, or OPEN"
        )


@pytest.mark.parametrize(
    "touches", ["money", None, set(), {"money"}, [contracts.Touches.MONEY, []]]
)
def test_bad_touches(touches: Any) -> None:
    with pytest.raises(ConfigurationError) as caught:
        read(arguments=(UNBOUNDED,), touches=touches)
    assert str(caught.value) == (
        "capability 'read': say what it touches: touches=Touches.NOTHING for a read, "
        "or one or more of RECORD, MESSAGE, MONEY, RIGHT, CARE, SYSTEM; "
        "'q' is a string with no pattern: give it a pattern if it is an id, "
        "or text=Text.FOR_A_PERSON with max_length if a person reads it"
        ". If it names a payee, give it a pattern"
        r". Examples: [a-z]{1,32}, PT-\d{1,12}."
    )


def partial_receipt(run: AgentRun) -> ExecutionReceipt:
    from guard_kit import READ

    return replace(
        run.act("read_member", READ), result_class=ResultClass.PART_DONE, items_done=2, items=5
    )


def test_partial_resume(monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.adapters.tools import dispatch, resume
    from guard_kit import READ

    run = Desk(MemoryStore()).run()
    receipt = partial_receipt(run)
    monkeypatch.setattr(TransactionGuard, "resume", lambda *a, **kw: receipt)
    monkeypatch.setattr(AgentRun, "act", lambda *a, **kw: receipt)
    for result in resume(run, receipt.action_id), dispatch(run, "read_member", READ, "call"):
        assert result["status"] == "part_done"
        assert (result["items_done"], result["items"]) == (2, 5)
        assert result["action_id"] == receipt.action_id


def test_partial_bench() -> None:
    from causeway.conformance.bench import Bench

    receipt = partial_receipt(Desk(MemoryStore()).run())
    outcome = Bench._outcome(receipt.run_id, lambda: receipt)
    assert outcome.kind == "part_done"
    assert "part" in outcome.says()


def test_partial_mcp(monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.adapters import mcp

    monkeypatch.setattr(mcp, "MAX_MESSAGE", 1000)
    result = {"status": "part_done", "items": 5, "items_done": 2, "output": {"x": "x" * 500}}
    sent = mcp._tool_result(result)["structuredContent"]
    assert "part" in sent["next"].lower()
    assert "part_done" in mcp._INSTRUCTIONS


def test_session_keywords() -> None:
    for args in (EMPTY, "subject"), ("subject", EMPTY):
        with pytest.raises(TypeError):
            Session(CLERK, WORKLOAD, "purpose", *args)
    for name in "capabilities", "subject":
        assert signature(Session).parameters[name].kind is Parameter.KEYWORD_ONLY


def test_client_ceiling() -> None:
    from types import SimpleNamespace

    from causeway.gateway.model_gateway import ModelUnavailable
    from test_model_gateway import card, gateway, run, vault

    def optional(model: str, messages: Any, max_tokens: int = 10) -> ModelReply:
        assert max_tokens == 99
        return ModelReply("ok", served_by=model)

    def keywords(model: str, messages: Any, **options: Any) -> ModelReply:
        assert options == {"max_tokens": 99}
        return ModelReply("ok", served_by=model)

    def positional(model: str, messages: Any, max_tokens: int = 10, /) -> ModelReply:
        pytest.fail("called without the ceiling")

    def variadic(model: str, messages: Any, *max_tokens: int) -> ModelReply:
        pytest.fail("called without the ceiling")

    models, store, _ = gateway(card("writer", max_call_tokens=99))
    for client in optional, keywords:
        reply = models.complete(run(), vault(), "writer", SimpleNamespace(complete=client), [], {})
        assert reply.text == "ok"
    for client in positional, variadic:
        with pytest.raises(ModelUnavailable, match=r"failed \(TypeError\)") as error:
            models.complete(run(), vault(), "writer", SimpleNamespace(complete=client), [], {})
        assert error.value.detail == "TypeError"
        assert store.types()[-1] == "model.refused"


def test_reply_json() -> None:
    import json
    from dataclasses import asdict

    with pytest.raises(ConfigurationError, match="say which model answered: served_by="):
        ModelReply("ok", served_by="")
    reply = ModelReply("ok", served_by="local")
    assert reply.served_by == "local"
    assert json.loads(json.dumps(asdict(reply)))["served_by"] == "local"
    assert digest(reply) == digest(ModelReply(**asdict(reply)))
    assert digest(reply) != digest(replace(reply, served_by="other"))


def test_foreign_metadata() -> None:
    from dataclasses import dataclass, field

    from causeway.canonical import canonical_json

    @dataclass
    class Foreign:
        a: int = field(default=1, metadata={"omit_default": True})
        b: int = field(default=2, metadata={"omit_if": lambda _: True})

    assert canonical_json(Foreign()) == '{"a":1,"b":2}'


def test_partial_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    from argparse import Namespace
    from types import SimpleNamespace

    from causeway.cli import act

    run = Desk(MemoryStore()).run()
    receipt = partial_receipt(run)
    record = run.platform.store.action(receipt.action_id)
    target = SimpleNamespace(built=True, platform=lambda *_: run.platform)
    monkeypatch.setattr(act, "load_app", lambda _: target)
    monkeypatch.setattr(MemoryStore, "actions", lambda *a, **kw: [record])
    monkeypatch.setattr(TransactionGuard, "reconcile", lambda *a: receipt)
    args = Namespace(
        app="test", by=None, reason=None, recover=False, mark_unknown=False,
        store=None, key_file=None, action=[],
    )
    answer = act.reconcile(args)
    assert answer.data["actions"][0]["result"] == "part done (2 of 5)"
    assert "part done (2 of 5)" in answer.text


def test_workflow_exports() -> None:
    from causeway import runtime

    for name in ("Workflow", "Step", "StepOutcome", "WorkflowRunner", "RunStatus"):
        assert name in sdk.__all__
        assert getattr(sdk, name) is getattr(runtime, name)

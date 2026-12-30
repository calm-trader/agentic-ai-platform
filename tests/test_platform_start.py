"""What a platform writes down when it starts, and when it refuses to."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from causeway.authority.signer import HmacSigner
from causeway.contracts.evidence import EventDomain
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import WorkloadIdentity
from causeway.contracts.risk import Touches
from causeway.contracts.store import EventDraft
from causeway.errors import (
    ApprovalRequired,
    ConfigurationError,
    ContractViolation,
    ProfileViolation,
)
from causeway.evidence import events
from causeway.judgment import CountingJudge, OfflineSystemOne
from causeway.policy.pack import NoPerson, Rule, RuleEffect, compose
from causeway.registry.capability import CapabilityRegistry
from causeway.registry.models import ModelCard, ModelCatalog, ModelKind, Validation
from causeway.sdk import Platform, ReleaseProof
from causeway.sdk.app import AppSpec, Sample
from causeway.stores import MemoryStore, SqliteStore
from guard_kit import CLERK, LEAD, REFUND, ToolLibrary, tool_capabilities

SIGNER = HmacSigner({"k1": bytes(range(32))}, "k1")
SOURCE = os.pathsep.join((str(Path(__file__).parent), str(Path(__file__).parents[1] / "src")))


def build() -> AppSpec:
    """A declared read and a refund that needs a lead's approval."""
    from test_begin_required import small_app

    spec = small_app()
    read, = spec.capabilities
    library = ToolLibrary()
    pay = next(c for c in tool_capabilities(library) if c.id == "refund_deposit")
    pay = replace(pay, domain=read.domain, conflicts_with=frozenset())
    allow = Rule("service", RuleEffect.ALLOW, capabilities=frozenset({read.id, pay.id}))
    return replace(
        repacked(spec, rules=(allow,)), tenants=frozenset({CLERK.tenant}),
        capabilities=(read, pay), fact_providers=(library,),
        samples=(
            Sample(read.id, {"id": "C-1"}, CLERK, "customer_service"),
            Sample(pay.id, REFUND, CLERK, "customer_service"),
        ),
    )


def starts(store: Any) -> list[dict[str, Any]]:
    return [
        dict(e.payload) for e in store.events() if e.event_type == events.PLATFORM_STARTED
    ]


def repacked(spec: AppSpec, **changes: Any) -> AppSpec:
    first, *rest = spec.domain_packs
    return replace(spec, domain_packs=(replace(first, **changes), *rest))


def test_output_choices_at_build() -> None:
    from causeway.registry import OPEN, OutputSpec
    from test_begin_required import small_app

    spec = small_app()
    read, = spec.capabilities
    read = replace(read, outputs=(OutputSpec("case_status", "OPEN"), OutputSpec("help_url", OPEN)))
    with pytest.raises(ProfileViolation) as caught:
        Platform.build(replace(spec, capabilities=(read,)))
    assert str(caught.value) == (
        "orders cannot start under general:\n- "
        "capability 'order.read', output 'case_status': unknown label 'OPEN': "
        "say who may read it with "
        "label='personal' (Data about an identifiable person), "
        "label='payment_card' (Payment card number), "
        "label='bank_account' (Bank account or routing number), "
        "label='credential' (Password, key, session token or card security code), "
        "label='secret' (Business secret, such as an unannounced deal or a formula), "
        "or label=OPEN (anyone the agent talks to may read it)"
    )


def test_a_start_says_what_is_in_force() -> None:
    store, spec = MemoryStore(), build()
    platform = Platform.build(spec, store=store)
    (event,) = store.events()
    pack = compose(spec.profile.guardrails, *spec.domain_packs)
    assert (event.event_type, event.run_id) == (events.PLATFORM_STARTED, events.PLATFORM)
    assert event.payload["profile"] == spec.profile.id
    assert event.payload["profile_version"] == spec.profile.version
    assert event.payload["environment"] == "sandbox"
    assert event.payload["policy_version"] == platform.policy.version == pack.label
    assert event.payload["policy_digest"] == pack.artifact_digest
    assert event.payload["policy_packs"] == [
        f"{p.label}={p.artifact_digest}" for p in (spec.profile.guardrails, *spec.domain_packs)
    ]
    assert event.payload["registry_digest"] == platform.registry.digest
    assert event.payload["judge_offline"] is True
    store.verify()


def test_each_start_is_on_the_record_also_after_a_restart(
    tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    for expected in (1, 2):
        store = open_store(tmp_path / "store.db")
        Platform.build(build(), store=store, signer=SIGNER)
        assert len(starts(store)) == expected
        store.close()


@pytest.mark.parametrize("extra_pack", [False, True])
def test_a_changed_pack_needs_a_new_version(
    tmp_path: Path, extra_pack: bool, open_store: Callable[[Path], SqliteStore]
) -> None:
    """Also when another pack comes along with it, so that the joined label is new."""
    store, spec = open_store(tmp_path / "store.db"), build()
    Platform.build(spec, store=store, signer=SIGNER)
    before = store.head()
    changed = repacked(spec, description="other words")
    if extra_pack:
        more = replace(spec.domain_packs[0], name="more", rules=(), owns_domains=frozenset({"x"}))
        changed = replace(changed, domain_packs=(*changed.domain_packs, more))
    with pytest.raises(ConfigurationError, match="needs a new version"):
        Platform.build(changed, store=store, signer=SIGNER)
    assert store.head() == before, "a start that was refused did not happen"
    Platform.build(repacked(changed, version="2099.1"), store=store, signer=SIGNER)
    # Going back is allowed: the old label still means the old rules.
    Platform.build(replace(spec, version="1.0.1"), store=store, signer=SIGNER)
    assert len(starts(store)) == 3


def test_the_store_itself_holds_the_label_to_its_rules() -> None:
    """So two processes that start at once cannot both pass the check."""
    store = MemoryStore()

    def start(*packs: str) -> None:
        store.append(
            EventDraft(
                domain=EventDomain.POLICY,
                event_type=events.PLATFORM_STARTED,
                run_id=events.PLATFORM,
                tenant=events.PLATFORM,
                actor="platform",
                payload={"policy_packs": list(packs)},
            )
        )

    start("a@1=aa", "b@1=bb")
    start("a@1=aa")
    start("a@2=cc", "b@1=bb")
    with pytest.raises(ContractViolation):
        start("c@1=dd", "b@1=xx")
    assert len(store.events()) == 3


def production_spec() -> AppSpec:
    """Keep the registered read. The sandbox refund uses an unregistered library."""
    spec = build()
    read = spec.capabilities[0]
    allow = Rule("service", RuleEffect.ALLOW, capabilities=frozenset({read.id}))
    return replace(repacked(spec, rules=(allow,)), capabilities=(read,), samples=spec.samples[:1])


@pytest.fixture(params=[production_spec, build], ids=["read", "mixed"])
def production_app(request: pytest.FixtureRequest) -> AppSpec:
    return request.param()


def test_a_platform_that_does_not_meet_its_profile_records_no_start(
    production_app: AppSpec,
) -> None:
    store = MemoryStore()
    with pytest.raises(ProfileViolation, match="the store does not survive a restart"):
        Platform.build(production_app, store=store, environment="production")
    assert store.events() == ()


def judge_card() -> ModelCard:
    return ModelCard(
        "judge-7", "1", "example", validation=Validation("check", 1, "lab", date.min, date.max),
        kind=ModelKind.SYSTEM_ONE,
        serves=frozenset({"judge-7"}), max_call_tokens=1000,
    )


class Renamed(OfflineSystemOne):
    """The stand-in in other clothes."""


@pytest.mark.parametrize(
    "judge",
    [
        None,
        OfflineSystemOne(),
        OfflineSystemOne(model_id_value="judge-7"),
        Renamed(model_id_value="judge-7"),
        CountingJudge(OfflineSystemOne(model_id_value="judge-7")),
    ],
)
def test_production_refuses_the_offline_judge_under_any_name(
    judge: Any, production_app: AppSpec,
) -> None:
    spec = production_app
    with pytest.raises(ProfileViolation) as refused:
        Platform.build(
            spec,
            environment="production",
            judge=judge,
            judge_model_id="judge-7",
            catalog=ModelCatalog([judge_card()]),
        )
    assert "stand-in, whatever name" in str(refused.value)


def test_a_judge_that_is_named_must_be_given() -> None:
    with pytest.raises(ProfileViolation, match="no judge was given"):
        Platform.build(build(), judge_model_id="judge-7", catalog=ModelCatalog([judge_card()]))


CHANGES: dict[str, Callable[[Any], Any]] = {
    "version": lambda c: replace(c, version="99"),
    "summary": lambda c: replace(c, summary="Something else"),
    "labels": lambda c: replace(c, labels=c.labels | {"another"}),
    "handler": lambda c: replace(c, handler=lambda intent, grant: None),
    "arguments": lambda c: replace(c, arguments=(replace(c.arguments[0], description="x"),
                                                 *c.arguments[1:])),
}


@pytest.mark.parametrize("change", CHANGES)
def test_the_registry_digest_sees_a_changed_declaration(change: str) -> None:
    first, *rest = build().capabilities
    given = CapabilityRegistry([first, *rest]).digest
    assert CapabilityRegistry([*rest, first]).digest == given, "order means nothing"
    assert CapabilityRegistry([CHANGES[change](first), *rest]).digest != given


def test_the_registry_digest_is_the_same_in_every_process() -> None:
    """Sets and callbacks differ from process to process when they are printed as is."""
    code = (
        "from test_platform_start import build\n"
        "from causeway.registry.capability import CapabilityRegistry\n"
        "print(CapabilityRegistry(build().capabilities).digest)"
    )
    told = {
        subprocess.run(
            [sys.executable, "-c", code],
            env=os.environ | {"PYTHONHASHSEED": seed, "PYTHONPATH": SOURCE},
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        for seed in ("1", "2", "3")
    }
    assert told == {CapabilityRegistry(build().capabilities).digest}


def test_the_registry_digest_keeps_amounts_exact() -> None:
    bounded = [c for c in build().capabilities if c.max_amount is not None]
    for capability in bounded:
        other = replace(capability, max_amount=Decimal(str(capability.max_amount)) + 1)
        assert CapabilityRegistry([other]).digest != CapabilityRegistry([capability]).digest


# -- the key behind every idempotency key ------------------------------------------

KEY, TAG = bytes(range(32)), bytes(range(32, 64))


def pay_once(platform: Platform, signed_in: datetime) -> str:
    """Refund under one key, as a client would after each restart."""
    _, act = platform.spec.samples
    run = platform.begin(
        principal=replace(act.principal, authenticated_at=signed_in),
        workload=WorkloadIdentity("test", "1", "test", attested=True),
        purpose=act.purpose,
        capabilities=frozenset({act.capability}),
        subject=act.subject,
    )
    try:
        return run.act(act.capability, act.arguments, key="k").result_class.value
    except ApprovalRequired as pause:
        approver = replace(LEAD, authenticated_at=signed_in)
        item = platform.approvals.look(
            pause.approval_id, reader=approver, reason="to decide"
        )
        platform.approvals.vote(
            approval_id=item.approval_id,
            approver=approver,
            outcome=DecisionOutcome.APPROVED,
            packet_digest=item.packet_digest,
            now=platform.clock(),
        )
        return platform.guard.resume(
            pause.action_id, run_id=pause.run_id, caller=run.delegation
        ).result_class.value


def test_a_durable_store_needs_a_key_that_lasts(
    tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    store = open_store(tmp_path / "store.db")
    for signer in (None, HmacSigner()):
        with pytest.raises(ProfileViolation, match="Pass the same key at each start"):
            Platform.build(build(), store=store, signer=signer)
    assert store.events() == ()
    Platform.build(build())  # in memory both end together


def test_a_rotated_signing_key_still_recognises_old_keys(
    tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    store = open_store(tmp_path / "store.db")
    old = HmacSigner({"k1": KEY}, "k1", tag_key=TAG)
    platform = Platform.build(build(), store=store, signer=old)
    assert pay_once(platform, datetime.now(UTC)) == "success"
    rotated = HmacSigner({"k1": KEY, "k2": KEY[::-1]}, "k2", tag_key=TAG)
    platform = Platform.build(build(), store=store, signer=rotated)
    assert pay_once(platform, datetime.now(UTC)) == "duplicate"
    # Also when the old signing key is gone altogether.
    fresh = HmacSigner({"k3": TAG[::-1]}, "k3", tag_key=TAG)
    platform = Platform.build(build(), store=store, signer=fresh)
    assert pay_once(platform, datetime.now(UTC)) == "duplicate"


def test_another_tag_key_does_not_start(
    tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    store = open_store(tmp_path / "store.db")
    Platform.build(build(), store=store, signer=HmacSigner({"k1": KEY}, "k1", tag_key=TAG))
    before = store.head()
    for other in (
        HmacSigner({"k1": KEY}, "k1"),
        HmacSigner({"k1": KEY}, "k1", tag_key=TAG[::-1]),
    ):
        with pytest.raises(ConfigurationError, match="would not recognise a repeat"):
            Platform.build(build(), store=store, signer=other)
    assert store.head() == before


def test_a_store_of_0_2_is_refused(tmp_path: Path) -> None:
    import sqlite3

    path = tmp_path / "old.db"
    SqliteStore(path).close()
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 5")
    db.close()
    with pytest.raises(ConfigurationError, match="settle what is open, export the evidence"):
        SqliteStore(path).close()


def proof_for(spec: AppSpec, registry: CapabilityRegistry | None = None) -> ReleaseProof:
    """A passing report for the declarations and files in this test."""
    import causeway
    from causeway.conformance.assessment import Result, exceptions_for
    from causeway.registry import code_digest
    from causeway.sdk.release import inventory
    from store_helpers import NOW

    code = code_digest(spec, registry or CapabilityRegistry(spec.capabilities))
    pack = compose(spec.profile.guardrails, *spec.domain_packs)
    expected = frozenset(inventory(spec))
    closed = dict.fromkeys(exceptions_for(spec), "no reachable fact in this fixture")
    active = any(k.part == "controls" and k.id not in closed for k in expected)
    results = tuple(
        Result(key, "not_applicable", "no applicable controls", "automatic")
        if key.part == "release" and key.id == "controls" and not active else
        Result(key, "not_applicable", "no input supplied", "automatic")
        if key.part == "release" and key.id in {"policy", "evidence", "adapters"}
        else Result(key, "not_applicable", closed[key.id], "explicit")
        if key.part == "controls" and key.id in closed
        else Result(key, "pass", "fixture", scope="app" if key.id == "conformance" else "")
        for key in sorted(expected)
    )
    return ReleaseProof(
        spec.name, spec.version, f"{spec.profile.id}@{spec.profile.version}", code,
        pack.artifact_digest, {r.key.id: r.state for r in results if r.key.part == "release"},
        closed, "not_applicable", tuple(w.id for w in pack.no_person), (), NOW,
        causeway.__version__, expected, results,
    )


@pytest.fixture
def site() -> tuple[AppSpec, ReleaseProof, dict[str, Any]]:
    from store_helpers import NOW, PERSON
    from test_begin_required import small_app
    from test_reported_failures import LibraryBroker

    class Login:
        def verify(self, token: str, *, now: datetime) -> Any:
            assert token == "ticket" and now == NOW
            return PERSON

    spec = small_app()
    needs = replace(
        spec.profile.requirements, durable_store=False, asymmetric_signer=False,
        forbid_offline_judge=False,
    )
    spec = replace(spec, profile=replace(spec.profile, requirements=needs))
    return spec, proof_for(spec), dict(
        can_read_packet=lambda reader, queue, tenant: reader.tenant == tenant,
        sign_in=Login(), credentials=LibraryBroker(), environment="production", clock=lambda: NOW
    )


def test_production_reads_files_again_after_conformance(
    site: Any, tmp_path: Path, production_app: AppSpec,
) -> None:
    from causeway.conformance.runner import run_conformance

    spec, _, options = site
    helper = tmp_path / "helper.py"
    helper.write_text("value = 1\n")
    spec = replace(production_app, profile=spec.profile, code_roots=(tmp_path,))
    proof = proof_for(spec)
    with Platform.build(spec, release=proof, **options) as platform:
        assert run_conformance(platform, only=()).ok
    helper.write_text("value = 2\n")
    with pytest.raises(ProfileViolation, match=r"helper\.py"):
        Platform.build(spec, release=proof, **options)


def test_production_needs_a_proof_for_this_code(site: Any) -> None:
    spec, proof, options = site
    code = replace(
        proof.code, files={**proof.code.files, "orders.py": "old"},
        packages=dict.fromkeys(proof.code.packages, "old"), python="other",
    )
    with pytest.raises(ProfileViolation) as caught:
        Platform.build(spec, **options, release=replace(proof, code=code, policy_digest="other"))
    message = str(caught.value)
    for word in (
        "orders.py", "packages", min(proof.code.packages), "Python", "policy", "causeway gate",
    ):
        assert word in message


@pytest.mark.parametrize("part,state", [
    ("lint", "skipped"), ("controls", "open"), ("conformance", "skipped"),
    ("evidence", "fail"), ("policy", "could not run"),
])
def test_an_open_condition_is_no_proof(site: Any, part: str, state: str) -> None:
    spec, proof, options = site
    proof = replace(proof, parts=proof.parts | {part: state})
    with pytest.raises(ProfileViolation, match=part):
        Platform.build(spec, **options, release=proof)


def test_a_test_tool_in_the_proof_is_no_difference(site: Any, tmp_path: Path) -> None:
    from causeway.canonical import canonical_json

    spec, proof, options = site
    extra = replace(proof.code, packages={**proof.code.packages, "tests": "3"}, all="other")
    path = tmp_path / "release.json"
    path.write_text(canonical_json(replace(proof, code=extra)))
    platform = Platform.build(spec, **options, release=path)
    assert platform.code_digest == proof.code
    assert platform.guard._build == proof.code.all
    (start,) = starts(platform.store)
    assert "policy=not_applicable" in start["proof"] and "evidence=not_applicable" in start["proof"]
    assert len(start["code"]) == 3
    path.write_text('{"app": "orders", "app": "other"}')
    with pytest.raises(ProfileViolation, match="causeway gate"):
        Platform.build(spec, **options, release=str(path))


def test_sandbox_broker_in_production(site: Any) -> None:
    from causeway.gateway.credentials import LocalCredentialBroker

    spec, _, _ = site
    with pytest.raises(ProfileViolation) as caught:
        Platform.build(spec, environment="production", credentials=LocalCredentialBroker())
    for word in ("sign_in=YourVerifier()", "release='release.json'", "credentials=YourBroker()"):
        assert word in str(caught.value)


@pytest.mark.parametrize("kind", [
    "local", "inherited", "alias", "bench", "bench_child", "testing", "mixin",
])
def test_a_flag_cannot_make_a_production_broker(site: Any, kind: str) -> None:
    from causeway.conformance.bench import CountingBroker
    from causeway.gateway.credentials import LocalCredentialBroker
    from test_reported_failures import LibraryBroker

    class Inherited(LocalCredentialBroker):
        sandbox = False

    class Alias(Inherited):
        mint = LocalCredentialBroker.mint

    class Child(CountingBroker):
        sandbox = False

    class Testing(LibraryBroker):
        __module__ = "causeway.testing"

    class Mixed(LibraryBroker, LocalCredentialBroker):
        pass

    broker: Any = {
        "local": LocalCredentialBroker(), "inherited": Inherited(), "alias": Alias(),
        "bench": CountingBroker(), "bench_child": Child(), "testing": Testing(), "mixin": Mixed(),
    }[kind]
    spec, proof, options = site
    broker.sandbox = False
    with pytest.raises(ProfileViolation) as caught:
        Platform.build(spec, **(options | {"credentials": broker}), release=proof)
    assert str(caught.value) == (
        "orders cannot start under general:\n- "
        "production: a site credential broker is required: implement Broker.mint in "
        "production.py from `causeway init` and pass credentials=YourBroker()"
    )


def test_a_site_can_supply_its_own_mint(site: Any) -> None:
    from types import SimpleNamespace

    from causeway.gateway.credentials import LocalCredentialBroker
    from test_reported_failures import LibraryBroker

    class OwnBroker(LocalCredentialBroker):
        sandbox = False

        def mint(self, **request: Any) -> Any:
            return LibraryBroker().mint(**request)

    spec, proof, options = site
    for broker in (OwnBroker(), SimpleNamespace(sandbox=False, mint=LibraryBroker().mint)):
        platform = Platform.build(spec, **(options | {"credentials": broker}), release=proof)
        assert platform.guard._credentials is broker


def test_a_store_of_another_environment(site: Any) -> None:
    spec, proof, options = site
    store = MemoryStore()
    Platform.build(spec, **options, store=store, signer=SIGNER, release=proof)
    with pytest.raises(ConfigurationError, match="belongs to orders in production"):
        Platform.build(spec, store=store, signer=SIGNER, shares_store_with=frozenset({"orders"}))
    assert len(store.events()) == 1


def test_a_typed_principal_in_production(site: Any) -> None:
    from store_helpers import NOW, PERSON
    from test_begin_required import READ, WORK

    spec, proof, options = site
    platform = Platform.build(spec, **options, release=proof)
    signed = platform.sign_in("ticket")
    assert signed.proof
    calls = [
        lambda p: platform.begin(principal=p, workload=WORK, purpose="customer_service",
                                 capabilities=READ, subject="C-1"),
        lambda p: platform.rejoin("run", principal=p, workload=WORK),
        lambda p: platform.why("act", reader=p, reason="check"),
        lambda p: platform.approvals.pending(reader=p),
        lambda p: platform.approvals.look("item", reader=p, reason="check"),
        lambda p: platform.approvals.tally("item", reader=p, now=NOW),
        lambda p: platform.approvals.vote(
            approval_id="item", approver=p, outcome=DecisionOutcome.APPROVED,
            packet_digest="digest", now=NOW,
        ),
    ]
    another = Platform.build(spec, **options, release=proof)
    for person in (
        PERSON, replace(signed, roles=frozenset({"admin"})), another.sign_in("ticket"),
        replace(signed, authenticated_at=NOW.replace(tzinfo=None)),
    ):
        for call in calls:
            with pytest.raises(ContractViolation, match="sign_in") as caught:
                call(person)
            assert caught.value.reason_code == "unproven_person"
    assert calls[0](signed).principal == signed
    assert platform.approvals.pending(reader=signed) == ()


def test_ungrounded_is_checked_at_start() -> None:
    from test_begin_required import small_app

    spec = small_app()
    effect = replace(
        spec.capabilities[0], id="order.note", touches=Touches.RECORD, risk_tier=None,
        bindings=replace(spec.capabilities[0].bindings, resource="id"),
        compensation_capability="order.undo", verifier=lambda *args: True,
    )
    undo = replace(effect, id="order.undo", compensation_capability=effect.id)
    allow = Rule("note", RuleEffect.ALLOW, capabilities=frozenset({effect.id}))
    spec = repacked(replace(spec, capabilities=(effect, undo)), rules=(allow,))
    with pytest.raises(ProfileViolation, match=r"order\.note.*name a fact"):
        Platform.build(spec)


def with_waivers(orders: AppSpec, *waivers: NoPerson) -> AppSpec:
    from guard_kit import Desk

    return Desk(MemoryStore(), profile=orders.profile, waivers=waivers).platform.spec


def test_waiting_and_ended_waivers_are_counted(site: Any) -> None:
    from datetime import timedelta

    from store_helpers import NOW, approval_for, move, proposed, record

    orders, _, options = site
    last = NoPerson("W-1", "send_notice", "Head of Orders", "Staff checked this text", NOW.date())
    old = replace(last, id="W-2", capability="change_address", until=last.until - timedelta(days=1))
    spec = with_waivers(orders, last, old)
    proof = proof_for(spec)
    store = MemoryStore(clock=lambda: NOW)
    for tenant, build_id in (
        (CLERK.tenant, proof.code.all), (CLERK.tenant, "other"), (CLERK.tenant, ""), ("away", ""),
    ):
        item = record(run_id=f"run-{store.head().sequence}", tenant=tenant, build=build_id)
        store.create_action(item, proposed(item))
        move(store, item, "human.approval_requested", approval=approval_for(item, tenant=tenant))
    Platform.build(spec, **options, release=proof, store=store)
    (event,) = starts(store)
    assert event["waiting_under_other_build"] == 2
    assert event["waivers"] == ["W-1"]
    assert event["waivers_ended"] == ["W-2"]


def test_the_delay_in_the_gate_does_not_expire_a_proof(site: Any) -> None:
    from datetime import timedelta

    spec, proof, options = site
    Platform.build(spec, **options, release=replace(proof, made_at=proof.made_at - timedelta(900)))


def test_the_compiler_registers_before_freeze_and_supplies_the_resolver(
    site: Any,
) -> None:
    from causeway.sdk import Statement
    from causeway.sdk.speech import Statements

    spec, _, options = site
    statement = Statement("ready", "1", "Head of Orders", "Tell", "orders", "Ready")
    spec = replace(spec, statements=(statement,))
    registry = CapabilityRegistry(spec.capabilities)
    with MemoryStore() as store:
        Statements(spec, registry=registry, store=store)
        proof = proof_for(spec, registry)
    platform = Platform.build(spec, **options, release=proof)
    resolver = platform.guard._statements
    assert isinstance(resolver, Statements)
    assert platform.registry.get("say.ready").handler == resolver._plans["say.ready"].deliver
    assert starts(platform.store)[0]["capability_count"] == 2


@pytest.mark.parametrize("name", ["source.exists", ""])
def test_a_reference_needs_a_provider_at_start(name: str) -> None:
    from test_begin_required import small_app

    spec = small_app()
    (cap,) = spec.capabilities
    (arg,) = cap.arguments
    if name == "":
        with pytest.raises(ConfigurationError, match=r"id\.resolves"):
            replace(cap, arguments=(replace(arg, resolves=name),))
        return
    cap = replace(cap, arguments=(replace(arg, resolves=name),))
    spec = replace(spec, capabilities=(cap,))
    with pytest.raises(ProfileViolation, match="register a fact provider") as caught:
        Platform.build(spec)
    assert f"no answer for {name!r}" in str(caught.value)


def test_a_model_without_serves_is_refused_with_a_release(site: Any) -> None:
    from causeway.sdk.platform import offline_catalog

    spec, proof, options = site
    (card,) = offline_catalog(spec).all()
    catalog = ModelCatalog([replace(card, serves=frozenset())])
    with pytest.raises(ProfileViolation, match="serves=frozenset"):
        Platform.build(spec, **options, release=proof, catalog=catalog)


def test_the_waiting_count_is_current_when_the_start_is_written(
    site: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from store_helpers import NOW, approval_for, move, proposed, record

    spec, proof, options = site
    path = tmp_path / "start.db"
    with SqliteStore(path, clock=lambda: NOW) as store, SqliteStore(path) as worker:
        item = record(build="older")
        worker.create_action(item, proposed(item))
        start = store.use_default_retention

        def after_worker(*args: Any, **kwargs: Any) -> None:
            move(worker, item, "human.approval_requested", approval=approval_for(item))
            start(*args, **kwargs)

        monkeypatch.setattr(store, "use_default_retention", after_worker)
        Platform.build(spec, **options, release=proof, store=store, signer=SIGNER)
        assert starts(store)[0]["waiting_under_other_build"] == 1


class ForwardingStore:
    def __init__(self, store: SqliteStore) -> None:
        self.store = store

    def __getattr__(self, name: str) -> Any:
        return getattr(self.store, name)


@pytest.mark.parametrize("crash", [None, "_append", "overview"])
def test_failed_start_leaves_no_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, crash: str | None
) -> None:
    from test_begin_required import small_app

    path = tmp_path / "start.db"
    spec = small_app()
    with SqliteStore(path) as store:
        if crash:
            operation = getattr(store, crash)

            def interrupted(*args: Any, **kwargs: Any) -> None:
                operation(*args, **kwargs)
                raise RuntimeError("interrupted")

            monkeypatch.setattr(store, crash, interrupted)
            refusal = pytest.raises(RuntimeError, match="interrupted")
        else:
            spec = replace(spec, use_case=replace(spec.use_case, id="two words"))
            refusal = pytest.raises(ConfigurationError, match=r"use_case_id.*use an identifier")
        with refusal:
            Platform.build(spec, signer=SIGNER, store=ForwardingStore(store))
    with SqliteStore(path) as reopened:
        assert not reopened.events()
        reopened.stamp("other", "production", frozenset())


def test_forwarded_start_shares_and_counts(site: Any, tmp_path: Path) -> None:
    from unittest.mock import patch

    from store_helpers import approval_for, move, proposed, record

    spec, proof, options = site
    with SqliteStore(tmp_path / "shared.db") as store:
        store.stamp("first", "production", frozenset())
        item = record(build="old")
        store.create_action(item, proposed(item))
        move(store, item, "human.approval_requested", approval=approval_for(item))
        with patch.object(store, "actions", wraps=store.actions) as read:
            Platform.build(
                spec, **options, release=proof, store=ForwardingStore(store), signer=SIGNER,
                shares_store_with=frozenset({"first"}),
            )
            read.assert_not_called()
        assert starts(store)[0]["waiting_under_other_build"] == 1


@pytest.mark.parametrize("separate_clock", [False, True])
def test_waivers_use_recorded_time(site: Any, separate_clock: bool) -> None:
    from datetime import timedelta

    from store_helpers import NOW

    orders, _, options = site
    midnight = NOW.replace(hour=0, minute=0, second=0, microsecond=0)
    before = midnight - timedelta(microseconds=1)
    waiver = NoPerson("W-1", "send_notice", "Head of Orders", "It uses fixed text", before.date())
    spec = with_waivers(orders, waiver)
    proof = proof_for(spec)
    readings = []

    def clock() -> datetime:
        readings.append(midnight if readings or separate_clock else before)
        return readings[-1]

    options["clock"] = (lambda: before) if separate_clock else clock
    store = MemoryStore(clock=clock) if separate_clock else None
    platform = Platform.build(spec, **options, release=proof, store=store)
    (event,) = platform.store.events()
    ended = event.recorded_at.date() > waiver.until
    assert event.payload["waivers_ended"] == (["W-1"] if ended else [])
    assert event.payload["waivers"] == ([] if ended else ["W-1"])
    assert readings == ([event.recorded_at] if separate_clock else [before, event.recorded_at])


def test_review_is_current_at_start(site: Any) -> None:
    from datetime import timedelta

    from store_helpers import NOW

    spec, _, options = site
    spec = replace(spec, use_case=replace(spec.use_case, review_by=NOW.date()))
    proof = proof_for(spec)
    store = MemoryStore(clock=lambda: NOW + timedelta(days=1))
    with pytest.raises(ProfileViolation, match="due for review"):
        Platform.build(spec, **options, release=proof, store=store)
    assert not store.events()


@pytest.mark.parametrize("name", ["credentials", "store", "signer", "judge", "catalog"])
def test_empty_provider_is_used(site: Any, name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.sdk.platform import offline_catalog

    spec, proof, options = site
    options.update(store=MemoryStore(), signer=SIGNER, judge=OfflineSystemOne(),
                   catalog=offline_catalog(spec))
    given = options[name]
    monkeypatch.setattr(type(given), "__len__", lambda self: 0, raising=False)
    platform = Platform.build(spec, **options, release=proof)
    if name == "credentials":
        assert platform.guard._credentials.mint == given.mint
    elif name == "store":
        assert len(starts(given)) == 1
    elif name == "judge":
        assert platform.models._judge is given
    else:
        assert getattr(platform, name) is given


def test_start_code_digests(site: Any) -> None:
    from causeway.canonical import digest

    spec, proof, options = site
    platform = Platform.build(spec, **options, release=proof)
    (start,) = starts(platform.store)
    code = proof.code
    assert start["code"] == [
        code.declarations, digest(code.files), digest([code.packages, code.python])
    ]


def test_a_restart_leaves_unchanged_settings_alone(store: Any) -> None:
    from test_begin_required import small_app

    spec = small_app()
    Platform.build(spec, store=store, signer=SIGNER)
    with store._transaction() as db:
        db.execute("CREATE TEMP TABLE changed (name TEXT)")
        for change in ("INSERT", "UPDATE"):
            db.execute(
                f"CREATE TEMP TRIGGER on_{change} AFTER {change} ON settings "
                "BEGIN INSERT INTO changed VALUES (new.name); END"
            )
    Platform.build(spec, store=store, signer=SIGNER)
    assert len(starts(store)) == 2
    with store._reading() as db:
        assert db.execute("SELECT name FROM changed").fetchall() == []


def test_merged_handbooks() -> None:
    from datetime import UTC, datetime

    from causeway.contracts.identity import DataClass
    from causeway.knowledge import Chunk

    north = Chunk("filing", "File at North Hall.", "appeals", "1", "North", DataClass.PUBLIC,
                  datetime.now(UTC), tenant=CLERK.tenant, reviewed_until=date.max)
    south = replace(north, text="File at South Hall.", owner="South")
    with pytest.raises(ConfigurationError, match=r"appeals@1#filing.*give each page"):
        Platform.build(replace(build(), knowledge=(north, south)))


def test_disappearing_id(tmp_path: Path, open_store: Callable[[Path], SqliteStore]) -> None:
    from test_begin_required import small_app

    path = tmp_path / "store.db"
    spec = small_app()
    read, = spec.capabilities
    changed = replace(spec, capabilities=(replace(read, id="order.lookup"),))
    first = open_store(path)
    Platform.build(spec, store=first, signer=SIGNER)
    later = open_store(path)
    with pytest.raises(ConfigurationError, match=r"order.read.*formerly=.*retired"):
        Platform.build(changed, store=later, signer=SIGNER)
    assert starts(later)[0]["capability_ids"] == ["order.read"]
    assert len(starts(later)) == 1
    Platform.build(replace(changed, retired=("order.read",)), store=later, signer=SIGNER)
    with pytest.raises(ConfigurationError, match=r"order.read"):
        Platform.build(changed, store=later, signer=SIGNER)
    Platform.build(replace(changed, name="another"), shares_store_with=frozenset({spec.name}),
                   store=later, signer=SIGNER)
    memory = MemoryStore()
    Platform.build(spec, store=memory, signer=SIGNER)
    Platform.build(changed, store=memory, signer=SIGNER)


def test_a_former_name_has_one_successor() -> None:
    from test_begin_required import small_app

    spec = small_app()
    read, = spec.capabilities
    with pytest.raises(ConfigurationError, match="formerly="):
        replace(read, formerly="order.view")
    with pytest.raises(ConfigurationError, match=r"order.view.*one successor"):
        Platform.build(replace(spec, capabilities=(
            replace(read, formerly=("order.view",)),
            replace(read, id="order.lookup", formerly=("order.view",)),
        )))
    with pytest.raises(ConfigurationError, match=r"order.read.*retired"):
        Platform.build(replace(spec, retired=("order.read",)))


def test_queue_boundary(site: Any) -> None:
    spec, proof, options = site
    options.pop("can_read_packet", None)
    with pytest.raises(ProfileViolation, match="can_read_packet"):
        Platform.build(spec, release=proof, **options)


def test_queue_reader(desk: Any) -> None:
    _, pause = desk.waiting()
    item, = desk.queue()
    platform = Platform.build(
        desk.platform.spec, store=desk.store, signer=desk.platform.signer,
        clock=lambda: desk.now, judge=desk.judge,
        can_read_packet=lambda reader, queue, tenant: (
            reader == LEAD and queue == item.queue and tenant == CLERK.tenant
        ),
    )
    assert platform.approvals.pending(reader=LEAD) == (item,)
    assert platform.approvals.pending(reader=CLERK) == ()
    with pytest.raises(ContractViolation, match="reader refused"):
        platform.approvals.look(pause.approval_id, reader=CLERK, reason="audit")

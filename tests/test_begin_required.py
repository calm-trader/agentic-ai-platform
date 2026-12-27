"""A run has one person, one tenant and a written scope."""

from dataclasses import replace
from datetime import date
from typing import Any

import pytest

from causeway.contracts.identity import WorkloadIdentity
from causeway.contracts.risk import Touches
from causeway.errors import ConfigurationError, ContractViolation, PolicyDenied
from causeway.evidence import events
from causeway.policy.pack import PackKind, PolicyPack
from causeway.profiles import load_profile
from causeway.registry.capability import (
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
)
from causeway.sdk import MANY, NOBODY, AppSpec, Nobody, Platform, UseCase
from store_helpers import PERSON

READ = frozenset({"order.read"})
WORK = WorkloadIdentity("service", "1", "production")
WHO = dict(principal=PERSON, workload=WORK, purpose="customer_service")


def small_app() -> AppSpec:
    read = Capability(
        id="order.read", version="1", owner="Head of Service", domain="orders",
        summary="Read an order", touches=Touches.NOTHING,
        arguments=(ArgumentSpec("id", ArgumentType.STRING, "Customer", pattern=r"C-\d+"),),
        bindings=ArgumentBindings(subject="id"),
        handler=lambda intent, grant: CapabilityResult(
            subject=intent.subject, tenant=intent.tenant
        ),
    )
    return AppSpec(
        "orders", "1", load_profile("general"),
        UseCase("service", "Orders", "Head of Service", "standard", date.max),
        (read,), (PolicyPack("orders", "1", PackKind.DOMAIN, (), frozenset({"orders"})),),
        tenants=frozenset({PERSON.tenant}),
    )


def test_begin_names_the_scope() -> None:
    spec = small_app()
    with pytest.raises(ConfigurationError, match="tenants=MANY"):
        replace(spec, tenants=None)
    platform = Platform.build(spec)
    with pytest.raises(ConfigurationError, match="capabilities=frozenset"):
        platform.begin(**WHO)
    for missing in ({}, {"subject": None}, {"subject": ""}):
        with pytest.raises(ConfigurationError, match="subject=NOBODY"):
            platform.begin(**WHO, capabilities=READ, **missing)


def test_unknown_tenant() -> None:
    spec = small_app()
    platform = Platform.build(spec)
    other: dict[str, Any] = dict(
        WHO, principal=replace(PERSON, tenant="elsewhere"), capabilities=READ, subject=NOBODY
    )
    before = platform.store.head()
    with pytest.raises(ContractViolation, match="tenants") as caught:
        platform.begin(**other)
    assert caught.value.reason_code == "unknown_tenant"
    assert before == platform.store.head()
    assert Platform.build(replace(spec, tenants=MANY)).begin(**other).tenant == "elsewhere"


def test_nobody_cannot_name_a_customer_in_an_action() -> None:
    run = Platform.build(small_app()).begin(**WHO, capabilities=READ, subject=NOBODY)
    with pytest.raises(PolicyDenied, match="begin with subject=") as caught:
        run.act("order.read", {"id": "C-1"})
    assert caught.value.reason_code == "subject_missing"


def test_subject_marks_cover_another_run_about_the_same_person() -> None:
    from store_helpers import NOW

    platform = Platform.build(small_app(), clock=lambda: NOW)
    first = platform.begin(**WHO, capabilities=READ, subject="C-1")
    platform.store.add_run_labels(first.run_id, frozenset({"personal"}))
    first.end()

    def marks(subject: str) -> frozenset[str]:
        ref = events.subject_ref(platform.signer, tenant=PERSON.tenant, subject=subject)
        return platform._store.marks_since(PERSON.tenant, PERSON.id, ref, NOW)[0]

    assert marks("C-1") == {"personal"}
    assert not marks("C-2")
    with pytest.raises(ContractViolation, match="subject_ref"):
        platform._store.marks_since(PERSON.tenant, PERSON.id, "C-1", NOW)


@pytest.mark.parametrize("subject", [NOBODY, "C-1"])
def test_rejoin_keeps_subject(subject: str | Nobody) -> None:
    from causeway.policy.pack import Rule, RuleEffect
    from store_helpers import NOW

    spec = small_app()
    rule = Rule("read", RuleEffect.ALLOW, capabilities=READ)
    pack = replace(spec.domain_packs[0], rules=(rule,))
    platform = Platform.build(replace(spec, domain_packs=(pack,)), clock=lambda: NOW)
    run = platform.begin(**WHO, capabilities=READ, subject=subject)
    run.keep_budget()
    run.budget.charge_tool_call()
    again = platform.rejoin(run.run_id, principal=PERSON, workload=WORK)
    if subject is NOBODY:
        with pytest.raises(PolicyDenied, match="begin with subject=") as caught:
            again.act("order.read", {"id": "C-1"})
        assert caught.value.reason_code == "subject_missing"
    else:
        assert again.act("order.read", {"id": "C-1"}).result_class.value == "success"
    assert again.delegation.body.subject == run.delegation.body.subject
    assert again.delegation.body.subject == (None if subject is NOBODY else subject)


@pytest.mark.parametrize("first,other", [(NOBODY, "C-1"), ("C-1", NOBODY)])
def test_same_run_keeps_subject_choice(first: str | Nobody, other: str | Nobody) -> None:
    platform = Platform.build(small_app())
    run = platform.begin(**WHO, capabilities=READ, subject=first)
    message = "this run id is in use for another person or subject"
    with pytest.raises(ContractViolation, match=message):
        platform.begin(**WHO, capabilities=READ, run_id=run.run_id, subject=other)

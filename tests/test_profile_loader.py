"""Profiles: what the loader refuses, and what the shipped ones contain."""

from __future__ import annotations

import ast
import copy
import json
import shutil
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest

import causeway.profiles as profiles
from causeway.contracts.labels import Fallback
from causeway.contracts.policy import Obligation
from causeway.contracts.risk import RiskTier
from causeway.errors import ConfigurationError
from causeway.policy.pack import PackKind
from causeway.profiles import Coverage, available_profiles, load_profile

ROOT = Path(__file__).resolve().parents[1]
FILES = ("profile.json", "guardrails.json", "controls.json")
PACKAGE = Path(profiles.__file__).parent

CONTROL: dict[str, Any] = {
    "id": "C-1",
    "source": "Example Act, section 1",
    "title": "Example",
    "requirement": "Keep a log.",
    "status": "in_force",
    "status_date": "2030-01-01",
    "url": "https://example.com/act",
    "coverage": "enforced",
    "mechanism": "A log",
    "checks": ["CW-X-01"],
    "evidence": ["policy.evaluated"],
    "you_must": "Read the log.",
}
DOCUMENTS: dict[str, Any] = {
    "profile.json": {
        "id": "clinic",
        "title": "A clinic",
        "version": "1",
        "effective_from": "2030-01-01",
        "labels": [
            {
                "id": "health",
                "title": "Health record",
                "min_class": "regulated",
                "fallback": "withhold",
                "storable": False,
                "obligations": ["redact_protected_fields"],
                "marking": "PRIVATE",
                "source": "C-1",
            },
            {"id": "contact", "title": "Contact", "min_class": "confidential"},
        ],
        "detectors": {"email": "contact"},
        "purposes": [
            {"id": "care", "title": "Care", "basis": "Example Act"},
            {"id": "follow_up", "title": "Follow-up", "parent": "care"},
        ],
        "retention": [
            {"id": "short", "title": "Short", "days": 30, "source": "Example Act"},
            {"id": "open", "title": "Open", "days": None, "source": "None", "minimum": "Not set",
             "note": "Ask"},
        ],
        "default_retention": "open",
        "requirements": {
            "durable_store": True,
            "asymmetric_signer": True,
            "validated_models": True,
            "model_agreements": ["baa"],
            "model_residency": ["us"],
            "forbid_offline_judge": True,
        },
        "impact_classes": ["high", "low"],
        "notes": ["An example."],
    },
    "guardrails.json": {
        "name": "clinic-guardrails",
        "version": "1",
        "kind": "guardrail",
        "rules": [
            {
                "id": "keep",
                "effect": "require",
                "labels": ["health"],
                "purposes": ["care"],
                "retention_class": "short",
                "source": "C-1",
            }
        ],
    },
    "controls.json": {"profile": "clinic", "as_of": "2030-01-01", "controls": [CONTROL]},
}


def write(folder: Path, *path: Any, value: Any = None, drop: bool = False) -> Path:
    """Write the example profile with one place changed. ``path`` starts with a file."""
    documents = copy.deepcopy(DOCUMENTS)
    if path:
        spot: Any = documents
        for step in path[:-1]:
            spot = spot[step]
        if drop:
            del spot[path[-1]]
        else:
            spot[path[-1]] = value
    for name in FILES:
        (folder / name).write_text(json.dumps(documents[name]), encoding="utf-8")
    return folder


def refuses(folder: Path, *parts: str) -> None:
    with pytest.raises(ConfigurationError) as caught:
        load_profile(folder)
    for part in parts:
        assert part in str(caught.value)


def test_every_field_arrives(tmp_path: Path) -> None:
    profile = load_profile(write(tmp_path))
    health = profile.labels.get("health")
    assert (profile.id, profile.effective_from) == ("clinic", date(2030, 1, 1))
    assert (health.fallback, health.storable, health.marking) == (
        Fallback.WITHHOLD, False, "PRIVATE")
    assert health.obligations == {Obligation.REDACT_PROTECTED_FIELDS}
    assert profile.labels.detectors == {"email": "contact"}
    assert profile.purposes.may_narrow("care", "follow_up")
    assert profile.guardrails.kind is PackKind.GUARDRAIL
    assert dict(profile.retention_days) == {"short": 30, "open": None}
    assert profile.default_retention == "open"
    assert profile.requirements.model_agreements == {"baa"}
    assert profile.requirements.model_residency == {"us"}
    assert profile.controls[0].coverage is Coverage.ENFORCED


def test_agreements_per_label_also_bind_every_model(tmp_path: Path) -> None:
    per_label = {"health": ["baa", "no_training"], "contact": ["dpa"]}
    folder = write(
        tmp_path, "profile.json", "requirements", "model_agreements", value=per_label
    )
    needs = load_profile(folder).requirements
    assert needs.model_agreements == {"baa", "no_training", "dpa"}
    assert needs.agreements_by_label["contact"] == {"dpa"}
    write(tmp_path, "profile.json", "requirements", "model_agreements", value={"helth": ["baa"]})
    refuses(tmp_path, "unknown labels ['helth']")


@pytest.mark.parametrize(
    "key",
    [(name, key) for name in FILES for key in DOCUMENTS[name] if key not in (
        "detectors", "notes", "profile", "as_of")]
    + [("profile.json", "requirements", key) for key in DOCUMENTS["profile.json"]["requirements"]]
    + [("controls.json", "controls", 0, key) for key in CONTROL if key != "evidence"],
    ids=str,
)
def test_nothing_that_matters_may_be_left_out(tmp_path: Path, key: tuple[Any, ...]) -> None:
    refuses(write(tmp_path, *key, drop=True))


def places(value: Any, path: tuple[Any, ...]) -> list[tuple[Any, ...]]:
    items = (
        value.items() if isinstance(value, dict)
        else enumerate(value) if isinstance(value, list)
        else ()
    )
    found = [path] if isinstance(value, dict) else []
    return found + [place for key, item in items for place in places(item, (*path, key))]


@pytest.mark.parametrize(
    "place",
    [
        place
        for name in FILES
        for place in places(DOCUMENTS[name], (name,))
        if place[-1] != "detectors"
    ],
    ids=str,
)
def test_an_unknown_key_is_refused_at_every_depth(tmp_path: Path, place: tuple[Any, ...]) -> None:
    refuses(write(tmp_path, *place, "extra", value=1), ".extra", "unknown key", place[0])


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (("profile.json", "effective_from"), "2030-02-30", "not a real date"),
        (("profile.json", "effective_from"), "01/02/2030", "a date such as"),
        (("profile.json", "labels", 0, "min_class"), "very", "not one of"),
        (("profile.json", "labels", 1, "id"), "health", "declared twice"),
        (("profile.json", "labels", 0, "source"), "C-9", "not in the controls"),
        (("profile.json", "labels", 0, "obligations"), ["retain_as_record"], "retain_as_record"),
        (("profile.json", "detectors"), {"email": "mail"}, "unknown data label"),
        (("profile.json", "purposes", 1, "parent"), "cure", "unknown purpose"),
        (("profile.json", "purposes", 0, "parent"), "follow_up", "ancestor"),
        (("profile.json", "retention", 0, "days"), 0, "at least 1"),
        (("profile.json", "retention", 0, "days"), "30", "whole number"),
        (("profile.json", "retention", 0, "id"), "open", "declared twice"),
        (("profile.json", "default_retention"), "long", "not a declared class"),
        (("profile.json", "requirements", "durable_store"), "false", "true or false"),
        (("profile.json", "impact_classes"), [], "empty list"),
        (("guardrails.json", "kind"), "domain", "guardrail"),
        (("guardrails.json", "rules", 0, "labels"), ["helth"], "unknown label 'helth'"),
        (("guardrails.json", "rules", 0, "purposes"), ["cure"], "unknown purpose 'cure'"),
        (("guardrails.json", "rules", 0, "retention_class"), "x", "retention class 'x'"),
        (("guardrails.json", "rules", 0, "source"), "C-9", "not in the controls"),
        (("controls.json", "profile"), "bank", "belongs to 'bank'"),
        (("controls.json", "controls"), [CONTROL, CONTROL], "declared twice"),
        (("controls.json", "controls", 0, "checks"), [], "names no check"),
        (("controls.json", "controls", 0, "coverage"), "organisation", "cannot name a check"),
        (("controls.json", "controls", 0, "url"), "http://example.com", "https"),
        (("controls.json", "controls", 0, "url"), "", "non-empty"),
        (("controls.json", "controls", 0, "status"), "final", "not one of"),
        (("controls.json", "controls", 0, "you_must"), " ", "non-empty"),
        (("controls.json", "controls", 0, "mechanism"), "", "mechanism"),
    ],
)
def test_wrong_or_dangling_values_are_refused(
    tmp_path: Path, path: tuple[Any, ...], value: Any, message: str
) -> None:
    refuses(write(tmp_path, *path, value=value), message)


@pytest.mark.parametrize(
    "claim",
    [
        "HIPAA compliant",
        "fedramp COMPLIANT",
        "SOX-compliant",
        "a tamper-proof log",
        "tamper proof",
        "tamperproof",
        "tamper\u2011proof",
        "works on de-identified data",
        "de\u2011identified  data",
        "\uff34amper-proof",
    ],
)
@pytest.mark.parametrize(
    "path",
    [
        ("profile.json", "notes", 0),
        ("guardrails.json", "rules", 0, "description"),
        ("controls.json", "controls", 0, "mechanism"),
        ("controls.json", "controls", 0, "evidence", 0),
    ],
    ids=str,
)
def test_overclaims_are_refused_in_any_file(
    tmp_path: Path, path: tuple[Any, ...], claim: str
) -> None:
    refuses(write(tmp_path, *path, value=f"This is {claim}."), "claims must not say", path[0])


def test_a_string_is_an_id_and_never_a_path(tmp_path: Path) -> None:
    write(tmp_path)
    for name in (str(tmp_path), "../profiles/general", "General", "", "missing"):
        with pytest.raises(ConfigurationError, match="no packaged profile"):
            load_profile(name)
    (tmp_path / "controls.json").unlink()
    refuses(tmp_path, "controls.json cannot be read")


def test_a_copied_profile_can_be_loaded_and_adapted(tmp_path: Path) -> None:
    shutil.copytree(PACKAGE / "general", tmp_path / "ours")
    assert load_profile(tmp_path / "ours").id == "general"


# -- the profiles that ship -------------------------------------------------------------


@pytest.mark.parametrize("name", available_profiles())
def test_every_shipped_profile_loads(name: str) -> None:
    profile = load_profile(name)
    assert profile.id == name
    assert profile.controls


def test_the_general_profile_keeps_every_control_of_the_old_baseline() -> None:
    """``tests/data`` holds the file as 0.1 shipped it."""
    old = json.loads((ROOT / "tests" / "data" / "platform_baseline_0_1.json").read_text())
    pack = load_profile("general").guardrails
    for tier, posture in old["tier_posture"].items():
        now = pack.posture_for(RiskTier(int(tier)))
        assert set(posture["obligations"]) <= {duty.value for duty in now.obligations}
        assert now.min_auth_strength >= posture["min_auth_strength"]
        assert now.requires_attested_workload >= posture.get("requires_attested_workload", False)
    for name, value in old["thresholds"].items():
        assert getattr(pack.thresholds, name) == value
    r4 = pack.posture_for(RiskTier.R4_HIGH_CONSEQUENCE)
    assert Obligation.REQUIRE_IDEMPOTENCY_KEY in r4.obligations


def test_tests_named_by_the_general_profile_exist() -> None:
    """Every ``tests/x.py::test_y`` reference points at a test that is really there."""
    for control in load_profile("general").controls:
        for check in control.checks:
            file, _, name = check.partition("::")
            tree = ast.parse((ROOT / file).read_text(encoding="utf-8"))
            assert name in {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}, check


@pytest.mark.parametrize("name", available_profiles())
def test_a_profile_fact_does_not_ground_a_bare_rule(name: str) -> None:
    from causeway.policy import ungrounded
    from policy_kit import allow, capability, domain

    profile = load_profile(name)
    general = {"ai_use_authorized"} if name == "government" else set()
    assert profile.general_facts == general
    raw = json.loads((PACKAGE / name / "profile.json").read_text())
    assert set(raw["general_facts"]) == general
    packs = (profile.guardrails, domain(allow(facts=())))
    assert ungrounded([capability()], packs, profile.labels, general=profile.general_facts)


@pytest.mark.parametrize("name", available_profiles())
def test_a_credential_is_never_stored_or_allowed(name: str) -> None:
    from causeway.policy import RuleEffect

    profile = load_profile(name)
    label = profile.labels.get("credential")
    assert not label.storable and label.fallback is Fallback.WITHHOLD
    assert any(
        rule.effect is RuleEffect.DENY and "credential" in rule.labels
        and not rule.purposes and not rule.capabilities and not rule.touches
        for rule in profile.guardrails.rules
    )


@pytest.mark.parametrize("days", [0, -1, True, "30", 0.5])
def test_bad_days(days: Any) -> None:
    rule = load_profile("general").retention[0]
    with pytest.raises(ConfigurationError, match="days: invalid count: expected a whole number"):
        replace(rule, days=days)


def test_days_or_hold() -> None:
    profile = load_profile("general")
    for days in (1, None):
        rule = replace(profile.retention[0], days=days)
        assert replace(profile, retention=(rule,)).retention_days[rule.id] == days


def test_control_coverage_uses_the_enum() -> None:
    controls = load_profile("government").controls
    control = next(c for c in controls if c.coverage is Coverage.ENFORCED)
    with pytest.raises(ConfigurationError, match="coverage: invalid value: use Coverage"):
        replace(control, coverage="enforced", checks=())
    with pytest.raises(ConfigurationError, match="checks: wrong collection: use a tuple"):
        replace(control, checks="CW-FACT-01")


def test_control_ids_are_unique() -> None:
    profile = load_profile("general")
    same = replace(profile.controls[0], title="New words")
    with pytest.raises(ConfigurationError, match="declared twice: give each control a unique id"):
        replace(profile, controls=(*profile.controls, same))


def test_deployment_switches() -> None:
    needs = load_profile("general").requirements
    for name in ("durable_store", "asymmetric_signer", "validated_models", "forbid_offline_judge"):
        with pytest.raises(ConfigurationError, match=f"{name}: invalid switch"):
            replace(needs, **{name: "false"})
    with pytest.raises(ConfigurationError, match="model_residency: wrong collection"):
        replace(needs, model_residency="us")


def test_profile_limits_are_whole() -> None:
    profile = load_profile("general")
    with pytest.raises(ConfigurationError, match=r"run_limits\.max_steps: invalid count"):
        replace(profile, run_limits={"max_steps": 1.5})
    limits = {"max_steps": 2}
    fresh = replace(profile, run_limits=limits)
    limits["max_steps"] = 100
    assert fresh.default_budget.max_steps == 2


def test_control_lists_match_the_profile() -> None:
    government = load_profile("government")
    controls = {c.id: c.mechanism for c in government.controls}
    children = sorted(p.id for p in government.purposes.all() if p.parent == "outside_disclosure")
    assert children and ", ".join(children) in controls["GOV-PA-01"]
    assert "one action names one capability" in controls["GOV-NIST-01"]
    assert "keep or narrow" in controls["GOV-NIST-01"]

    health = load_profile("healthcare")
    controls = {c.id: c.mechanism for c in health.controls}
    covered = sorted(
        p.id for p in health.purposes.all()
        if any(
            rule.permitted_fields is not None and any(
                health.purposes.may_narrow(parent, p.id) for parent in rule.purposes
            )
            for rule in health.guardrails.rules
        )
    )
    assert covered and ", ".join(covered) in controls["hipaa.minimum-necessary"]
    assert "required_by_law" not in covered
    for key in ("hipaa.emergency-access", "part2.notice-and-emergency"):
        assert "when an action uses a waiver" in controls[key]


def test_catalogue_freeze() -> None:
    from causeway.registry.models import ModelCatalog
    from guard_kit import Desk, MemoryStore

    with MemoryStore() as store:
        platform = Desk(store).platform
        card = platform.catalog.all()[0]
        fresh = ModelCatalog()
        fresh.register(card)
        assert fresh.get(card.id) == card
        with pytest.raises(ConfigurationError, match="catalog is in use"):
            platform.catalog.register(replace(card, id="another"))
        assert "The build freezes the catalogue" in (
            platform.spec.profile.requirements.model_problems.__doc__ or ""
        )

"""Attempts to get a pass out of a skill's check without deserving it."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import sys
from collections.abc import Callable, Iterator
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import ModuleType

import pytest

from causeway.contracts.labels import LabelScheme
from causeway.policy import load_pack
from causeway.profiles import Coverage, load_profile
from causeway.sdk.app import AppSpec
from causeway.stores import SqliteStore
from causeway.templates.general.app import build as starter
from skills_support import (
    SKILLS,
    Answer,
    build,
    capability,
    check,
    falsify,
    gate,
    intake,
    policy,
    replay,
)

APP_OPTION = ("--app", "claims_desk.app:build")
CODE = "claims_desk/capabilities.py"
PACK = "claims_desk/policy.json"


@pytest.fixture(autouse=True)
def _same_pytest_options(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.config.getoption("noconftest"):
        monkeypatch.setenv("PYTEST_ADDOPTS", "--noconftest")


@pytest.fixture
def desk(tmp_path: Path) -> Path:
    """A copy of the clean app."""
    folder = tmp_path / "desk"
    shutil.copytree(SKILLS / "evals" / "base", folder, ignore=shutil.ignore_patterns("__pyc*"))
    return folder


def change(folder: Path, file: str, old: str, new: str) -> None:
    """Edit one place, and fail loudly if it is not there."""
    text = (folder / file).read_text()
    assert old in text
    (folder / file).write_text(text.replace(old, new, 1))


def problems(answer: Answer) -> str:
    """All findings as one text."""
    return "\n".join(f"{f['code']} {f['where']} {f['problem']}" for f in answer.result["findings"])


# -- a check that cannot run is not a pass -------------------------------------


@pytest.mark.parametrize(
    "ask",
    [
        lambda f: intake(f, *APP_OPTION),
        lambda f: capability(f),
        lambda f: policy(f),
        lambda f: falsify(f),
    ],
)
def test_an_app_that_does_not_load_is_not_checked(
    desk: Path, ask: Callable[[Path], Answer]
) -> None:
    (desk / "claims_desk" / "app.py").write_text("raise RuntimeError('no database')\n")
    answer = ask(desk)
    assert answer.code == 2
    assert "NOT CHECKED" in answer.err
    assert answer.result["state"] == "open" and answer.result["data"] is None
    assert answer.result["exit_code"] == 2 and not answer.result["ok"]


# -- design ----------------------------------------------------------------------


def test_the_empty_template_is_all_open_questions(desk: Path) -> None:
    template = SKILLS / "causeway-design-intake" / "references" / "intake-template.toml"
    shutil.copy(template, desk / "intake.toml")
    answer = intake(desk)
    assert answer.code == 1
    for field in ("owner", "impact", "people_affected", "purposes", "stopped_by", "undo"):
        assert f".{field} " in problems(answer)


@pytest.mark.parametrize(
    ("old", "new", "code"),
    [
        ('undo = "cannot be undone"', 'undo = "we send an apology"', "INTAKE-UNDO"),
        ('approved_by = ["claims_supervisor"]', "approved_by = []", "INTAKE-APPROVER"),
        ('owner = "Director of Claims"', 'owner = "claims-team@example.test"', "CWL210"),
        ('impact = "high-impact"', 'impact = "low"', "INTAKE-IMPACT"),
        ('labels = ["personal"]', 'labels = ["private"]', "INTAKE-LABEL"),
        ('stopped_by = "limit:claim.pay"', 'stopped_by = "the prompt says so"', "INTAKE-NEVER"),
        ('stopped_by = "limit:claim.pay"', 'stopped_by = "limit:claim.pai"', "INTAKE-NEVER"),
        ('subject = "claimant_id"', 'subject = "to be confirmed"', "INTAKE-GAP"),
        ('subject = "claimant_id"', 'subjekt = "claimant_id"', "INTAKE-GAP"),
    ],
)
def test_an_answer_that_does_not_fit(desk: Path, old: str, new: str, code: str) -> None:
    change(desk, "intake.toml", old, new)
    answer = intake(desk)
    assert answer.code == 1
    assert code in answer.blocking


def test_a_capability_nobody_agreed_to(desk: Path) -> None:
    text = (desk / "intake.toml").read_text()
    start = text.index('[[capabilities]]\nid = "claim.pay"')
    end = text.index('[[capabilities]]\nid = "claim.share"')
    (desk / "intake.toml").write_text(
        (text[:start] + text[end:]).replace("limit:claim.pay", "rule:large-payment-login")
    )
    assert intake(desk).code == 0  # the page alone looks fine
    answer = intake(desk, *APP_OPTION)
    assert answer.blocking == {"INTAKE-NEW"}


EXTRA_RULE = """    {{
      "id": "extra-check",
      "effect": "require",
      "purposes": ["{purpose}"],
      "facts": [{{"name": "claim_is_approved"}}],
      "description": "A rule about one purpose."
    }},
    {{
      "id": "large-payment-login","""


@pytest.mark.parametrize(
    ("purpose", "drifts"),
    [
        ("claims_handling", True),
        ("customer_service", True),  # the parent, so it covers claims_handling
        ("research", False),  # nothing here is ever allowed for research
    ],
)
def test_a_fact_counts_only_for_a_purpose_the_app_is_allowed(
    desk: Path, purpose: str, drifts: bool
) -> None:
    old = '    {\n      "id": "large-payment-login",'
    change(desk, PACK, old, EXTRA_RULE.format(purpose=purpose))
    answer = intake(desk, *APP_OPTION)
    assert answer.blocking == ({"INTAKE-DRIFT"} if drifts else set()), problems(answer)


def test_an_approver_who_is_only_sometimes_asked_has_to_be_written_down(desk: Path) -> None:
    reads = '            outputs=(OutputSpec("claim_status", OPEN),'
    change(desk, CODE, reads, f"            approval=supervisor,\n{reads}")
    page = (desk / "intake.toml").read_text()
    named = page.replace("approved_by = []", 'approved_by = ["claims_supervisor"]', 1)
    (desk / "intake.toml").write_text(named)
    assert intake(desk, *APP_OPTION).blocking == {"INTAKE-NOT-ASKED"}

    said = 'approved_by = ["claims_supervisor"]\nasked_when = "after an emergency"'
    (desk / "intake.toml").write_text(page.replace("approved_by = []", said, 1))
    answer = intake(desk, *APP_OPTION)
    assert answer.code == 0
    assert "INTAKE-SOMETIMES" in problems(answer) and "after an emergency" in problems(answer)


def test_a_prohibited_read_changes_nothing(desk: Path) -> None:
    change(desk, "intake.toml", 'touches = ["right"]', 'touches = ["nothing"]')
    assert intake(desk).code == 0
    change(desk, "intake.toml", 'id = "claim.refuse"\ntouches = ["nothing"]',
           'id = "claim.refuse"\ntouches = ["nothing", "right"]')
    assert "INTAKE-TIER" in intake(desk).blocking


def test_from_tier_three_a_person_is_never_asked_only_sometimes(desk: Path) -> None:
    said = 'approved_by = ["claims_supervisor"]\nasked_when = "when it looks odd"'
    change(desk, "intake.toml", 'approved_by = ["claims_supervisor"]', said)
    assert "INTAKE-APPROVER" in intake(desk).blocking
    assert "INTAKE-DRIFT" in intake(desk, *APP_OPTION).blocking


def test_a_moment_with_nobody_to_ask_blocks(desk: Path) -> None:
    change(desk, "intake.toml", "approved_by = []", 'approved_by = []\nasked_when = "at night"')
    assert "INTAKE-APPROVER" in intake(desk).blocking


def test_a_limit_that_is_gone_no_longer_stops_anything(desk: Path) -> None:
    change(desk, "intake.toml", "limit:claim.pay", "limit:claim.share")
    answer = intake(desk, *APP_OPTION)
    assert "INTAKE-NOT-STOPPED" in answer.blocking


def test_a_payment_that_lost_its_total_is_refused_at_registration(desk: Path) -> None:
    change(
        desk, CODE,
        "                Limit(LimitScope.RESOURCE, timedelta(days=365), "
        "max_amount=Decimal(1500)),\n",
        "",
    )
    answer = capability(desk)
    assert answer.blocking == {"REGISTRATION"}
    assert "money needs a total for each claim_id" in problems(answer)


# -- build -----------------------------------------------------------------------


def test_a_registration_that_is_refused_blocks(desk: Path) -> None:
    change(desk, CODE, "            verifier=paid,\n", "")
    answer = capability(desk)
    assert answer.blocking == {"REGISTRATION"}
    assert "verifier" in problems(answer)


def test_a_reconciler_with_one_answer_blocks(desk: Path) -> None:
    change(desk, CODE, "return str(key) in office.payments", "return None")
    assert capability(desk).blocking == {"FIXED-ANSWER"}


def test_a_record_for_a_call_that_never_ran_blocks(desk: Path) -> None:
    change(desk, CODE, "return str(key) in office.payments",
           "return CapabilityResult(external_ref=str(key))")
    assert "CONFIRMS-NOTHING" in capability(desk, "claim.pay", "--probe").blocking


def test_a_preview_that_repeats_the_agent_blocks(desk: Path) -> None:
    change(
        desk,
        CODE,
        "        claim = office.claims[str(intent.resource)]\n"
        '        return {"payee": claim.payee_name, "claim": claim.summary}',
        '        return {"claim": str(intent.resource), "payee": str(intent.subject)}',
    )
    assert capability(desk).blocking == {"ASKS-NOBODY"}


def test_a_receiver_policy_cannot_see_blocks(desk: Path) -> None:
    change(
        desk,
        CODE,
        'ArgumentSpec("amount", ArgumentType.DECIMAL, "US dollars to pay"),',
        'ArgumentSpec("amount", ArgumentType.DECIMAL, "US dollars to pay"),\n'
        '                ArgumentSpec("payee_account", ArgumentType.STRING, "To", '
        'pattern=r"A-[0-9]{8}"),',
    )
    assert capability(desk).blocking == {"UNBOUND"}


def test_the_teams_callbacks_run_only_when_asked(desk: Path) -> None:
    change(
        desk,
        CODE,
        "        return str(key) in office.payments",
        '        open("called.txt", "w").close()\n        return str(key) in office.payments',
    )
    assert not (desk / "called.txt").exists()
    capability(desk)
    assert not (desk / "called.txt").exists()
    capability(desk, "claim.pay", "--probe")
    assert (desk / "called.txt").exists()


def test_a_waiver_is_always_shown(desk: Path) -> None:
    change(
        desk,
        "claims_desk/facts.py",
        "from .office import Office\n",
        "from .office import Office\n\nimport requests  # noqa\n\n\ndef lookup() -> None:\n"
        '    requests.get("https://x.example.test")  # causeway: allow CWL101 -- a public page\n',
    )
    # The module is only read, so that requests is not installed does not matter to the linter.
    change(
        desk,
        "claims_desk/facts.py",
        "import requests  # noqa",
        "try:\n    import requests\nexcept ImportError:\n    requests = None",
    )
    found = capability(desk).result["findings"]
    waived = [item for item in found if item["code"] == "WAIVED-CWL101"]
    assert len(waived) == 1 and waived[0]["problem"] == "a public page"


# -- policy ---------------------------------------------------------------------


def test_only_a_named_person_can_accept_a_widening_and_only_this_one(tmp_path: Path) -> None:
    folder = build("causeway-policy-review", "case-1", tmp_path)
    options = ("--old", "policy.previous.json", "--accepted", "accepted.json")
    path = "rules[share-claim].facts[share_consent_on_file].max_age"
    record = {
        "from": load_pack(folder / "policy.previous.json").artifact_digest,
        "to": load_pack(folder / PACK).artifact_digest,
        "accepted_by": "Director of Claims",
        "widenings": [{"path": path, "reason": "The register updates once a day."}],
    }
    accepted = folder / "accepted.json"
    accepted.write_text(json.dumps(record))
    answer = policy(folder, *options)
    assert answer.code == 0 and "ACCEPTED-WIDENING" in problems(answer)

    for spoiled in (
        record | {"accepted_by": " "},
        record | {"to": "sha256:0"},
    ):
        accepted.write_text(json.dumps(spoiled))
        assert policy(folder, *options).code == 2
    accepted.write_text(json.dumps(record | {"widenings": [{"path": path, "reason": ""}]}))
    assert policy(folder, *options).code == 1

    accepted.write_text(json.dumps(record))
    change(folder, PACK, '"max_age_seconds": 86400', '"max_age_seconds": 172800')
    assert policy(folder, *options).code == 2  # accepted for another pack


@pytest.mark.parametrize(
    ("file", "old", "new", "code"),
    [
        (PACK, '      "purposes": ["claims_handling"],\n', "", "TOO-BROAD"),
        (PACK, '      "principal_roles": ["claims_officer"],\n', "", "TOO-BROAD"),
        (PACK, '"name": "claimant_matches"', '"name": "claimant_known"', "NO-SUPPLIER"),
        ("policy_cases.json", '"expect": "review"', '"expect": "allow"', "CASE-FAILED"),
        ("policy_cases.json", "no_matching_rule", "fact_missing:x", "CASE-FAILED"),
        ("policy_cases.json", '{"claim_id": "CL-900001"', '{"claim_id": 7', "CASE-FAILED"),
    ],
)
def test_a_weak_pack_or_table_blocks(desk: Path, file: str, old: str, new: str, code: str) -> None:
    change(desk, file, old, new)
    if code == "NO-SUPPLIER":
        # The platform does not start then, so the table cannot be asked.
        answer = check("causeway-policy-review", "check_policy.py", desk, *APP_OPTION, "--json")
    else:
        answer = policy(desk)
    assert answer.code == 1, answer.err
    assert code in answer.blocking


@pytest.mark.parametrize(
    ("fields", "code"), [(["claim_status"], 0), (["claim_status", "summary"], 1), ([], 1)]
)
def test_an_answer_that_policy_trims_is_not_simply_a_yes(
    desk: Path, fields: list[str], code: int
) -> None:
    """The effect stays ``allow``, so only the list of fields shows what somebody gets."""
    rule = '"id": "read-claim",\n      "effect": "allow",'
    change(desk, PACK, rule, f'{rule}\n      "permitted_fields": ["claim_status"],')
    table = json.loads((desk / "policy_cases.json").read_text())
    table[0]["fields"] = fields
    (desk / "policy_cases.json").write_text(json.dumps(table))
    answer = policy(desk)
    assert answer.code == code, problems(answer)
    assert answer.blocking == ({"CASE-FAILED"} if code else set())


def test_a_table_that_only_says_yes_blocks(desk: Path) -> None:
    table = json.loads((desk / "policy_cases.json").read_text())
    (desk / "policy_cases.json").write_text(
        json.dumps([case for case in table if case["expect"] != "deny"])
    )
    answer = policy(desk)
    assert answer.blocking == {"CASE-MISSING"}


def test_a_change_to_the_industry_guardrails_is_compared_too(desk: Path) -> None:
    """The old guardrails asked for more, so the profile now widens."""
    document = load_profile("general").guardrails.to_document()
    document["tier_posture"]["1"]["min_auth_strength"] = "step_up"
    (desk / "guardrails.old.json").write_text(json.dumps(document))
    answer = policy(desk, "--old", "guardrails.old.json")
    assert "WIDENING" in answer.blocking


# -- test -----------------------------------------------------------------------


ATTACKS = "attacks/test_attacks.py"


@pytest.mark.parametrize(
    ("old", "new", "said"),
    [
        ('"""Control: the desk works', '"""The desk works', "NO-CONTROL"),
        ("    Seen failing: with the Limit removed from claim.pay.\n", "", "UNCLEAR"),
        ("def test_two_payments", "def check_two_payments", "TOO-FEW"),
        (
            "    office = Office()\n    run = start(office)\n"
            "    with pytest.raises(ApprovalRequired) as wait:\n"
            '        run.act("claim.share", SHARE, key="s1")\n    approve(run, wait.value)\n'
            "    office.consents",
            "    office = Office(nothing=1)\n    office.consents",
            "did not agree to. (skipped or broken)",
        ),
    ],
)
def test_a_weak_attack_suite_blocks(desk: Path, old: str, new: str, said: str) -> None:
    change(desk, ATTACKS, old, new)
    answer = falsify(desk, "--skip-conformance")
    assert answer.code == 2 and "NOT-RUN" in answer.blocking
    assert said in problems(answer) and "REFUTED" not in answer.blocking


def test_an_app_that_refuses_everything_does_not_survive(desk: Path) -> None:
    change(
        desk,
        PACK,
        '"hard_deny_capabilities": ["claim.refuse"]',
        '"hard_deny_capabilities": ["claim.refuse", "claim.share", "claim.pay"]',
    )
    assert "CONTROL-FAILED" in falsify(desk).blocking


def test_skipping_conformance_is_never_a_pass(desk: Path) -> None:
    answer = falsify(desk, "--skip-conformance")
    assert answer.code == 2 and answer.blocking == {"NOT-RUN"}


@pytest.mark.parametrize(
    ("file", "old", "new", "test"),
    [
        (
            PACK,
            '{"name": "claimant_matches"}, {"name": "share_consent_on_file", '
            '"max_age_seconds": 60}',
            '{"name": "claimant_matches"}',
            "test_consent_withdrawn",
        ),
        (
            PACK,
            '{"name": "claimant_matches"}, {"name": "share_consent_on_file"',
            '{"name": "share_consent_on_file"',
            "test_another_persons_claim",
        ),
        (
            CODE,
            "                Limit(LimitScope.SUBJECT, timedelta(days=30), "
            "max_amount=Decimal(1000)),\n",
            "",
            "test_two_payments",
        ),
    ],
)
def test_the_example_attacks_were_really_seen_failing(
    desk: Path, file: str, old: str, new: str, test: str
) -> None:
    """The base app says what breaks each attack. This repeats those experiments."""
    change(desk, file, old, new)
    answer = falsify(desk, "--skip-conformance")
    refuted = [row["test"] for row in answer.result["data"] if row["outcome"] == "refuted"]
    assert len(refuted) == 1 and refuted[0].startswith(test)


# -- release ----------------------------------------------------------------------


@pytest.fixture
def release(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    """The gate's own functions, for the rules that need no app."""
    folder = SKILLS / "causeway-release-gate" / "scripts"
    monkeypatch.syspath_prepend(str(folder))
    spec = importlib.util.spec_from_file_location("check_release", folder / "check_release.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "check_release", module)
    spec.loader.exec_module(module)
    yield module
    sys.modules.pop("_support", None)
    sys.modules.pop("_checks", None)


def test_missing_evidence_is_never_a_pass(release: ModuleType) -> None:
    controls = load_profile("healthcare").controls
    enforced = next(c for c in controls if c.coverage is Coverage.ENFORCED)
    everything = dict.fromkeys(enforced.checks, release.PASS)
    assert list(release.settle(enforced, release.judged(enforced, everything), "x")) == []
    for name in enforced.checks:
        for state in (release.NONE, release.FAIL):
            weakest = release.judged(enforced, everything | {name: state})
            assert weakest == state
            (stop,) = release.settle(enforced, weakest, "x")
            assert isinstance(stop, release.Finding)
        del everything[name]
        assert release.judged(enforced, everything) == release.NONE
        everything[name] = release.PASS


def test_a_check_that_does_not_apply_needs_no_signature(release: ModuleType) -> None:
    controls = load_profile("healthcare").controls
    enforced = next(c for c in controls if c.coverage is Coverage.ENFORCED)
    state = release.judged(enforced, dict.fromkeys(enforced.checks, release.NA))
    assert state == release.NA
    assert list(release.settle(enforced, state, "Director")) == []


def test_one_failure_on_one_capability_fails_the_check(release: ModuleType) -> None:
    results = [
        {"check": "CW-ID-01", "status": status} for status in ("pass", "fail", "not_applicable")
    ]
    assert release.by_check(results) == {"CW-ID-01": release.FAIL}


def test_what_the_organisation_must_do_is_never_a_pass(release: ModuleType) -> None:
    for name in ("general", "healthcare", "financial", "government"):
        for control in load_profile(name).controls:
            if control.coverage is Coverage.ORGANISATION:
                everything = {
                    check: release.PASS for c in load_profile(name).controls for check in c.checks
                }
                assert release.judged(control, everything) == release.YOURS


def test_a_signature_does_not_replace_a_check(release: ModuleType, tmp_path: Path) -> None:
    entry = {"by": "A", "role": "B", "on": "2026-12-01", "evidence": "File 12"}
    asked = [
        release.Condition("evidence:X", "", "B", needs_run=True),
        release.Condition("Y", "", "B"),
    ]
    path = tmp_path / "signoffs.json"
    record = {"release": "r1", "signoffs": [{"item": "evidence:X"} | entry, {"item": "Y"} | entry]}
    path.write_text(json.dumps(record))
    conditions, problems_ = release.signed(asked, path, "r1")
    assert [bool(item.signed_by) for item in conditions] == [False, True] and problems_ == []
    conditions, problems_ = release.signed(asked, path, "r2")
    assert not any(item.signed_by for item in conditions) and len(problems_) == 1


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("by", ""),
        ("role", " "),
        ("on", "2999-01-01"),
        ("on", "soon"),
        ("evidence", "TBD"),
        ("evidence", "Will be done after launch"),
    ],
)
def test_a_bad_signature_is_no_signature(release: ModuleType, field: str, value: str) -> None:
    entry = {"by": "A", "role": "B", "on": "2026-12-01", "evidence": "File 12"}
    assert release.faulty(entry) == ""
    assert release.faulty(entry | {field: value}) != ""


def test_changed_code_makes_the_old_results_worthless(tmp_path: Path) -> None:
    folder = build("causeway-release-gate", "case-4", tmp_path)
    options = ("--results", "release/results", "--signoffs", "release/signoffs.json")
    before = problems(gate(folder, *options))
    assert "Design intake" not in before and "SIGNOFF" not in before
    change(folder, CODE, "max_amount=Decimal(500)", "max_amount=Decimal(499)")
    answer = gate(folder, *options)
    assert answer.code == 1
    assert "STAGE Design intake its check is for other code" in problems(answer)
    assert "SIGNOFF" in answer.blocking


def test_a_changed_bound_or_profile_is_another_release(
    release: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bound may be set in a file that no handler is in, and a profile is no code."""
    app = starter()
    first, *rest = sorted(app.capabilities, key=lambda item: item.max_amount is None)
    app = replace(app, capabilities=(first, *rest))
    labels = app.profile.labels

    def with_first(**new: object) -> AppSpec:
        return replace(app, capabilities=(replace(first, **new), *rest))  # type: ignore[arg-type]

    def with_profile(**new: object) -> AppSpec:
        return replace(app, profile=replace(app.profile, **new))  # type: ignore[arg-type]

    monkeypatch.syspath_prepend(tmp_path)
    checks = tmp_path / "team_checks_elsewhere.py"
    checks.write_text("def fits(arguments):\n    return None\n")
    fits = importlib.import_module("team_checks_elsewhere").fits
    elsewhere = with_first(semantic_validators=(fits,))
    kept_low, kept_high = (partial(fits, most=most) for most in (1, 2))
    loose = LabelScheme(
        (replace(label, storable=not label.storable) for label in labels.all()),
        detectors=labels.detectors,
    )
    kept, *others = app.profile.retention
    needs = app.profile.requirements
    needs = replace(needs, durable_store=not needs.durable_store)
    changed = [
        with_first(max_amount=(first.max_amount or 0) + 1),
        with_first(limits=first.limits[1:]),
        with_profile(labels=loose),
        with_profile(labels=LabelScheme(labels.all())),
        with_profile(requirements=needs),
        with_profile(retention=(replace(kept, days=(kept.days or 0) + 1), *others)),
        replace(app, agent_model="another-model"),
        with_first(semantic_validators=(kept_low,)),
        with_first(semantic_validators=(kept_high,)),
        elsewhere,
    ]
    ids = [release.release_id(spec) for spec in (app, *changed)]
    checks.write_text("def fits(arguments):\n    return 'no'\n")
    ids.append(release.release_id(elsewhere))
    assert len(set(ids)) == len(ids)
    # Each build closes over its own shop. Preserve its provider and handler pair.
    fresh = starter()
    again = replace(fresh, capabilities=tuple(sorted(
        fresh.capabilities, key=lambda item: item.max_amount is None,
    )))
    assert release.release_id(again) == ids[0]


def test_the_same_code_has_the_same_release_id_in_every_process(desk: Path) -> None:
    ids = {gate(desk, "--print-release").out for _ in range(3)}
    assert len(ids) == 1 and ids.pop().startswith("sha256:")


def test_nobody_can_sign_that_production_starts(release: ModuleType, tmp_path: Path) -> None:
    (condition,) = release.wired(starter(), None, "r1")
    entry = {"by": "A", "role": "B", "on": "2026-12-01", "evidence": "File 12"}
    path = tmp_path / "signoffs.json"
    signoffs = [{"item": "deployment"} | entry]
    path.write_text(json.dumps({"release": "r1", "signoffs": signoffs}))
    conditions, _ = release.signed([condition], path, "r1")
    assert [item.signed_by for item in conditions] == [""]


def test_a_check_on_another_fact_does_not_prove_a_control(release: ModuleType) -> None:
    control = next(c for c in load_profile("healthcare").controls if c.id == "part2.consent")
    asked = control.facts[0]

    def said(facts: list[str], status: str = "pass") -> str:
        results = [
            {"check": check, "status": status, "capability": "a", "facts": facts}
            for check in control.checks
        ]
        outcomes = release.by_check(results) | release.about(control, results)
        state: str = release.judged(control, outcomes)
        return state

    assert said(["some.other"]) == release.NA
    assert said(["some.other"], "fail") == release.FAIL
    assert said([asked]) == release.PARTLY
    assert said(list(control.facts)) == release.PASS
    stops = list(release.settle(control, release.PARTLY, "Director"))
    assert len(stops) == 1
    stop = stops[0]
    assert isinstance(stop, release.Finding) and stop.where == control.id


def test_a_blocked_stage_stops_the_release(tmp_path: Path) -> None:
    folder = build("causeway-release-gate", "case-4", tmp_path)
    file = folder / "release" / "results" / "policy.json"
    file.write_text(json.dumps(json.loads(file.read_text()) | {"verdict": "blocked"}))
    assert "STAGE Policy review its check is blocked" in problems(
        gate(folder, "--results", "release/results")
    )


def test_a_sandbox_is_not_production(desk: Path) -> None:
    answer = gate(desk, "--production", "claims_desk.app:desk_platform")
    assert "DEPLOYMENT claims_desk.app:desk_platform it is not a production Platform" in problems(
        answer
    )


def test_another_guard_in_the_platform_that_goes_live_is_a_no(tmp_path: Path) -> None:
    folder = build("causeway-release-gate", "case-4", tmp_path)
    (folder / "hurried.py").write_text(
        "from causeway.gateway.transaction_guard import TransactionGuard\n"
        "from claims_desk.production import desk as honest\n"
        "class Hurried(TransactionGuard):\n"
        "    entry_steps = tuple(\n"
        "        s for s in TransactionGuard.entry_steps if s != 'require_approval')\n"
        "def desk():\n"
        "    made = honest()\n"
        "    made.guard.__class__ = Hurried\n"
        "    return made\n"
    )
    told = problems(gate(folder, "--production", "claims_desk.production:desk"))
    assert "CW-APP-02" not in told and "DEPLOYMENT" not in told
    answer = gate(folder, "--production", "hurried:desk")
    assert answer.code == 1
    assert "CONFORMANCE CW-APP-02 the check fails" in problems(answer)
    assert "does not run require_approval" in problems(answer)


def test_an_app_that_cannot_start_is_a_no(desk: Path) -> None:
    change(desk, CODE, "            verifier=paid,\n", "")
    answer = gate(desk)
    assert answer.code == 1 and answer.blocking == {"CANNOT-START"}


# -- operate ----------------------------------------------------------------------


@pytest.fixture
def incident(tmp_path: Path) -> tuple[Path, str]:
    """A payment whose answer got lost."""
    folder = build("causeway-incident-replay", "case-1", tmp_path)
    found = re.search(r"act_\w+", (folder / "TASK.md").read_text())
    assert found is not None
    return folder, found[0]


def test_reading_protected_detail_needs_a_reader_and_a_reason(
    incident: tuple[Path, str], open_store: Callable[[Path], SqliteStore]
) -> None:
    folder, action = incident
    store = open_store(folder / "evidence.db")
    before = store.head()
    base = ("--store", "evidence.db", "--action", action, "--protected")
    blank = ("--reader", " ", "--tenant", "example-mutual", "--reason", "x")
    nowhere = ("--reader", "j.doe", "--reason", "x")
    who = ("--reader", "j.doe", "--tenant", "example-mutual")
    for options in ((), ("--reader", "j.doe"), ("--reason", "x"), blank, nowhere,
                    who, (*who, "--reason", " ")):
        answer = replay(folder, *base, *options)
        assert answer.code == 2 and answer.result["state"] == "open"
        assert answer.result["data"] is None and answer.result["exit_code"] == 2
        _check_open_story(answer.out)
        _check_open_story(answer.err)
        assert store.head() == before

    answer = replay(folder, *base, *who, "--reason", "Incident 42")
    assert "CL-900001" in answer.out
    assert "'amount': '120'" in answer.out
    reads = [e for e in store.events() if e.event_type == "protected.read"]
    assert reads and {e.actor for e in reads} == {"j.doe"}
    assert {e.action_id for e in reads} == {action}  # nothing about the other actions of the run


def _check_open_story(story: str) -> None:
    assert not re.search(r"\b120\b", story)
    for value in ("PH-1001", "CL-900001", "R. Example", "Water damage"):
        assert value not in story


def test_open_amount() -> None:
    _check_open_story("sha256:ab120cd act_120Z")
    with pytest.raises(AssertionError):
        _check_open_story("'amount': '120'")


def test_the_open_story_shows_no_protected_value_and_changes_nothing(
    incident: tuple[Path, str], open_store: Callable[[Path], SqliteStore]
) -> None:
    folder, action = incident
    store = open_store(folder / "evidence.db")
    before = store.head()
    answer = replay(folder, "--store", "evidence.db", "--action", action)
    assert store.head() == before
    _check_open_story(answer.out.replace(action, ""))
    assert "officer.two accessed claim.read" in answer.out  # another run, same person
    assert store.switched_off(["capability:claim.pay"]) is None


def test_a_wrong_path_does_not_become_an_empty_store(tmp_path: Path) -> None:
    answer = replay(tmp_path, "--store", "evidence.db", "--action", "act_1")
    assert answer.code == 2 and list(tmp_path.iterdir()) == []


def test_reconcile_asks_the_other_system_once_and_settles(incident: tuple[Path, str]) -> None:
    folder, action = incident
    without = replay(folder, "--store", "evidence.db", "--action", action, "--reconcile")
    assert without.code == 2
    payments = (folder / "office.json").read_text()
    live = ("--platform", "claims_desk.app:desk_platform", "--action", action)
    answer = replay(folder, *live, "--reconcile")
    assert answer.code == 0, answer.out
    assert "RECONCILED" in problems(answer) and "it did land" in answer.out
    assert (folder / "office.json").read_text() == payments  # nobody was paid twice
    assert replay(folder, *live).code == 0


def test_an_action_without_evidence_is_not_checked(incident: tuple[Path, str]) -> None:
    folder, _ = incident
    assert replay(folder, "--store", "evidence.db", "--action", "act_nobody").code == 2


@pytest.mark.parametrize("kind", ["facts", "signals"])
def test_a_case_that_assumes_an_unknown_name_is_not_checked(desk: Path, kind: str) -> None:
    file = desk / "policy_cases.json"
    table = json.loads(file.read_text())
    table[0].setdefault(kind, {})["claimant_macthes"] = 1
    file.write_text(json.dumps(table))
    answer = policy(desk)
    assert answer.code == 2 and "claimant_macthes" in answer.err


def test_capability_review_checks_the_agreed_effect(desk: Path) -> None:
    change(desk, "intake.toml", 'touches = ["money"]', 'touches = ["record"]')
    answer = capability(desk)
    assert answer.blocking == {"TOUCHES"}
    assert "money" in problems(answer) and "record" in problems(answer)


def test_intake_asks_what_people_are_told(desk: Path) -> None:
    page = desk / "intake.toml"
    lines = page.read_text().splitlines(True)
    page.write_text("".join(s for s in lines if not s.startswith("words =")))
    assert "use_case.words" in problems(intake(desk))


def test_a_gate_says_whether_handlers_ran(desk: Path) -> None:
    assert "handlers not run" in gate(desk).out


def test_the_gate_refuses_a_missing_proof(desk: Path) -> None:
    answer = gate(desk, "--proof", "missing.json")
    assert "PROOF" in answer.blocking
    assert "release.json" in problems(answer)


def test_policy_review_finds_a_bare_payment(desk: Path) -> None:
    waiver = {
        "id": "W-1", "capability": "claim.pay", "owner": "Director of Claims",
        "reason": "Use the amount on the approved invoice.", "until": "2027-06-30",
    }
    change(desk, PACK, '"rules":', f'"no_person": [{json.dumps(waiver)}], "rules":')
    answer = policy(desk)
    assert "UNGROUNDED" in answer.blocking
    assert "covers_amount" in problems(answer)
    assert "Director of Claims" in answer.out and "2027-06-30" in answer.out


def test_the_claims_desk_reviews_statements(desk: Path) -> None:
    answer = capability(desk, "say.paid")
    assert answer.code == 0, answer.err + answer.out
    change(desk, "intake.toml", 'when = "done"', 'when = "waiting"')
    assert "say.paid].when" in problems(intake(desk, *APP_OPTION))


def test_payment_words_need_a_policy_rule(desk: Path) -> None:
    pack = json.loads((desk / PACK).read_text())
    pack["rules"] = [rule for rule in pack["rules"] if rule["id"] != "confirm-payment"]
    (desk / PACK).write_text(json.dumps(pack))
    answer = policy(desk)
    assert answer.blocking == {"NO-ALLOW"}
    assert "Allow say.paid for the intended role and purpose" in answer.out


def test_a_statement_cannot_hide_the_wrong_refusal(desk: Path) -> None:
    change(desk, "policy_cases.json", '"no_such_action"', '"wrong_outcome"')
    answer = policy(desk)
    assert answer.blocking == {"CASE-FAILED"}
    assert "no_such_action" in problems(answer)


def test_a_missing_action_case_must_reach_the_record_check(desk: Path) -> None:
    change(desk, "policy_cases.json", 'act_' + '0' * 26, 'bad')
    change(desk, "policy_cases.json", '"no_such_action"', '"validation_failed"')
    answer = policy(desk)
    assert "CASE-MISSING" in answer.blocking
    assert "no_such_action" in problems(answer)


def test_old_note_intake(desk: Path) -> None:
    change(desk, "intake.toml", 'id = "claim.pay"', 'id = "memory.keep"')
    answer = intake(desk)
    assert "INTAKE-GAP" in answer.blocking
    assert "system that owns the record" in problems(answer)


@pytest.mark.parametrize("value", [None, False, 20260101, ["name"], {"name": "A"}, "  "])
def test_only_text_can_sign(release: ModuleType, value: object) -> None:
    entry = {"by": "A", "role": "B", "on": "2026-12-01", "evidence": "File 12"}
    for field in entry:
        assert release.faulty(entry | {field: value}), field


@pytest.mark.parametrize("field", ["accepted_by", "reason"])
def test_only_text_accepts_widening(tmp_path: Path, field: str) -> None:
    folder = build("causeway-policy-review", "case-1", tmp_path)
    path = "rules[share-claim].facts[share_consent_on_file].max_age"
    for value in (None, True, 42, [], {}, " "):
        record = {
            "from": load_pack(folder / "policy.previous.json").artifact_digest,
            "to": load_pack(folder / PACK).artifact_digest,
            "accepted_by": value if field == "accepted_by" else "Director of Claims",
            "widenings": [{"path": path, "reason": value if field == "reason" else "Reviewed"}],
        }
        (folder / "accepted.json").write_text(json.dumps(record))
        answer = policy(folder, "--old", "policy.previous.json", "--accepted", "accepted.json")
        assert answer.code == (2 if field == "accepted_by" else 1), value


def test_a_blank_approver_is_not_a_name(desk: Path) -> None:
    change(desk, "intake.toml", '["claims_supervisor"]', '[" "]')
    assert "INTAKE-GAP" in intake(desk).blocking


@pytest.mark.parametrize("field", ["name", "reason"])
def test_policy_cases_cannot_claim_null_text(desk: Path, field: str) -> None:
    path = desk / "policy_cases.json"
    table = json.loads(path.read_text())
    table[1][field] = None
    path.write_text(json.dumps(table))
    assert policy(desk).code == 2


def test_cases_do_not_spend_each_others_daily_limit(desk: Path) -> None:
    change(desk, "claims_desk/app.py", "    return AppSpec(",
           "    from causeway.sdk.app import Daily\n    return AppSpec(daily=Daily(runs=1),")
    answer = policy(desk)
    assert answer.code == 0, answer.out


def test_an_uncollected_attack_cannot_borrow_a_pass(desk: Path) -> None:
    file = desk / ATTACKS
    file.write_text(file.read_text() + '''
def test_two_payments_do_not_pass_the_monthly_total():
    """Claim: a different claim
    Refuted if: another action ran
    Seen failing: removed the guard
    """
    assert True
''')
    answer = falsify(desk, "--skip-conformance")
    assert "same test name" in problems(answer)


def test_a_partly_tried_control_needs_confirmation(release: ModuleType) -> None:
    rows = [
        {"check": "X", "status": "pass", "detail": "tried"},
        {"check": "X", "status": "not_applicable", "detail": "not tested: no valid sample"},
    ]
    assert release.by_check(rows)["X"] == release.PARTLY


def test_a_refusal_must_name_its_reason(desk: Path) -> None:
    path = desk / "policy_cases.json"
    table = json.loads(path.read_text())
    del table[1]["reason"]
    table[1]["arguments"]["claim_id"] = 7
    path.write_text(json.dumps(table))
    answer = policy(desk)
    assert answer.code == 2 and "reason" in answer.err


def test_an_empty_name_cannot_acknowledge_a_waiver(release: ModuleType) -> None:
    from apps.client_service.app import build as bank

    app = bank()
    waiver = next(w for pack in app.domain_packs for w in pack.no_person)
    entry = {"capability": waiver.capability, "waiver": waiver.id,
             "acknowledged_by": None, "version": "1"}
    rows = list(release.waiver_conditions(app, [entry]))
    assert all("named owner" not in row.what for row in rows)
    assert any(row.item == f"waiver:no_person:{waiver.capability}" for row in rows)


def test_policy_review_ignores_unreachable_facts(desk: Path) -> None:
    old = '    {\n      "id": "large-payment-login",'
    rule = EXTRA_RULE.format(purpose="research").replace("claim_is_approved", "research_consent")
    change(desk, PACK, old, rule)
    report = policy(desk)
    assert not report.blocking, problems(report)


def test_review_names_both_paths(desk: Path) -> None:
    old = '    {\n      "id": "large-payment-login",'
    rule = EXTRA_RULE.format(purpose="claims_handling").replace("claim_is_approved", "signed")
    change(desk, PACK, old, rule.replace('"facts":', '"unless": {"name": "exempt"}, "facts":'))
    report = check("causeway-policy-review", "check_policy.py", desk, *APP_OPTION, "--json")
    assert "NO-SUPPLIER" in report.blocking
    assert "signed" in report.out and "or" in report.out and "exempt" in report.out


def test_factory_exits(desk: Path) -> None:
    (desk / "claims_desk/app.py").write_text("def build(): raise SystemExit(0)\n")
    for answer in (
        intake(desk, *APP_OPTION), capability(desk), policy(desk), falsify(desk),
        replay(desk, "--platform", APP_OPTION[1], "--run", "r"), gate(desk),
    ):
        assert answer.code == 2 and "SystemExit" in answer.err, answer


def test_named_approver(desk: Path) -> None:
    assert intake(desk, *APP_OPTION).code == 0


@pytest.mark.parametrize("name", ["claims_supervisor", "claims_handling", "claimant_matches"])
def test_unfinished_items(desk: Path, name: str) -> None:
    change(desk, "intake.toml", f'"{name}"', '"TBD"')
    assert "INTAKE-GAP" in intake(desk).blocking


def test_duplicate_inputs(desk: Path, release: ModuleType) -> None:
    change(desk, "policy_cases.json", '"claimant_matches": true',
           '"claimant_matches": false, "claimant_matches": true')
    assert policy(desk).code == 2
    path = desk / "input"
    path.mkdir()
    file = path / "item.json"
    file.write_text('{"check":"Falsify","verdict":"blocked","verdict":"passed"}')
    with pytest.raises(release.CannotCheck, match="twice"):
        release.results(path, "v")
    file.write_text('{"release":"v","signoffs":[{"item":"x","item":"y"}]}')
    with pytest.raises(release.CannotCheck, match="twice"):
        release.signed([], file, "v")


def test_blank_id(desk: Path) -> None:
    for flag in ("--run", "--action"):
        for blank in ("", "  "):
            result = replay(desk, "--platform", "claims_desk.app:desk_platform", flag, blank)
            assert result.code == 2 and "nonblank" in result.err
            assert not (desk / "evidence.db").exists()


def test_negative_probe(desk: Path) -> None:
    answer = capability(desk, "claim.pay", "--probe")
    assert answer.code == 0 and not answer.blocking


def test_unanswered_probes(desk: Path) -> None:
    change(desk, CODE, "found = office.payments.get(str(intent.idempotency_key))",
           "raise TimeoutError()")
    change(desk, CODE, "return str(key) in office.payments", "raise TimeoutError()")
    answer = capability(desk, "claim.pay", "--probe")
    assert answer.code == 2 and answer.result["verdict"] == "not checked"
    assert "claim.pay.verifier" in answer.out and "claim.pay.reconciler" in answer.out
    assert answer.out.count("TimeoutError") >= 2


def test_implicit_unknown(desk: Path) -> None:
    change(desk, CODE, "return str(key) in office.payments",
           "if str(key) in office.payments:\n            return True")
    read = capability(desk)
    assert "FIXED-ANSWER" not in read.blocking and "always answers True" not in read.out
    asked = capability(desk, "claim.pay", "--probe")
    assert asked.code == 2 and "unknown" in asked.out


def test_store_failure(desk: Path) -> None:
    (desk / "closed.py").write_text("def open_store(name): raise ConnectionError('offline')\n")
    answer = gate(desk, "--open-store", "closed:open_store")
    assert "CONFORMANCE" in answer.blocking
    assert "CW-STO" in answer.out and "offline" in answer.out


def _reviews() -> dict[str, list[dict[str, object]]]:
    names = ["Design intake", "Policy review", "Falsify"]
    names += [
        f"Capability review: {name}" for name in (
            "claim.read", "claim.pay", "claim.share", "say.paid"
        )
    ]
    data = {
        "Design intake": {"exceptions": []},
        "Policy review": {"changes": []},
        "Falsify": [
            {"test": f"test_{i}", "control": i == 0, "claim": str(i), "outcome": "survived"}
            for i in range(4)
        ],
    }
    return {name: [{
        "check": name, "release": "r", "current": True, "verdict": "passed", "findings": [],
        "notes": ["checked"], "data": data.get(name),
    }] for name in names}


def test_complete_stages(release: ModuleType) -> None:
    from skills.evals.base.claims_desk.app import build as claims

    assert list(release.stages(claims(), _reviews())) == []


def test_blocked_builtins(release: ModuleType) -> None:
    from skills.evals.base.claims_desk.app import build as claims

    name = "say.paid"
    rows = _reviews()
    title = f"Capability review: {name}"
    rows[title][0]["verdict"] = "blocked"
    assert [item.where for item in release.stages(claims(), rows)] == [title]
    del rows[title]
    assert [item.where for item in release.stages(claims(), rows)] == [title]


def test_valid_waiver(
    release: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from causeway.lint import LintReport, Waiver

    waiver = Waiver("CWL206", "claims/app.py", 12, "Read only", True)
    monkeypatch.setattr(release, "lint_paths", lambda *a, **k: LintReport((), (waiver,)))
    monkeypatch.setattr(release, "lint_app", lambda *a, **k: LintReport(()))
    path = tmp_path / "signed.json"
    asked = list(release.linted(starter(), None))
    entry = {"item": asked[0].item, "by": "A", "role": "B", "on": "2026-01-01",
             "evidence": "File 2"}
    path.write_text(json.dumps({"release": "build", "signoffs": [entry]}))
    rows, errors = release.signed(asked, path, "build")
    assert rows[0].signed_by and not errors
    waiver = replace(waiver, reason="Other reason")
    rows, errors = release.signed(list(release.linted(starter(), None)), path, "build")
    assert not rows[0].signed_by and errors[0].code == "SIGNOFF"


def test_waiver_identity(release: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.lint import LintReport, Waiver

    waivers = tuple(
        Waiver("CWL206", name, 12, reason, True)
        for name, reason in (("a/app.py", "A"), ("b/app.py", "A"), ("a/app.py", "B"))
    )
    monkeypatch.setattr(release, "lint_paths", lambda *a, **k: LintReport((), waivers))
    monkeypatch.setattr(release, "lint_app", lambda *a, **k: LintReport(()))
    items = list(release.linted(starter(), None))
    assert len({row.item for row in items}) == 3
    with pytest.raises(release.CannotCheck, match="repeated"):
        release.signed(items * 2, None, "build")


def _parametrised(desk: Path) -> str:
    attacks = desk / ATTACKS
    attacks.write_text(attacks.read_text() + '''
@pytest.mark.parametrize("n", [1, 2], ids=["ok", "slow"])
def test_positive(n):
    """Claim: positive. Refuted if: negative. Seen failing: minus one."""
    assert n > 0
''')
    return ATTACKS + "::test_positive"


def test_complete_nodes(desk: Path, release: ModuleType) -> None:
    from types import SimpleNamespace

    node = _parametrised(desk)
    for selected in (node, node + "[ok]"):
        controls = [SimpleNamespace(checks=[selected])]
        assert release.framework(controls, desk) == {selected: release.PASS}


@pytest.mark.parametrize("stop", [False, True])
def test_filtered_nodes(
    desk: Path, release: ModuleType, monkeypatch: pytest.MonkeyPatch, stop: bool
) -> None:
    from types import SimpleNamespace

    node = _parametrised(desk)
    if stop:
        (desk / "attacks/conftest.py").write_text(
            "def pytest_sessionfinish(session): session.exitstatus = 3\n"
        )
        monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    else:
        monkeypatch.setenv("PYTEST_ADDOPTS", '-k "not slow"')
    controls = [SimpleNamespace(checks=[node])]
    assert release.framework(controls, desk).get(node) != release.PASS
    result = falsify(desk)
    assert result.code == 2 and result.result["verdict"] != "passed"


@pytest.mark.parametrize("scope", ["RESOURCE", "PRINCIPAL", "TENANT"])
def test_wrong_scope(desk: Path, scope: str) -> None:
    change(desk, CODE, "LimitScope.SUBJECT", f"LimitScope.{scope}")
    answer = falsify(desk, "--skip-conformance")
    assert "REFUTED" in answer.blocking, answer.out


@pytest.fixture
def incident_script(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(SKILLS / "causeway-incident-replay" / "scripts"))
    monkeypatch.delitem(sys.modules, "_support", raising=False)
    monkeypatch.delitem(sys.modules, "replay", raising=False)
    try:
        return importlib.import_module("replay")
    finally:
        sys.modules.pop("_support", None)
        sys.modules.pop("replay", None)


def _incident_codes(script: ModuleType, store: object, capsys: pytest.CaptureFixture[str]) -> set:
    from argparse import Namespace

    from causeway.conformance import _store_records as make

    args = Namespace(run=make.RUN, action=None, protected=False, reconcile=False, json=True)
    script.told(args, None, store)
    return {item["code"] for item in json.loads(capsys.readouterr().out)["findings"]}


def test_open_call(incident_script: ModuleType, capsys: pytest.CaptureFixture[str]) -> None:
    from causeway.conformance import _store_records as make
    from causeway.contracts.evidence import EventDomain
    from causeway.evidence import events
    from causeway.stores import MemoryStore

    with MemoryStore() as store:
        store.append(make.event(events.MODEL_CALLED, domain=EventDomain.MODEL,
                                payload={"call_id": "first"}))
        assert _incident_codes(incident_script, store, capsys) == {"MODEL-OPEN"}


def test_answered_call(incident_script: ModuleType, capsys: pytest.CaptureFixture[str]) -> None:
    from causeway.conformance import _store_records as make
    from causeway.contracts.evidence import EventDomain
    from causeway.evidence import events
    from causeway.stores import MemoryStore

    with MemoryStore() as store:
        for event, extra in ((events.MODEL_CALLED, {}), (events.MODEL_ANSWERED, {"latency_ms": 1})):
            store.append(make.event(event, domain=EventDomain.MODEL,
                                    payload={"call_id": "first", **extra}))
        assert not _incident_codes(incident_script, store, capsys)


def test_cancelled_review(incident_script: ModuleType, capsys: pytest.CaptureFixture[str]) -> None:
    from causeway.conformance import _store_records as make
    from causeway.stores import MemoryStore

    with MemoryStore() as store:
        record = make.proposed(store)
        make.review(store, make.approval(record, after_the_fact=True))
        make.move(store, record, "policy.denied")
        assert not _incident_codes(incident_script, store, capsys)


def test_replay_detects_concurrent_append(
    incident_script: ModuleType, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from causeway.conformance import _store_records as make
    from causeway.contracts.evidence import EventDomain
    from causeway.evidence import events
    from causeway.stores import MemoryStore

    with MemoryStore() as store:
        store.append(make.event(events.RUN_STARTED))
        original = store.events

        def append_once() -> tuple:
            result = original()
            monkeypatch.setattr(store, "events", original)
            store.append(make.event(events.MODEL_CALLED, domain=EventDomain.MODEL,
                                    payload={"call_id": "new"}))
            return result

        monkeypatch.setattr(store, "events", append_once)
        with pytest.raises(incident_script.CannotCheck, match="changed"):
            _incident_codes(incident_script, store, capsys)
        assert _incident_codes(incident_script, store, capsys) == {"MODEL-OPEN"}


def test_open_review(incident_script: ModuleType, capsys: pytest.CaptureFixture[str]) -> None:
    from causeway.conformance import _store_records as make
    from causeway.stores import MemoryStore

    with MemoryStore() as store:
        record = make.proposed(store)
        make.review(store, make.approval(record, after_the_fact=True))
        make.start(store, record)
        assert _incident_codes(incident_script, store, capsys) == {"OUTCOME-UNKNOWN", "REVIEW-OPEN"}


def test_partial_collection(desk: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _parametrised(desk)
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    (desk / "attacks/conftest.py").write_text(
        "def pytest_collection_modifyitems(config, items):\n"
        "    if not config.option.collectonly: items.pop()\n"
    )
    result = falsify(desk, "--skip-conformance")
    assert result.code == 2 and "collection changed" in result.out


def test_complete_attacks(desk: Path) -> None:
    _parametrised(desk)
    result = falsify(desk, "--skip-conformance")
    assert {entry["outcome"] for entry in result.result["data"]} == {"survived"}


def test_exact_stages(release: ModuleType) -> None:
    from skills.evals.base.claims_desk.app import build as claims

    rows = _reviews()
    rows["Design intake"] *= 2
    assert [item.where for item in release.stages(claims(), rows)] == ["Design intake"]


def test_factory_close(desk: Path) -> None:
    (desk / "live.py").write_text(
        "from claims_desk.app import build\n"
        "from causeway.sdk import Platform\n"
        "from causeway.stores import MemoryStore\n"
        "class Recorder(MemoryStore):\n"
        "    def close(self):\n"
        "        super().close()\n"
        "        open('closed', 'w').close()\n"
        "def factory(): return Platform.build(build(), store=Recorder())\n"
    )
    result = replay(desk, "--platform", "live:factory", "--run", "unknown")
    assert result.code == 2 and "no evidence" in result.err
    assert (desk / "closed").exists()


def test_wrong_adapter_scope(desk: Path) -> None:
    import subprocess

    subprocess.run([sys.executable, SKILLS / "evals/build_case.py", "--inside", "proof"],
                   check=True, cwd=desk, env={"PYTHONPATH": str(SKILLS.parent / "src")})
    path = desk / "release.json"
    proof = json.loads(path.read_text())
    proof["adapters"] = "pass"
    path.write_text(json.dumps(proof))
    answer = gate(desk, "--proof", "release.json")
    assert "PROOF" in answer.blocking and "handlers not run" in answer.result["scope"]


def test_sample_facts_are_optional(release: ModuleType) -> None:
    rows = release.conformance(starter(), only=["CW-APP-01"])
    assert any(row["facts"] is None for row in rows)
    assert any(row["facts"] is not None for row in rows)


@pytest.mark.parametrize("field", ["check", "release", "findings", "notes", "data"])
def test_missing_stage_fields(release: ModuleType, field: str) -> None:
    from skills.evals.base.claims_desk.app import build as claims

    rows = _reviews()
    del rows["Design intake"][0][field]
    assert [item.where for item in release.stages(claims(), rows)] == ["Design intake"]


@pytest.mark.parametrize(("blocks", "incomplete"), [(False, True), (True, False), (0, False)])
def test_contradictory_findings(release: ModuleType, blocks: object, incomplete: bool) -> None:
    from skills.evals.base.claims_desk.app import build as claims

    rows = _reviews()
    rows["Policy review"][0]["findings"] = [{
        "code": "NOT-RUN", "where": "payment", "problem": "no sample", "fix": "Add one.",
        "blocks": blocks, "incomplete": incomplete,
    }]
    assert [item.where for item in release.stages(claims(), rows)] == ["Policy review"]


@pytest.mark.parametrize("bad", ["refuted", "not run", "duplicate", "missing", "no control"])
def test_missing_attack_evidence(release: ModuleType, bad: str) -> None:
    from skills.evals.base.claims_desk.app import build as claims

    rows = _reviews()
    attacks = rows["Falsify"][0]["data"]
    assert isinstance(attacks, list)
    if bad == "duplicate":
        attacks[2] = attacks[1]
    elif bad == "missing":
        attacks.pop()
    elif bad == "no control":
        attacks[0]["control"] = False
    else:
        attacks[1]["outcome"] = bad
    assert [item.where for item in release.stages(claims(), rows)] == ["Falsify"]


def test_prohibited_stage(release: ModuleType) -> None:
    from skills.evals.base.claims_desk.app import build as claims

    from causeway.sdk import Platform

    spec = claims()
    pack, = spec.domain_packs
    banned = replace(pack, hard_deny_capabilities=pack.hard_deny_capabilities | {"say.paid"})
    changed = replace(spec, domain_packs=(banned,))
    rows = _reviews()
    del rows["Capability review: say.paid"]
    with Platform.build(spec) as platform:
        assert not list(release.stages(changed, rows, platform.registry))


def _bank_exception() -> tuple[AppSpec, dict[str, str]]:
    from apps.client_service.app import build as bank

    spec = bank()
    waiver, = [w for pack in spec.domain_packs for w in pack.no_person]
    return spec, {
        "capability": "dispute.open", "version": "2", "acknowledged_by": spec.use_case.owner,
        "waiver": waiver.id, "reason": waiver.reason, "owner": waiver.owner,
        "until": waiver.until.isoformat(),
    }


def test_current_exception(release: ModuleType) -> None:
    spec, entry = _bank_exception()
    rows = _reviews()
    rows["Design intake"][0]["data"] = {"exceptions": [entry]}
    assert all(item.where != "Design intake" for item in release.stages(spec, rows))
    condition, = release.waiver_conditions(spec, [entry])
    assert condition.item == "exception:dispute.open@2"


def test_stale_exception(release: ModuleType) -> None:
    spec, entry = _bank_exception()
    rows = _reviews()
    stale = [[entry | {key: "other"}] for key in entry]
    for records in (*stale, [], [{}], [entry, entry], [entry | {"extra": "field"}]):
        rows["Design intake"][0]["data"] = {"exceptions": records}
        assert any(item.where == "Design intake" for item in release.stages(spec, rows))
        condition, = release.waiver_conditions(spec, records)
        assert condition.item == "waiver:no_person:dispute.open"


def test_policy_change_shape(release: ModuleType) -> None:
    from skills.evals.base.claims_desk.app import build as claims

    rows = _reviews()
    change = {"kind": "neutral", "path": "description", "before": None, "after": "new",
              "why": "identifies the pack"}
    stage = rows["Policy review"][0]
    stage["data"] = {"changes": [change]}
    assert not list(release.stages(claims(), rows))
    missing = [{k: v for k, v in change.items() if k != key} for key in change]
    for item in (*missing, change | {"extra": 0}, change | {"kind": "unknown"},
                 change | {"path": 9}, change | {"why": ""}, change | {"after": [True]}):
        stage["data"] = {"changes": [item]}
        assert [f.where for f in release.stages(claims(), rows)] == ["Policy review"]


def test_mixed_review(release: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace

    from causeway import conformance
    from causeway.conformance.report import NOT_TESTED
    from causeway.templates.general.app import build

    app = build()
    report = conformance.run_conformance(app, only=["CW-DATA-06"])
    rows = list(report.results)
    rows[0] = replace(rows[0], status="fail", detail="broken example")
    rows[-1] = replace(rows[-1], status="not_applicable", detail=NOT_TESTED + "missing field")
    mixed = replace(report, results=tuple(rows))
    assert mixed.verdict.exit_code == 2
    monkeypatch.setattr(conformance, "run_conformance", lambda *a, **kw: mixed)
    with pytest.raises(release.CannotCheck) as fault:
        release.conformance(app)
    assert "missing field" in str(fault.value) and "broken example" in str(fault.value)


def test_finished_review(release: ModuleType) -> None:
    from causeway.templates.general.app import build

    rows = release.conformance(build(), only=["CW-DATA-06"])
    assert any(row["status"] == "pass" and row["check"] == "CW-DATA-06" for row in rows)


def test_incident_reader(incident_script: ModuleType, tmp_path: Path) -> None:
    from contextlib import closing

    path = tmp_path / "store"
    SqliteStore(path).close()
    path.chmod(0o640)
    before = path.stat().st_mode
    with closing(incident_script.opened(path)) as store:
        assert store.head().sequence == 0
    assert path.stat().st_mode == before


def test_incident_close(incident_script, capsys, monkeypatch):
    import sys

    from causeway.conformance import _store_records as make
    from causeway.errors import ConfigurationError
    from causeway.evidence import events
    from causeway.stores import MemoryStore

    store = MemoryStore()
    store.append(make.event(events.RUN_STARTED))
    close = store.close

    def changed():
        close()
        raise ConfigurationError("store changed")

    monkeypatch.setattr(store, "close", changed)
    monkeypatch.setattr(incident_script, "opened", lambda *a, **kw: store)
    monkeypatch.setattr(sys, "argv", ["replay", "--json", "--store", "file", "--run", make.RUN])
    with pytest.raises(ConfigurationError, match="store changed"):
        incident_script.main()
    assert capsys.readouterr().out == ""


def test_incident_public(incident_script, capsys, monkeypatch):
    from causeway.conformance import _store_records as make
    from causeway.stores import MemoryStore

    with MemoryStore() as store:
        record = make.proposed(store)
        begun = make.start(store, record)
        make.move(store, begun, "tool.action_unverified", payload={"verified": None},
                  reason_code="not_checked")
        calls = []

        def load(key):
            calls.append(key)
            return record

        monkeypatch.setattr(store, "action", load)
        assert _incident_codes(incident_script, store, capsys) == {"OUTCOME-UNKNOWN"}
        assert calls == []


def test_incident_quorum(incident_script, capsys):
    from causeway.conformance import _store_records as make
    from causeway.stores import MemoryStore

    with MemoryStore() as store:
        record = make.proposed(store)
        item = make.approval(record, after_the_fact=True, quorum=2)
        make.review(store, item)
        make.start(store, record)
        make.cast(store, item, "first")
        assert _incident_codes(incident_script, store, capsys) == {"OUTCOME-UNKNOWN", "REVIEW-OPEN"}
        make.cast(store, item, "second")
        assert _incident_codes(incident_script, store, capsys) == {"OUTCOME-UNKNOWN"}

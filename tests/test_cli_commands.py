"""Each command, on its good answer, on a finding, and when it cannot run."""

from __future__ import annotations

import importlib
import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from causeway.adapters.tools import dispatch
from causeway.authority.ecdsa import EcdsaSigner
from causeway.authority.signer import HmacSigner
from causeway.cli import main
from causeway.cli.check import _prove, _run_tests
from causeway.cli.loading import read_key
from causeway.conformance import run_conformance
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import WorkloadIdentity
from causeway.contracts.policy import Effect
from causeway.contracts.store import ActionStatus
from causeway.errors import ApprovalRequired, ConfigurationError, OutcomeUnknown, StoreUnavailable
from causeway.evidence import anchor, export_jsonl, read_anchor, write_anchor
from causeway.policy.people import always_asked
from causeway.profiles import (
    Control,
    ControlStatus,
    Coverage,
    available_profiles,
    load_profile,
)
from causeway.sdk.app import NOBODY, AppSpec
from causeway.sdk.platform import Platform
from causeway.stores import MemoryStore, SqliteStore
from causeway.templates import available_templates
from causeway.templates.general.app import build, staff
from guard_kit import raising

APP = "causeway.templates.general.app:build"
Run = Callable[..., tuple[int, Any]]


@pytest.fixture
def run(capsys: pytest.CaptureFixture[str]) -> Run:
    """Run a command with ``--json`` and return its exit code and document."""

    def go(*arguments: str) -> tuple[int, Any]:
        code = main([*arguments, "--json"])
        return code, json.loads(capsys.readouterr().out)

    return go


# -- the app option -------------------------------------------------------------


@pytest.mark.parametrize(
    "reference",
    [
        "causeway.templates.general.app",
        ":build",
        "no_such_module:build",
        "causeway.templates.general.app:missing",
        "causeway.templates.general.app:staff",
        "causeway.templates.general.facts:Shop",
        "sys:exit",
    ],
)
def test_an_app_that_does_not_load_is_not_a_finding(run: Run, reference: str) -> None:
    code, document = run("capabilities", "--app", reference)
    assert code == 2 and document["ok"] is False


@pytest.mark.parametrize("name", ["made", "live", "make_app", "make_live"])
def test_app_may_be_the_value_or_a_function(
    run: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.syspath_prepend(tmp_path)
    (tmp_path / f"by_{name}.py").write_text(
        "from causeway.templates.general.app import build\n"
        "from causeway.sdk.platform import Platform\n"
        "made = build()\nlive = Platform.build(made)\n"
        "def make_app(): return made\ndef make_live(): return live\n"
    )
    assert run("capabilities", "--app", f"by_{name}:{name}")[0] == 0


@pytest.mark.parametrize(
    ("name", "said"),
    [("staff", "no arguments"), ("PURPOSES", "is a tuple"), ("gone", "nothing called 'gone'")],
)
def test_anything_else_is_explained(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    said: str,
) -> None:
    monkeypatch.syspath_prepend(tmp_path)
    (tmp_path / "odd_app.py").write_text("PURPOSES = ()\ndef staff(person): ...\n")
    assert main(["capabilities", "--app", f"odd_app:{name}"]) == 2
    shown = capsys.readouterr()
    assert said in shown.err + shown.out


def test_help_says_that_app_runs_code(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as leaving:
        main(["capabilities", "--help"])
    assert leaving.value.code == 0
    assert "imports and runs that code" in " ".join(capsys.readouterr().out.split())


def test_what_an_app_prints_does_not_break_the_json(
    run: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "noisy_app.py").write_text(
        "print('hello')\nfrom causeway.templates.general.app import build\n"
    )
    code, document = run("capabilities", "--app", "noisy_app:build")
    assert code == 0 and document["app"] == "starter-app"


def test_text_from_an_app_cannot_drive_the_terminal(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sly_app.py").write_text(
        "from dataclasses import replace\n"
        "from causeway.templates.general.app import build as b\n"
        "def build():\n"
        "    a = b(); c, d = a.capabilities\n"
        "    return replace(a, capabilities=(replace(c, summary='x\\x1b[2Jy'), d))\n"
    )
    assert main(["capabilities", "--app", "sly_app:build"]) == 0
    assert "\x1b" not in capsys.readouterr().out


# -- looking --------------------------------------------------------------------


def test_capabilities_lists_the_tool_a_model_gets(run: Run) -> None:
    code, document = run("capabilities", "--app", APP)
    assert code == 0
    (read, refund) = document["capabilities"]
    assert (read["risk_tier"], refund["risk_tier"]) == (1, 3)
    assert refund["approved_by"] == ["refund_approver"] and refund["undo"] == "no"
    assert refund["tool"]["name"] == "refund_issue"


def test_graph_draws_workflows_and_says_when_there_are_none(run: Run) -> None:
    code, document = run("graph", "--app", "apps.client_service.app:build")
    assert code == 0 and all(g.startswith("flowchart TD") for g in document["workflows"].values())
    assert run("graph", "--app", APP)[0] == 2


@pytest.mark.parametrize(
    ("option", "said"),
    [
        (("--fact", "order.in_retrun_window=false"), "did you mean 'order.in_return_window'"),
        (("--fact", "zzz=true"), "no provider or rule knows a fact 'zzz'"),
        (("--signal", "injection_probabilty=0.9"), "did you mean 'injection_probability'"),
    ],
)
def test_simulate_refuses_a_name_nobody_knows(
    capsys: pytest.CaptureFixture[str], option: tuple[str, str], said: str
) -> None:
    """Dropped in silence, the misspelled `false` above left the answer at "review"."""
    ask = ["policy", "simulate", "--app", APP, "refund.issue", "--all-facts", *option]
    assert main(ask) == 2
    shown = capsys.readouterr()
    assert said in shown.err + shown.out


def test_simulate_says_why_a_person_is_asked(run: Run) -> None:
    ask = ("policy", "simulate", "--all-facts", "--app")
    _, document = run(*ask, APP, "refund.issue")
    why = document["person_asked_because"]
    assert why[0] == "it cannot be undone and is R3"
    assert "rule care-refunds-returns asks for it" in why
    assert run(*ask, APP, "order.read")[1]["person_asked_because"] == []
    signal = ("--signal", "injection_probability=0", "--signal", "egress_probability=0")
    doubted = run(*ask, APP, "order.read", *signal, "--signal", "anomaly=1")[1]
    assert (doubted["effect"], len(doubted["person_asked_because"])) == ("review", 1)


@pytest.mark.parametrize("name", ["client_service", "patient_access", "benefits_casework"])
def test_the_reasons_agree_with_the_engine(name: str) -> None:
    """The text is worked out beside the engine, so compare it with what the engine does."""
    spec = importlib.import_module(f"apps.{name}.app").build()
    packs = (spec.profile.guardrails, *spec.domain_packs)
    agreed = 0
    with Platform.build(spec) as platform:
        for sample in spec.samples:
            capability = platform.registry.get(sample.capability)
            started = platform.begin(
                principal=sample.principal,
                workload=WorkloadIdentity("t", "1", "t", attested=True),
                purpose=sample.purpose,
                capabilities=frozenset({sample.capability}),
                subject=sample.subject if sample.subject is not None else NOBODY,
            )
            decision = platform.guard.simulate(
                capability_id=sample.capability,
                arguments=sample.arguments,
                delegation=started.delegation,
                facts=dict.fromkeys(platform.facts.names(), True),
            )
            if always_asked(capability, spec.profile.labels, packs):
                assert decision.effect is Effect.REVIEW, (sample.capability, decision.explanation)
                agreed += 1
    assert agreed


def test_a_check_that_does_not_apply_is_an_open_condition(
    run: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Any check that this app gives nothing to work on."""
    results = run_conformance(build()).results
    applied = {r.check_id for r in results if r.status != "not_applicable"}
    idle = sorted({r.check_id for r in results} - applied)[0]
    monkeypatch.syspath_prepend(tmp_path)
    monkeypatch.setattr(sys.modules[__name__], "IDLE", with_control(idle), raising=False)
    (tmp_path / "idle_app.py").write_text(f"import {__name__} as t\napp = t.IDLE\n")
    left_out = ("--skip", "lint", "--skip", "policy", "--skip", "evidence")
    code, document = run("gate", "--app", "idle_app:app", *left_out)
    assert code == 2 and not document["ok"]
    assert idle in str(document["open_conditions"]) and "claim" in str(document["open_conditions"])
    code, shown = run("controls", "--app", "idle_app:app", "--run")
    assert code == 2 and not shown["ok"]
    assert idle in str(shown["open_conditions"]) and "claim" in str(shown["open_conditions"])


def test_simulate_writes_nothing_to_a_live_store(
    run: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(tmp_path)
    path = tmp_path / "live.db"
    SqliteStore(path).close()
    (tmp_path / "live_app.py").write_text(
        "from causeway.templates.general.app import build\n"
        "from causeway.sdk.platform import Platform\n"
        "from causeway.stores import SqliteStore\n"
        "from causeway.authority.signer import HmacSigner\n"
        "KEY = HmacSigner({'k1': b'k' * 32}, 'k1', tag_key=b't' * 32)\n"
        f"def live(): return Platform.build(build(), signer=KEY, "
        f"store=SqliteStore({str(path)!r}))\n"
    )
    ask = ("policy", "simulate", "--app", "live_app:live", "refund.issue")
    assert run("capabilities", "--app", "live_app:live")[0] == 0  # opened, before the count
    before = _rows(path)
    assert run(*ask, "--all-facts")[0] == 2
    assert run(*ask)[0] == 1
    assert run(*ask, "--subject", "CUS-1002")[0] == 1
    after = _rows(path)
    starts = [row for row in after["events"] if "platform.started" in row]
    assert len(starts) == 4  # building the app is a start, and every start is on record
    assert [row for row in after.pop("events") if row not in starts] == []
    assert after == {name: rows for name, rows in before.items() if name != "events"}


def _rows(path: Path) -> dict[str, list[Any]]:
    with closing(sqlite3.connect(path)) as db, db:
        names = [n for (n,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return {name: db.execute(f"SELECT * FROM {name}").fetchall() for name in names}


def test_simulate_public_refusal(capsys: pytest.CaptureFixture[str]) -> None:
    args = ["policy", "simulate", "--app", APP, "refund.issue", "--role", "visitor"]
    assert main(args) == 1
    text = capsys.readouterr().out
    assert "public code: not_permitted" in text and "permitted fields: []" in text
    assert "partial decision" not in text


def test_simulate_answers_and_changes_nothing(run: Run) -> None:
    ask = ("policy", "simulate", "--app", APP, "refund.issue")
    code, document = run(*ask, "--all-facts")
    assert (code, document["effect"]) == (2, "review")
    assert "require_human_approval" in document["obligations"]
    code, document = run(*ask)
    assert code == 1 and "fact" in document["reason_code"]
    assert run(*ask, "--all-facts", "--fact", "order.in_return_window=false")[0] == 1
    code, refused = run(*ask, "--all-facts", "--role", "visitor")
    assert (code, refused["public_code"], refused["permitted_fields"]) == (1, "not_permitted", [])
    assert run(*ask, "--all-facts", "--auth", "single_factor")[0] == 1
    signals = ("--signal", "injection_probability=0.99", "--signal", "egress_probability=0")
    assert run(*ask, "--all-facts", *signals)[0] == 1
    too_much = json.dumps({"order_id": "ORD-1001", "customer_id": "CUS-1001", "amount": "9999"})
    assert run(*ask, "--all-facts", "--arguments", too_much)[0] == 1
    code, document = run(*ask, "--arguments", '{"order_id": 1}')
    assert (code, document["reason_code"]) == (1, "validation_failed")


@pytest.mark.parametrize(
    "bad",
    [
        ["no.such"],
        ["refund.issue", "--arguments", "[1]"],
        ["refund.issue", "--arguments", "{"],
        ["refund.issue", "--fact", "x"],
        ["refund.issue", "--fact", "x=maybe"],
        ["refund.issue", "--signal", "x=high"],
        ["refund.issue", "--purpose", "world_domination"],
    ],
)
def test_a_question_that_makes_no_sense_is_not_a_denial(run: Run, bad: list[str]) -> None:
    assert run("policy", "simulate", "--app", APP, *bad)[0] == 2


# -- lint, conformance, controls ------------------------------------------------


def test_lint(run: Run, tmp_path: Path) -> None:
    assert run("lint", "--app", APP)[0] == 0
    bad = tmp_path / "tool.py"
    bad.write_text("import requests\nrequests.post('https://example.com')\n")
    code, document = run("lint", str(bad))
    assert code == 1 and document["findings"][0]["rule"] == "CWL101"
    assert run("lint")[0] == 2


OWN_STORE = """
from causeway.authority.signer import HmacSigner
from causeway.sdk.platform import Platform
from causeway.stores import SqliteStore
from causeway.templates.general.app import build

class OurStore(SqliteStore): pass

def app():
    signer = HmacSigner({"k": b"k" * 32}, "k")
    return Platform.build(build(), store=OurStore("live.db"), signer=signer)

def open_test_store(name): return OurStore(f"{name}.db")
def nothing(): ...
NUMBER = 3
"""


def test_conformance_tests_a_store_of_your_own(
    run: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "own_store.py").write_text(OWN_STORE)
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(tmp_path)
    asks = ("conformance", "--app", "own_store:app", "--only", "CW-REG-01")
    code, document = run(*asks)
    assert code == 1 and document["store_contract"] is None
    code, document = run(*asks, "--open-store", "own_store:open_test_store")
    assert code == 0 and document["store_contract"]["ok"] is True
    for wrong in ("own_store:nothing", "own_store:NUMBER", "own_store:gone", "own_store"):
        assert run(*asks, "--open-store", wrong)[0] == 2

    left_out = [f"--skip={part}" for part in ("lint", "policy", "evidence", "controls")]
    gate = ("gate", "--app", "own_store:app", *left_out)
    code, document = run(*gate)
    assert code == 1 and "nothing here tested it" in str(document["parts"])
    assert run(*gate, "--open-store", "own_store:open_test_store")[0] == 0


def test_the_control_table_says_what_is_left_to_the_organisation(
    run: Run, capsys: pytest.CaptureFixture[str]
) -> None:
    code, document = run("controls", "--app", "causeway.templates.healthcare.app:build")
    assert code == 0
    assert {c["coverage"] for c in document["controls"]} == {
        "enforced",
        "supported",
        "organisation",
    }
    assert all(c["you_must"] for c in document["controls"])
    main(["controls", "--app", "causeway.templates.healthcare.app:build"])
    text = capsys.readouterr().out
    assert "What your organisation still has to do" in text and "legal advice" in text


def test_the_banking_list_calls_nothing_enforced(run: Run) -> None:
    """Each banking source asks for work by people, so the table must not suggest otherwise."""
    code, document = run("controls", "--app", "causeway.templates.financial.app:build")
    assert code == 0
    assert {c["coverage"] for c in document["controls"]} == {"supported", "organisation"}


def with_control(*checks: str) -> AppSpec:
    """An app whose profile claims one enforced control, proved by ``checks``."""
    app = build()
    claim = Control(
        id="claim",
        source="A rule",
        title="A claim",
        requirement="Something",
        status=ControlStatus.GUIDANCE,
        status_date=date(2026, 1, 1),
        url="https://example.com",
        coverage=Coverage.ENFORCED,
        you_must="Do the rest",
        mechanism="Code",
        checks=checks,
    )
    return replace(app, profile=replace(app.profile, controls=(*app.profile.controls, claim)))


def test_an_enforced_claim_without_a_proof_that_runs_is_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text(
        "import pytest\n"
        "def test_good(): pass\n"
        "def test_bad(): assert 0\n"
        "@pytest.mark.parametrize('n', [1, 2])\ndef test_one_of_two(n): assert n == 1\n"
        "@pytest.mark.skip\ndef test_skipped(): pass\n"
        "@pytest.mark.parametrize('n', [1, 2])\ndef test_half(n):\n"
        "    if n == 2: pytest.skip('no server')\n"
        "@pytest.mark.xfail\ndef test_known_hole(): assert 0\n"
        "class TestAll:\n    def test_a(self): print('FAILED x')\n    def test_b(self): pass\n"
    )
    said = {
        "tests/test_x.py::test_good": "pass",
        "tests/test_x.py::test_bad": "FAIL",
        "tests/test_x.py::test_one_of_two": "FAIL",
        "tests/test_x.py::test_skipped": "INCOMPLETE",
        "tests/test_x.py::test_half": "INCOMPLETE",
        "tests/test_x.py::test_known_hole": "INCOMPLETE",
        "tests/test_x.py::TestAll": "pass",
        "tests/test_gone.py::test_good": "INCOMPLETE",
        "--collect-only": "INCOMPLETE",
        "tests/../../x.py::test_good": "INCOMPLETE",
        "we looked at it": "INCOMPLETE",
    }
    for check, expected in said.items():
        assert _prove(with_control(check))["claim"].startswith(expected), check


def test_a_control_is_not_proven_by_the_half_of_its_checks_that_ran() -> None:
    """One check held and the other found nothing to try."""
    results = run_conformance(build()).results
    idle = sorted(
        {r.check_id for r in results}
        - {r.check_id for r in results if r.status != "not_applicable"}
        - {"CW-APP-02"}
    )[0]
    said = _prove(with_control("CW-ID-01", idle))["claim"]
    assert said == f"INCOMPLETE: {idle}: add a fitting sample"
    assert _prove(with_control("CW-ID-01"))["claim"] == "pass"


def test_a_claim_about_a_fact_is_not_proven_by_an_app_that_never_asks_for_it() -> None:
    """The starters release nothing to an outsider, so they say nothing about that consent."""
    starter = importlib.import_module("causeway.templates.healthcare.app").build()
    said = _prove(starter)
    assert said["hipaa.authorization"] == said["part2.consent"]
    assert said["part2.consent"] == "no reachable condition in this policy"
    office = importlib.import_module("causeway.templates.government.app").build()
    assert _prove(office)["GOV-PA-01"] == "no reachable condition in this policy"
    said = _prove(importlib.import_module("apps.patient_access").build())
    assert said["hipaa.authorization"] == "pass"
    assert said["part2.consent"] == "pass"
    assert _prove(importlib.import_module("apps.benefits_casework").build())["GOV-PA-01"] == "pass"


def test_the_facts_a_control_rests_on_are_facts_its_profile_asks_for() -> None:
    for name in available_profiles():
        profile = load_profile(name)
        for control in profile.controls:
            assert set(control.facts) <= profile.guardrails.fact_names(), control.id


def test_controls_are_proven_on_the_platform_that_was_given(
    run: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The attacks run on shipped parts. This platform has a guard without a step."""
    monkeypatch.setattr(sys.modules[__name__], "CLAIM", with_control("CW-ID-01"), raising=False)
    monkeypatch.syspath_prepend(tmp_path)
    (tmp_path / "loose_app.py").write_text(
        f"import {__name__} as t\n"
        "from causeway.authority.signer import HmacSigner\n"
        "from causeway.sdk.platform import Platform\n"
        "from causeway.stores import SqliteStore\n"
        "def make(store=None):\n"
        "    key = HmacSigner({'k': b'k' * 32}, 'k')\n"
        "    return Platform.build(t.CLAIM, store=store, signer=key)\n"
        "def good(): return make()\n"
        "def loose():\n"
        "    made = make()\n"
        "    made.guard.entry_steps = made.guard.entry_steps[1:]\n"
        "    return made\n"
        "class OurStore(SqliteStore): pass\n"
        f"FOLDER = {str(tmp_path)!r}\n"
        "def own(): return make(OurStore(FOLDER + '/live.db'))\n"
        "def open_test_store(name): return OurStore(f'{FOLDER}/{name}.db')\n"
    )
    assert run("controls", "--app", "loose_app:good", "--run")[0] == 0
    code, document = run("controls", "--app", "loose_app:loose", "--run")
    assert code == 1
    assert "CW-APP-02" in {c["id"]: c["result"] for c in document["controls"]}["claim"]
    left_out = [f"--skip={part}" for part in ("lint", "conformance", "policy", "evidence")]
    assert run("gate", "--app", "loose_app:loose", *left_out)[0] == 1
    # A store of your own is tested in the same run, or nothing is proven.
    assert run("controls", "--app", "loose_app:own", "--run")[0] == 1
    tested = ("--open-store", "loose_app:open_test_store")
    assert run("controls", "--app", "loose_app:own", "--run", *tested)[0] == 0


def test_a_control_cannot_smuggle_an_option_into_pytest() -> None:
    assert _run_tests(["--co", "-pno:x"]) == dict.fromkeys(
        ["--co", "-pno:x"], "is not a check this can run"
    )


# -- policy diff ----------------------------------------------------------------


def pack(folder: Path, name: str, roles: list[str]) -> str:
    source = Path(sys.modules[build.__module__].__file__ or "").with_name("policy.json")
    document = json.loads(source.read_text())
    document["rules"][0]["principal_roles"] = roles
    (folder / name).write_text(json.dumps(document))
    return str(folder / name)


def test_policy_diff_exits_1_only_when_more_gets_through(run: Run, tmp_path: Path) -> None:
    narrow = pack(tmp_path, "narrow.json", ["care_agent"])
    wide = pack(tmp_path, "wide.json", ["care_agent", "intern"])
    code, document = run("policy", "diff", narrow, wide)
    assert code == 1 and document["changes"][0]["kind"] == "widening"
    assert run("policy", "diff", wide, narrow)[0] == 0
    assert run("policy", "diff", wide, wide)[0] == 0
    assert run("policy", "diff", narrow, str(tmp_path / "gone.json"))[0] == 2
    (tmp_path / "typo.json").write_text('{"kind": "domain", "ruels": []}')
    assert run("policy", "diff", narrow, str(tmp_path / "typo.json"))[0] == 2


# -- evidence -------------------------------------------------------------------


def acted(store: Any, signer: Any) -> Platform:
    platform = Platform.build(build(), store=store, signer=signer)
    work = platform.begin(
        principal=staff("agent-1", "care_agent"),
        workload=WorkloadIdentity("test", "1", "test"),
        purpose="customer_service",
        capabilities=frozenset({"order.read"}),
        subject="CUS-1001",
    )
    order = {"order_id": "ORD-1001", "customer_id": "CUS-1001"}
    assert dispatch(work, "order_read", order, "c1")["status"] == "done"
    return platform


def test_store_as_export(run: Run, tmp_path: Path) -> None:
    path = tmp_path / "ledger"
    with closing(SqliteStore(path)) as store:
        acted(store, HmacSigner({"k1": bytes(range(32))}, "k1"))
        code, document = run("evidence", "verify", str(path))
        assert code == 2 and "use --store FILE" in str(document)
        assert run("evidence", "verify", "--store", str(path))[0] == 0


def test_empty_store_words(run: Run, tmp_path: Path) -> None:
    path = tmp_path / "empty"
    path.touch(mode=0o644)
    path.chmod(0o644)
    code, document = run("evidence", "verify", "--store", str(path))
    assert code == 2 and "empty file: choose an existing Causeway store" in str(document)


def test_evidence_verify(run: Run, tmp_path: Path) -> None:
    private, public = EcdsaSigner.generate()
    signer = EcdsaSigner(active_key_id="k", private_key=private, tag_key=b"t" * 32)
    platform = acted(MemoryStore(), signer)
    held = anchor(platform.store, signer)
    write_anchor(held, tmp_path / "anchor.json")
    (tmp_path / "key.pem").write_bytes(public)
    exported = tmp_path / "chain.jsonl"
    export_jsonl(platform.store, exported)
    verify = ("evidence", "verify", str(exported))
    anchored = ("--anchor", str(tmp_path / "anchor.json"))
    key = ("--public-key", str(tmp_path / "key.pem"))
    assert run(*verify)[0] == 0
    code, document = run(*verify, *anchored, *key)
    assert code == 0 and document["anchored_at"] == held.sequence
    assert run(*verify, *anchored)[0] == 2  # no key to check it with
    assert run(*verify, *anchored, "--app", APP)[0] == 2  # an app without its own key

    lines = exported.read_text().splitlines(keepends=True)
    exported.write_text("".join(lines).replace("customer_service", "customer_servile", 1))
    assert run(*verify)[0] == 1
    shorter = tmp_path / "other.jsonl"
    export_jsonl(MemoryStore(), shorter)  # consistent, and not the history that was anchored
    assert run("evidence", "verify", str(shorter))[0] == 2  # nothing in it to vouch for
    assert run("evidence", "verify", str(shorter), *anchored, *key)[0] == 1


def test_an_auditor_checks_an_export_without_the_platform(
    run: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    private, public = EcdsaSigner.generate()
    signer = EcdsaSigner(active_key_id="k", private_key=private, tag_key=b"t" * 32)
    path = tmp_path / "store.db"
    store = SqliteStore(path)
    acted(store, signer)
    seen = store.head().sequence
    store.close()
    away = tmp_path / "auditor"
    (tmp_path / "private.pem").write_bytes(private)
    (tmp_path / "signed_shop.py").write_text(
        "import pathlib\n"
        "from causeway.authority.ecdsa import EcdsaSigner\n"
        "from causeway.sdk.platform import Platform\n"
        "from causeway.stores import SqliteStore\n"
        "from causeway.templates.general.app import build\n"
        "here = pathlib.Path(__file__).parent\n"
        "def platform():\n"
        "    key = (here / 'private.pem').read_bytes()\n"
        "    signer = EcdsaSigner(active_key_id='k', private_key=key, tag_key=b't' * 32)\n"
        "    return Platform.build(build(), store=SqliteStore(here / 'store.db'), signer=signer)\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    note = ("evidence", "anchor", str(away), "--app", "signed_shop:platform", "--bundle")
    code, document = run(*note)
    anchored = document["anchored_at"]
    assert code == 0 and anchored >= seen
    assert run(*note)[0] == 2, "an anchor is never written over"
    assert (away / "key.pem").read_bytes() == public

    export = ("evidence", "export", "--store", str(path), str(away / "chain.jsonl"))
    assert run(*export, "--by", "auditor-1", "--reason", " ")[0] == 2
    # The second ``anchor`` started the platform once more, and that is on the record too.
    with closing(SqliteStore(path)) as again:
        before = again.head().sequence
    code, document = run(*export, "--by", "auditor-1", "--reason", "yearly sample")
    assert code == 0 and document["events"] == before + 1, "taking the copy is on the record"
    assert "evidence.export_requested" in (away / "chain.jsonl").read_text()
    with SqliteStore(path) as written:
        assert written.events()[-1].event_type == "evidence.exported"
    assert "Robin" not in (away / "chain.jsonl").read_text()
    path.unlink()

    def audit() -> int:
        """Another process, in a folder that holds the three files and nothing else."""
        command = [sys.executable, "-m", "causeway.cli", "evidence", "verify", "chain.jsonl"]
        return subprocess.run(
            [*command, "--anchor", "anchor.json", "--public-key", "key.pem"],
            cwd=away,
            capture_output=True,
            env=os.environ | {"PYTHONPATH": str(Path(__file__).parents[1] / "src")},
            check=False,
        ).returncode

    assert audit() == 0
    (away / "key.pem").write_bytes(EcdsaSigner.generate()[1])
    assert audit() == 1  # not the key that signed the anchor
    (away / "key.pem").write_bytes(public)
    lines = (away / "chain.jsonl").read_text().splitlines(keepends=True)
    (away / "chain.jsonl").write_text("".join(lines[:-1]))
    assert audit() == 1


def test_a_shared_secret_has_no_public_half_to_give_away(
    run: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CAUSEWAY_TEST_FOLDER", str(tmp_path))
    out, key = tmp_path / "anchor.json", tmp_path / "key.pem"
    note = ("evidence", "anchor", str(out), "--app", "adapters_app:platform")
    assert run(*note, "--public-key", str(key))[0] == 2 and not key.exists()
    assert run(*note, "--bundle")[0] == 2 and not out.exists()
    assert run(*note)[0] == 0
    out.write_text(out.read_text().replace("causeway-anchor/1", "causeway-anchor/9"))
    with pytest.raises(ValueError):
        read_anchor(out)


def test_export_writes_over_nothing_and_exports_nothing_broken(run: Run, tmp_path: Path) -> None:
    path, out = tmp_path / "store.db", tmp_path / "chain.jsonl"
    export = ("evidence", "export", str(out), "--by", "auditor-1", "--reason", "sample")
    assert run(*export, "--store", str(path))[0] == 2 and not path.exists()
    assert run(*export)[0] == 2
    assert run(*export, "--app", APP)[0] == 2  # a fresh sandbox has no evidence to give
    store = SqliteStore(path)
    acted(store, HmacSigner({"k1": bytes(range(32))}, "k1"))
    store.close()
    out.write_text("earlier evidence")
    assert run(*export, "--store", str(path))[0] == 2
    assert out.read_text() == "earlier evidence"
    out.unlink()
    with closing(sqlite3.connect(path)) as db, db:
        triggers = db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()
        for (name,) in triggers:  # whoever holds the file can take the guard off it
            db.execute(f"DROP TRIGGER {name}")
        assert db.execute("DELETE FROM events WHERE sequence = 2").rowcount == 1
    db.close()
    assert run(*export, "--store", str(path))[0] == 1
    assert not out.exists()


def test_evidence_verify_does_not_create_what_it_should_check(run: Run, tmp_path: Path) -> None:
    missing = tmp_path / "typo.db"
    assert run("evidence", "verify", "--store", str(missing))[0] == 2
    assert not missing.exists()
    assert run("evidence", "verify", str(tmp_path / "typo.jsonl"))[0] == 2
    assert run("evidence", "verify")[0] == 2
    path = tmp_path / "store.db"
    store = SqliteStore(path)
    acted(store, HmacSigner({"k1": bytes(range(32))}, "k1"))
    store.close()
    assert run("evidence", "verify", "--store", str(path))[0] == 0


def test_a_check_changes_nothing_and_an_empty_file_is_not_evidence(
    run: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty, other, bare = (tmp_path / name for name in ("empty.db", "other.db", "bare.db"))
    empty.touch(mode=0o644)
    with closing(sqlite3.connect(other)) as db, db:
        db.execute("CREATE TABLE t (x)")
    SqliteStore(bare).close()  # a store in which nothing ever happened
    (tmp_path / "text.db").write_text("not a database, but long enough to look like one" * 30)
    reads = ("evidence", "verify", "--store")
    writes = ("evidence", "export", str(tmp_path / "out"), "--by", "a", "--reason", "b", "--store")
    settle = ("reconcile", "--app", APP, "--store")
    before = {p: (p.read_bytes(), p.stat().st_mode) for p in sorted(tmp_path.iterdir())}
    for path in (empty, other, tmp_path / "text.db"):
        for command in (reads, writes, settle):
            assert run(*command, str(path))[0] == 2, (command, path)
    assert run(*reads, str(bare))[0] == 2
    assert {p: (p.read_bytes(), p.stat().st_mode) for p in sorted(tmp_path.iterdir())} == before


@pytest.mark.parametrize("name", ["store.db", "a b?mode=rwc#%41.db"])
def test_a_store_is_checked_while_it_is_in_use_and_after(
    run: Run, tmp_path: Path, name: str
) -> None:
    path = tmp_path / name
    store = SqliteStore(path)
    acted(store, HmacSigner({"k1": bytes(range(32))}, "k1"))
    events = store.head().sequence
    reads = ("evidence", "verify", "--store", str(path))
    code, document = run(*reads)  # what is still in the log counts too
    assert (code, document["events"]) == (0, events)
    store.close()
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    code, document = run(*reads)
    assert (code, document["events"]) == (0, events)
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


# -- reconcile ------------------------------------------------------------------


def approved_refund(platform: Platform):
    """Ask for a refund and let the right person say yes to it."""
    work = platform.begin(
        principal=staff("agent-1", "care_agent"),
        workload=WorkloadIdentity("test", "1", "test"),
        purpose="customer_service",
        capabilities=frozenset({"refund.issue"}),
        subject="CUS-1001",
    )
    asked = {"order_id": "ORD-1001", "customer_id": "CUS-1001", "amount": "25"}
    with pytest.raises(ApprovalRequired) as pause:
        work.act("refund.issue", asked, key="k")
    approver = staff("approver-1", "refund_approver")
    (waiting,) = platform.approvals.pending(reader=approver)
    item = platform.approvals.look(waiting.approval_id, reader=approver, reason="to decide")
    platform.approvals.vote(
        approval_id=item.approval_id,
        approver=approver,
        outcome=DecisionOutcome.APPROVED,
        packet_digest=item.packet_digest,
        now=platform.clock(),
    )
    return pause.value, work.delegation


def test_reconcile_asks_the_other_system(
    run: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refund timed out in a process that is gone. The bank knows; the store does not."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "slow_shop.py").write_text(
        "import pathlib\n"
        "from dataclasses import replace\n"
        "from causeway.templates.general.app import build as starter\n"
        "def refund(intent, grant):\n    raise TimeoutError\n"
        "def verify(intent, result):\n"
        "    posted = pathlib.Path('posting.txt').read_text()\n"
        "    return posted == f'{intent.resource} {intent.amount}'\n"
        "def landed(intent, key):\n"
        "    return {'yes': True, 'no': False}.get(pathlib.Path('bank.txt').read_text())\n"
        "def build():\n"
        "    app = starter(); read, act = app.capabilities\n"
        "    return replace(app, capabilities="
        "(read, replace(act, handler=refund, reconciler=landed, verifier=verify)))\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    import slow_shop  # type: ignore[import-not-found]

    path = tmp_path / "store.db"
    store = SqliteStore(path)
    key = tmp_path / "key"
    key.write_text("0123456789abcdef" * 4)
    key.chmod(0o600)
    platform = Platform.build(slow_shop.build(), store=store, signer=read_key(key))
    pause, caller = approved_refund(platform)
    with pytest.raises(OutcomeUnknown):
        platform.guard.resume(pause.action_id, run_id=pause.run_id, caller=caller)
    store.close()

    ask = ("reconcile", "--app", "slow_shop:build", "--store", str(path))
    assert run(*ask)[0] == 2, "with a key made up for this process it would forget every key"
    ask = (*ask, "--key-file", str(key))
    key.chmod(0o644)
    assert run(*ask)[0] == 2, "a key that anyone can read is not one"
    key.chmod(0o600)
    code, document = run(*ask)  # the reconciler itself fails: there is no bank.txt
    assert code == 1 and document["actions"][0]["result"].startswith("still unknown")
    (tmp_path / "bank.txt").write_text("cannot say")
    assert run(*ask)[0] == 1
    assert run(*ask, "act_other")[0] == 2
    (tmp_path / "posting.txt").write_text("ORD-1001 25")
    (tmp_path / "bank.txt").write_text("yes")
    code, document = run(*ask, pause.action_id)
    assert code == 0 and document["actions"][0]["result"] == "happened"
    code, empty = run(*ask)
    assert code == empty["exit_code"] == 0 and empty["ok"]
    assert empty["actions"] == empty["stuck"] == empty["running"] == []


def test_an_action_that_nobody_finished_is_shown_and_can_be_settled(
    run: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refund went out, and then the store could not write that it did."""
    path, key = tmp_path / "store.db", tmp_path / "key"
    key.write_text("0123456789abcdef" * 4)
    key.chmod(0o600)
    with SqliteStore(path) as store:
        platform = Platform.build(build(), store=store, signer=read_key(key))
        pause, caller = approved_refund(platform)
        action_id = pause.action_id
        monkeypatch.setattr(store, "move_action", raising(StoreUnavailable("the disk is full")))
        with pytest.raises(OutcomeUnknown):
            platform.guard.resume(action_id, run_id=pause.run_id, caller=caller)
        ask = ("reconcile", "--app", APP, "--store", str(path), "--key-file", str(key))
        # The server is still there, so this may be a slow handler. That is no alarm.
        code, document = run(*ask)
        assert (code, document["stuck"]) == (0, [])
        assert [line["action_id"] for line in document["running"]] == [action_id]
        assert run(*ask, "--recover")[0] == 2
        mark = (*ask, "--mark-unknown", action_id)
        assert run(*mark, "--by", "ops-1", "--reason", "no answer")[0] == 2
    code, document = run(*ask)
    assert code == 1 and document["ok"] is False
    assert [line["action_id"] for line in document["stuck"]] == [action_id]
    for half in (mark, (*mark, "--by", "ops-1"), (*ask, "--by", "ops-1")):
        assert run(*half)[0] == 2
    code, document = run(*mark, "--by", "ops-1", "--reason", "the server is gone")
    assert document["stuck"] == [] and document["actions"][0]["action_id"] == action_id
    with SqliteStore(path) as store:
        assert store.action(action_id).status is not ActionStatus.STARTED
        (event,) = [e for e in store.events() if e.payload.get("cause") == "marked_by_person"]
        assert (event.actor, event.action_id) == ("ops-1", action_id)


def test_reconcile_needs_a_store_that_exists(run: Run, tmp_path: Path) -> None:
    assert run("reconcile", "--app", APP)[0] == 2
    missing = tmp_path / "typo.db"
    assert run("reconcile", "--app", APP, "--store", str(missing))[0] == 2
    assert not missing.exists()


# -- demo and serve-mcp ---------------------------------------------------------


@pytest.mark.parametrize("profile", available_templates())
def test_demo(run: Run, profile: str) -> None:
    code, document = run("demo", "--profile", profile)
    assert code == 0
    step = document["story"][0]["step"]
    assert "Read clear values" in step and "copy genuine tokens exactly" in step
    assert "never pass on [withheld]" in step
    assert [s["result"]["status"] for s in document["story"]] == [
        "done",
        "needs_approval",
        "done",
        "done",
        "refused",
    ]


def test_serve_mcp_without_a_session_does_not_start(tmp_path: Path) -> None:
    gone = str(tmp_path / "gone.json")
    done = subprocess.run(
        [sys.executable, "-m", "causeway.cli", "serve-mcp", "--app", APP, "--session", gone],
        capture_output=True,
        env=os.environ | {"PYTHONPATH": str(Path(__file__).parents[1] / "src")},
        check=False,
    )
    assert done.returncode == 2 and done.stdout == b"" and b"gone.json" in done.stderr


@pytest.mark.parametrize(
    "arguments",
    [
        ("capabilities", "--app", "causeway.templates.general.app:build"),
        ("capabilities", "--app", "causeway.templates.general.app:build", "--json"),
        ("capabilities", "--app", "nowhere:build", "--json"),
        ("--help",),
    ],
)
def test_a_reader_who_leaves_early_gets_no_traceback(arguments: tuple[str, ...]) -> None:
    """``causeway ... | head``: the pipe is closed before anything is written to it."""
    reading, writing = os.pipe()
    os.close(reading)
    try:
        done = subprocess.run(
            [sys.executable, "-m", "causeway.cli", *arguments],
            stdout=writing,
            stderr=subprocess.PIPE,
            text=True,
            env=os.environ | {"PYTHONPATH": str(Path(__file__).parents[1] / "src")},
        )
    finally:
        os.close(writing)
    assert "BrokenPipe" not in done.stderr and "Traceback" not in done.stderr
    # Whoever looks at the exit code still learns what the command found.
    assert done.returncode == (2 if "nowhere:build" in arguments else 0)


@pytest.mark.skipif(os.name != "posix", reason="these are permissions of a POSIX system")
def test_a_key_file_that_others_can_replace_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "keys"
    folder.mkdir()
    key = folder / "state.key"
    key.write_text("k" * 40)
    key.chmod(0o600)
    read_key(key)
    folder.chmod(0o777)
    with pytest.raises(ConfigurationError, match="others can replace"):
        read_key(key)


def test_json_usage(capsys: pytest.CaptureFixture[str]) -> None:
    try:
        code = main(["capabilities", "--json"])
    except SystemExit as exc:
        code = exc.code
    assert code == 2
    out = capsys.readouterr().out
    assert out and "--app" in json.loads(out)["could_not_run"]


@pytest.mark.parametrize("extra", [
    ["--subject", ""], ["--purpose", " "], ["--purpose", "x", "--purpose", "customer_service"],
    ["--arguments",
     '{"customer_id":"CUS-1001","order_id":"ORD-1001","amount":"110","amount":"25"}'],
    ["--arguments", ""],
    ["--fact", "order.in_return_window=false", "--fact", "order.in_return_window=true"],
    ["--signal", "anomaly=0", "--signal", "anomaly=0.1"], ["--signal", "anomaly=nan"],
    ["--role", "agent", "--role", "agent"], ["--auth", "single_factor", "--auth", "multi_factor"],
])
def test_ambiguous_scope(run: Run, extra: list[str]) -> None:
    code, reply = run("policy", "simulate", "--app", APP, "refund.issue", "--all-facts", *extra)
    assert code == 2 and "could_not_run" in reply


def test_valid_scope(run: Run) -> None:
    code, reply = run("policy", "simulate", "--app", APP, "refund.issue", "--all-facts",
                      "--role", "care_agent", "--role", "helper", "--fact",
                      "order.in_return_window=false", "--signal", "anomaly=0")
    assert code == 1 and reply["facts_assumed"]["order.in_return_window"] is False


def test_pack_kind() -> None:
    from causeway.cli.packs import Comparison, _index

    for side in ("now", "at HEAD"):
        result = Comparison()
        assert list(_index([("display.json", '{"kind":"format","rules":["two columns"]}')],
                           result, side)) == []
        assert not result.problems


def test_broken_pack() -> None:
    from causeway.cli.packs import Comparison, _index

    for path, raw in [("policy.json", "{"), ("rules.json", '{"kind":"domain"}')]:
        result = Comparison()
        assert not list(_index([(path, raw)], result, "at HEAD"))
        assert result.problems


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_rotated_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.cli.loading import CannotRun

    key, public = tmp_path / "key", tmp_path / "public"
    for file, mode in [(key, 0o600), (public, 0o644)]:
        file.write_bytes(os.urandom(48))
        file.chmod(mode)
    original = Path.open

    def open_file(path, *args, **kwargs):
        return original(public if path == key else path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_file)
    with pytest.raises(CannotRun, match="chmod 600"):
        read_key(key)


def test_nested_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    import conform_kit
    from causeway.cli import check

    outer, inner = Platform.build(conform_kit.build()), Platform.build(conform_kit.build())
    monkeypatch.setattr(conform_kit, "outer", lambda: outer, raising=False)
    monkeypatch.setattr(conform_kit, "inner", lambda: inner, raising=False)

    def nested(args):
        from causeway.cli.loading import Outcome, load_app

        load_app(args.app)
        assert main(["capabilities", "--app", "conform_kit:inner"]) == 0
        with pytest.raises(StoreUnavailable):
            inner.store.head()
        assert outer.store.head()
        return Outcome(0, "", None)

    monkeypatch.setattr(check, "failures", nested)
    assert main(["failures", "--app", "conform_kit:outer"]) == 0
    with pytest.raises(StoreUnavailable):
        outer.store.head()


def test_simulate_allowed_read(capsys: pytest.CaptureFixture[str]) -> None:
    args = ["policy", "simulate", "--app", APP, "order.read", "--all-facts"]
    assert main(args) == 0
    text = capsys.readouterr().out
    assert "ALLOW order.read" in text and "not_permitted" not in text
    assert main([*args, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["public_code"] is None and data["complete"] is True

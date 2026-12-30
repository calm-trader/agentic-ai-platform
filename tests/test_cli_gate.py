"""``init`` writes an app that passes everything, and ``gate`` notices when it stops."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from causeway.errors import ConfigurationError
from causeway.evidence import export_jsonl
from causeway.stores import SqliteStore
from causeway.templates import available_templates, write_template
from store_helpers import SIGNER, draft

SOURCE = str(Path(__file__).parents[1] / "src")
PARTS = ("lint", "conformance", "controls", "policy", "evidence")
ENV = os.environ | {
    "PYTHONPATH": SOURCE,
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
    # A test may rewrite a file within the second a cached .pyc is trusted for.
    "PYTHONDONTWRITEBYTECODE": "1",
}


def causeway(folder: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    """The command as a person runs it, in a folder of their own."""
    return subprocess.run(
        [sys.executable, "-m", "causeway.cli", *arguments],
        cwd=folder,
        env=ENV,
        capture_output=True,
        text=True,
        check=False,
    )


def git(folder: Path, *arguments: str) -> None:
    subprocess.run(["git", *arguments], cwd=folder, env=ENV, check=True, capture_output=True)


def gate(folder: Path, *arguments: str) -> tuple[int, dict[str, Any]]:
    done = causeway(folder, "gate", "--app", "my_app.app:build", "--json", *arguments)
    return done.returncode, json.loads(done.stdout)


def part(document: dict[str, Any], name: str) -> dict[str, Any]:
    (found,) = [p for p in document["parts"] if p["name"] == name]
    return dict(found)


@pytest.mark.parametrize("profile", available_templates())
def test_init_writes_an_app_that_passes_as_written(tmp_path: Path, profile: str) -> None:
    made = causeway(tmp_path, "init", "my_app", "--profile", profile)
    assert made.returncode == 0, made.stderr
    text = "".join(p.read_text() for p in (tmp_path / "my_app").iterdir())
    assert "starter" not in text and "my_app" in text and "my-app" in text
    tests = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "my_app"],
        cwd=tmp_path,
        env=ENV,
        capture_output=True,
        text=True,
        check=False,
    )
    assert tests.returncode == 0, tests.stdout
    assert causeway(tmp_path, "lint", "--app", "my_app.app:build").returncode == 0
    assert causeway(tmp_path, "controls", "--app", "my_app.app:build").returncode == 0
    sample = {"healthcare": "visit.read", "government": "case.read", "financial": "fee.read"}
    asked = sample.get(profile, "order.read")
    ask = ("policy", "simulate", "--app", "my_app.app:build", asked, "--all-facts")
    assert causeway(tmp_path, *ask).returncode == 0


@pytest.mark.parametrize("profile", available_templates())
def test_the_starter_app_passes_conformance_and_its_control_claims(
    tmp_path: Path, profile: str
) -> None:
    pytest.importorskip("causeway.conformance")
    causeway(tmp_path, "init", "my_app", "--profile", profile)
    code, document = gate(tmp_path, "--skip", "policy", "--skip", "evidence")
    assert code == 0 and not document["open_conditions"], document



@pytest.mark.parametrize("name", ["json", "causeway", "class", "My App", "../up", "a-b", "", "1x"])
def test_init_refuses_a_name_that_would_not_work(tmp_path: Path, name: str) -> None:
    with pytest.raises(ConfigurationError):
        write_template("general", name, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_init_overwrites_nothing(tmp_path: Path) -> None:
    (tmp_path / "my_app").mkdir()
    (tmp_path / "my_app" / "app.py").write_text("mine")
    assert causeway(tmp_path, "init", "my_app").returncode == 2
    assert (tmp_path / "my_app" / "app.py").read_text() == "mine"
    assert len(list((tmp_path / "my_app").iterdir())) == 1


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A starter app, committed."""
    write_template("general", "my_app", tmp_path)
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "start")
    return tmp_path


REST = ("--skip", "conformance", "--skip", "evidence")


def change_policy(repo: Path, **rule: Any) -> None:
    file = repo / "my_app" / "policy.json"
    document = json.loads(file.read_text())
    document["rules"][1] |= rule
    file.write_text(json.dumps(document, indent=2))


def test_the_gate_passes_what_did_not_change_and_names_what_it_left_out(repo: Path) -> None:
    code, document = gate(repo, "--against", "HEAD", *REST)
    assert code == 0 and document["ok"] is True, document
    assert part(document, "conformance")["state"] == "not_applicable"
    assert part(document, "policy")["state"] == "pass"


def test_the_first_line_says_what_the_verdict_does_not_cover(repo: Path) -> None:
    code, document = gate(repo, "--against", "HEAD", *REST)
    assert code == 0 and document["partial"] is True
    done = causeway(repo, "gate", "--app", "my_app.app:build", "--against", "HEAD", *REST)
    first, *_ = done.stdout.splitlines()
    assert first.startswith("PASS") and "left out: conformance, evidence" in first
    nothing = [f"--skip={name}" for name in PARTS]
    assert gate(repo, *nothing)[0] == 2


def test_the_gate_says_that_a_chain_was_held_to_nothing(repo: Path) -> None:
    with SqliteStore(repo / "live.db") as store:
        store.append(draft("run.started"))
        export_jsonl(store, repo / "e.jsonl", reader="p.moreau", reason="release")
    others = [f"--skip={name}" for name in PARTS if name != "evidence"]
    asked = ("gate", "--app", "my_app.app:build", *others, "--evidence", "e.jsonl")
    done = causeway(repo, *asked)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "evidence not held to an anchor" in done.stdout.splitlines()[0]
    code, document = gate(repo, *others, "--evidence", "e.jsonl")
    assert code == 0 and "anchor" in " ".join(part(document, "evidence")["notes"])
    SqliteStore(repo / "empty.db").close()
    assert gate(repo, *others, "--store", "empty.db")[0] == 2
    (repo / "e.jsonl").write_text("")
    assert gate(repo, *others, "--evidence", "e.jsonl")[0] == 1


def test_the_gate_will_not_guess_what_to_leave_out(repo: Path) -> None:
    assert gate(repo, "--skip", "evidence", "--skip", "conformance")[0] == 2
    assert gate(repo, "--skip", "policy", "--skip", "conformance")[0] == 2


def test_a_widened_policy_fails_until_somebody_answers_for_it(repo: Path) -> None:
    change_policy(repo, principal_roles=["care_agent", "intern"])
    code, document = gate(repo, "--against", "HEAD", *REST)
    assert code == 1 and document["accepted_widening"]["changes"] == []
    assert "care-refunds-returns" in str(part(document, "policy")["reasons"])
    accepted = ("--accept-widening", "agreed in the policy meeting")
    code, document = gate(repo, "--against", "HEAD", *REST, *accepted)
    assert code == 0 and document["accepted_widening"]["changes"]


def test_a_tightened_policy_passes(repo: Path) -> None:
    change_policy(repo, min_auth_strength="step_up")
    assert gate(repo, "--against", "HEAD", *REST)[0] == 0


def test_moving_a_pack_out_of_sight_does_not_hide_a_change(repo: Path) -> None:
    """The comparison is about the packs in use, or it fails."""
    app = repo / "my_app" / "app.py"
    app.write_text(
        app.read_text().replace(
            '(load_pack(Path(__file__).with_name("policy.json")),)',
            '(load_pack(Path(__file__).parents[1] / "elsewhere.json"),)',
        )
    )
    policy = repo / "my_app" / "policy.json"
    change_policy(repo, principal_roles=["care_agent", "intern"])
    policy.rename(repo / "elsewhere.json")
    accept = ("--accept-widening", "x")
    code, document = gate(repo, "--against", "HEAD", *REST, *accept)
    assert code == 1  # and it cannot be accepted away
    assert "matches no file" in str(part(document, "policy")["reasons"])


def test_a_loose_pack_cannot_be_left_lying_around_for_later(repo: Path) -> None:
    text = (repo / "my_app" / "policy.json").read_text()
    (repo / "my_app" / "loose.json").write_text(text.replace('"my-app"', '"loose"'))
    code, document = gate(repo, "--against", "HEAD", *REST, "--accept-widening", "x")
    assert code == 1 and "does not use it" in str(part(document, "policy")["reasons"])


def test_a_deleted_guardrail_is_a_widening(repo: Path) -> None:
    guard = {"name": "extra", "version": "1", "kind": "guardrail", "rules": []}
    (repo / "my_app" / "extra.json").write_text(json.dumps(guard))
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "guardrail")
    (repo / "my_app" / "extra.json").unlink()
    code, document = gate(repo, "--against", "HEAD", *REST)
    assert code == 1 and "extra pack" in str(part(document, "policy")["reasons"])


@pytest.mark.parametrize("ref", ["no-such-branch", "--output=/tmp/x", ""])
def test_a_bad_reference_is_not_a_pass(repo: Path, ref: str) -> None:
    code, _ = gate(repo, f"--against={ref}", *REST)
    assert code == 2


def test_policy_diff_reads_an_old_version_from_git(repo: Path) -> None:
    old, new = "HEAD:my_app/policy.json", "my_app/policy.json"
    assert causeway(repo, "policy", "diff", old, new).returncode == 0
    change_policy(repo, principal_roles=["care_agent", "intern"])
    assert causeway(repo, "policy", "diff", old, new).returncode == 1
    assert causeway(repo, "policy", "diff", "HEAD:gone.json", new).returncode == 2


def test_a_file_named_like_a_git_version_does_not_stand_in_for_it(repo: Path) -> None:
    old, new = "HEAD:policy.json", "policy.json"
    folder = repo / "my_app"
    change_policy(repo, principal_roles=["care_agent", "intern"])
    (folder / old).write_text((folder / new).read_text())
    assert causeway(folder, "policy", "diff", old, new).returncode == 1
    assert causeway(folder, "policy", "diff", f"./{old}", new).returncode == 0
    assert causeway(folder, "policy", "diff", str(folder / old), new).returncode == 0


def test_a_route_around_the_guard_fails_the_gate(repo: Path) -> None:
    (repo / "my_app" / "shortcut.py").write_text(
        "import requests\n\n\ndef pay():\n    requests.post('https://example.com')\n"
    )
    code, document = gate(repo, "--against", "HEAD", *REST)
    assert code == 1 and "CWL101" in str(part(document, "lint")["reasons"])


def test_one_part_that_breaks_does_not_hide_the_others(repo: Path) -> None:
    change_policy(repo, principal_roles=["care_agent", "intern"])
    evidence = ("--skip", "conformance", "--evidence", "gone.jsonl")
    code, document = gate(repo, "--against", "HEAD", *evidence)
    assert code == 2
    assert part(document, "evidence")["state"] == "open"
    assert part(document, "policy")["state"] == "fail"


def test_the_first_line_says_what_ran(tmp_path: Path) -> None:
    from causeway.conformance.adapters import adapter_plan
    from causeway.sdk.release import read_proof
    from causeway.templates.general.app import build

    def check_proof(requested: bool) -> None:
        proof = read_proof(tmp_path / "proof.json")
        state = "pass" if requested else "not_applicable"
        assert proof.adapters == proof.parts["adapters"] == state
        part, = [r for r in proof.results if r.key.part == "release" and r.key.id == "adapters"]
        assert part.state == state and part.origin == ("executed" if requested else "automatic")
        rows = [r for r in proof.results if r.key.part == "adapters"]
        if requested:
            assert {r.key for r in rows} == adapter_plan(build())
            assert {r.key.id for r in rows if r.state == "pass"} >= {"CW-ADP-01", "CW-ADP-02",
                                                                     "CW-ADP-03"}
        else:
            assert not rows

    write_template("general", "my_app", tmp_path)
    args = ("gate", "--app", "my_app.app:build", "--proof", "proof.json")
    for extra, words in [((), "not run"), (("--adapters",), "run on your test system")]:
        done = causeway(tmp_path, *args, *extra)
        assert done.returncode == 0, done.stdout + done.stderr
        expected = f"PASS my-app: declarations and guard; handlers {words}"
        assert done.stdout.splitlines()[0] == expected
        assert (tmp_path / "proof.json").is_file()
        check_proof(bool(extra))
    # Keep both missing ownership controls on a private one-person fixture.
    with (tmp_path / "my_app/app.py").open("a") as stream:
        stream.write("\nfrom dataclasses import replace\noriginal = build\n"
                     "def build():\n    app = original()\n"
                     "    return replace(app, samples=app.samples[:2])\n")
    for extra, words in [((), "not run"), (("--adapters",), "run on your test system")]:
        done = causeway(tmp_path, *args, *extra)
        assert done.returncode == (2 if extra else 0), done.stdout + done.stderr
        verdict = "INCOMPLETE" if extra else "PASS"
        first = f"{verdict} my-app: declarations and guard; handlers {words}"
        if extra:
            first += "; 2 open, production will not start"
        assert done.stdout.splitlines()[0] == first
        for name in ("refund.issue", "money", "RESOURCE", "25", "OPEN", "daily"):
            assert name in done.stdout
        if extra:
            assert "CW-ADP-03" in done.stdout and "ownership not tested" in done.stdout
            assert not (tmp_path / "proof.json").exists()
        else:
            check_proof(False)


def test_not_here_closes_a_condition(tmp_path: Path) -> None:
    from causeway.sdk.release import read_proof

    write_template("government", "my_app", tmp_path)
    proof = tmp_path / "release.json"
    args = ("--proof", str(proof))
    code, result = gate(tmp_path, *args)
    assert code == 0 and not result["open_conditions"]
    assert "GOV-PA-01" in read_proof(proof).not_here
    reason = "this app discloses no record"
    code, result = gate(tmp_path, *args, "--not-here", "GOV-PA-01=" + reason)
    assert code == 0 and not result["open_conditions"]
    assert read_proof(proof).not_here == {"GOV-PA-01": reason}
    assert read_proof(proof).parts["controls"] == "pass"
    proof.unlink()
    for wrong in ("missing", "GOV-PA-01= ", "unknown=why"):
        assert gate(tmp_path, *args, "--not-here", wrong)[0] == 2
        assert not proof.exists()


def test_failed_gate_writes_no_proof(tmp_path: Path) -> None:
    write_template("general", "my_app", tmp_path)
    (tmp_path / "my_app" / "shortcut.py").write_text("import requests\nrequests.post('x')\n")
    code, result = gate(tmp_path, "--proof", "release.json")
    assert code == 1 and "CWL101" in str(result)
    assert not (tmp_path / "release.json").exists()


def test_gate_then_production_then_a_changed_handler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace
    from datetime import datetime
    from importlib import import_module

    from causeway.authority.signer import HmacSigner
    from causeway.cli import main
    from causeway.conformance.bench import StandInJudge
    from causeway.errors import ProfileViolation
    from causeway.registry.models import ModelCatalog
    from causeway.sdk.platform import PRODUCTION, Platform, offline_catalog

    class Broker:
        sandbox = False

        def mint(self, **request: Any) -> Any:
            raise AssertionError("starting needs no grant")

    class Login:
        def verify(self, token: str, *, now: datetime) -> Any:
            raise AssertionError("starting needs no sign-in")

    write_template("general", "proof_app", tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    spec = import_module("proof_app.app").build()
    proof = tmp_path / "release.json"
    assert main(["gate", "--app", "proof_app.app:build", "--proof", str(proof)]) == 0
    judge = StandInJudge()
    judge.model_id = "test-judge"
    (card,) = offline_catalog(spec).all()
    card = replace(card, id=judge.model_id, serves=frozenset({judge.model_id}))
    with SqliteStore(tmp_path / "site.db") as store:
        options: dict[str, Any] = dict(
            sign_in=Login(), credentials=Broker(), judge=judge, judge_model_id=judge.model_id,
            catalog=ModelCatalog([card]), store=store,
            can_read_packet=lambda reader, queue, tenant: reader.tenant == tenant,
            signer=HmacSigner({"test": os.urandom(32)}, "test"),
        )
        Platform.build(spec, environment=PRODUCTION, release=proof, **options)
        handler = tmp_path / "proof_app" / "capabilities.py"
        text = handler.read_text()
        assert "this customer has no such order" in text
        handler.write_text(text.replace("this customer has no such order", "no such order"))
        with pytest.raises(ProfileViolation, match=r"other files than these: .*capabilities\.py"):
            Platform.build(spec, environment=PRODUCTION, release=proof, **options)


def test_gate_counts_waiting_from_other_builds(tmp_path: Path) -> None:
    from causeway.sdk.release import read_proof
    from store_helpers import approval_for, move, proposed, record

    write_template("general", "my_app", tmp_path)
    assert gate(tmp_path, "--proof", "release.json")[0] == 0
    build = read_proof(tmp_path / "release.json").code.all
    with SqliteStore(tmp_path / "queue.db") as store:
        for build_id in (build, "old", ""):
            item = record(build=build_id, run_id=f"run-{build_id or 'none'}")
            store.create_action(item, proposed(item))
            move(store, item, "human.approval_requested", approval=approval_for(item))
    code, data = gate(tmp_path, "--store", "queue.db", "--skip", "policy",
                      "--skip", "controls", "--skip", "conformance")
    assert code == 0, data
    assert data["waiting_under_other_build"] == 2


def test_an_ended_waiver_stops_the_gate(tmp_path: Path) -> None:
    write_template("general", "my_app", tmp_path)
    policy = tmp_path / "my_app" / "policy.json"
    pack = json.loads(policy.read_text())
    pack["no_person"] = [{
        "id": "W-1", "owner": "Head of Sales", "capability": "refund.issue",
        "reason": "The check was temporary", "until": "2001-01-01",
    }]
    policy.write_text(json.dumps(pack))
    code, data = gate(tmp_path, "--skip", "conformance", "--skip", "controls",
                      "--proof", "release.json")
    assert code == 2 and "W-1: waiver ended" in str(data)
    assert not (tmp_path / "release.json").exists()
    code, data = gate(tmp_path, "--proof", "release.json")
    assert code == 1 and "W-1: waiver ended" in str(data)
    assert not (tmp_path / "release.json").exists()


def test_the_gate_refuses_a_platform_built_before_an_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from importlib import import_module

    from causeway.cli import main
    from causeway.sdk.platform import Platform

    write_template("general", "old_build", tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    module = import_module("old_build.app")
    handler = tmp_path / "old_build" / "capabilities.py"
    with Platform.build(module.build()) as old:
        monkeypatch.setattr(module, "old", old, raising=False)
        handler.write_text(handler.read_text() + "\n# An edit after start\n")
        proof = tmp_path / "release.json"
        code = main(["gate", "--app", "old_build.app:old", "--proof", str(proof)])
        assert code == 1 and "build changed" in capsys.readouterr().out
        assert not proof.exists()


def test_a_failed_rerun_retires_the_proof_first(tmp_path: Path) -> None:
    write_template("general", "my_app", tmp_path)
    proof = tmp_path / "release.json"
    args = ("--proof", str(proof))
    assert gate(tmp_path, *args)[0] == 0
    # The build itself stays unchanged.
    code, data = gate(tmp_path, *args, "--evidence", "missing")
    assert code == 2 and not proof.exists()
    assert "previous proof" in str(data)
    proof.write_text("old")
    done = causeway(tmp_path, "gate", "--app", "missing:build", *args)
    assert done.returncode == 2 and not proof.exists() and "previous proof" in done.stderr


def test_proof_is_published_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.cli import main

    target = tmp_path / "release.json"

    linked = []
    link = os.link

    def interrupted(path: Path, destination: Path) -> None:
        if destination != target:
            link(path, destination)
            return
        assert not target.exists()
        assert json.loads(path.read_text())["app"] == "starter-app"
        linked.append(path)
        raise OSError("interrupted")

    monkeypatch.setattr(os, "link", interrupted)
    assert main(["gate", "--app", "causeway.templates.general.app:build",
                 "--proof", str(target)]) == 2
    assert len(linked) == 1 and not linked[0].exists() and not target.exists()


def test_personal_open_reads_come_first(tmp_path: Path) -> None:
    write_template("general", "my_app", tmp_path)
    app = tmp_path / "my_app" / "app.py"
    text = app.read_text()
    assert "capabilities=capabilities(shop)" in text
    app.write_text(text.replace("capabilities=capabilities(shop)",
                                "capabilities=capabilities(shop)[::-1]"))
    code, data = gate(tmp_path, "--proof", "proof.json", *REST, "--skip", "controls")
    assert code == 2 and not (tmp_path / "proof.json").exists()
    rows = [r for r in data["declarations"] if r.startswith("OPEN ")]
    assert rows[0] == "OPEN order.read.paid (reads a record of one person)"
    assert "refund.issue.status" in rows[1] and "money" in rows[1] and "person" in rows[1]


def test_an_untried_amount_leaves_the_proof_open(tmp_path: Path) -> None:
    write_template("general", "my_app", tmp_path)
    file = tmp_path / "my_app" / "app.py"
    file.write_text(file.read_text() + """
from dataclasses import replace
original = build

def build():
    app = original()
    read, refund = app.capabilities
    pack, = app.domain_packs
    ShopFacts.covers_amount = ShopFacts.names
    return replace(app, capabilities=(read,), samples=app.samples[:1], statements=(),
                   domain_packs=(replace(pack, rules=pack.rules[:1]),))
""")
    code, data = gate(tmp_path, "--adapters", "--proof", "proof.json")
    assert code == 2, data
    assert "CW-ADP-02" in str(data["open_conditions"])
    assert part(data, "adapters")["state"] == "open"
    assert not (tmp_path / "proof.json").exists()
    assert part(data, "controls")["state"] == "not_applicable"


def test_whitespace_cannot_accept_a_widening(repo: Path) -> None:
    change_policy(repo, principal_roles=["care_agent", "intern"])
    code, result = gate(repo, "--against", "HEAD", *REST, "--accept-widening", "  ")
    assert code != 0 and not result["ok"]


def test_empty_adapter_results_do_not_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from causeway.cli import main
    from causeway.conformance import adapters

    monkeypatch.setattr(adapters, "check_adapters", lambda spec: [])
    proof = tmp_path / "proof.json"
    code = main(["gate", "--app", "causeway.templates.general.app:build", "--adapters",
                 "--skip", "conformance", "--skip", "controls", "--proof", str(proof)])
    assert code != 0 and not proof.exists()
    assert "no adapter" in capsys.readouterr().out


def test_untried_conformance_cannot_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from causeway import conformance
    from causeway.cli import main

    idle = conformance.CheckResult("CW-APP-01", "samples", None, "not_applicable", "untested")
    report = conformance.ConformanceReport((idle,))
    monkeypatch.setattr(conformance, "run_conformance", lambda *args, **kwargs: report)
    proof = tmp_path / "release.json"
    code = main(["gate", "--app", "causeway.templates.general.app:build",
                 "--proof", str(proof)])
    assert code != 0 and not proof.exists()
    assert "empty, missing, extra or repeated checks" in capsys.readouterr().out


def test_unbound_ids() -> None:
    from causeway.cli.proof import declarations
    from causeway.stores import MemoryStore
    from guard_kit import Desk

    rows = list(declarations(Desk(MemoryStore()).platform, []))
    assert "unbound id send_notice letter_id" in rows
    assert "unbound id lend_tool tool_id" not in rows


def test_outside_words() -> None:
    from dataclasses import replace

    from causeway.cli.proof import declarations
    from causeway.contracts.identity import DataClass
    from test_speech import COUNT, FIXED, office

    name = replace(COUNT, text="Hello {name}.", slots={"name": "[A-Z][a-z]+ [A-Z][a-z]+"},
                   channels={"reply": DataClass.RESTRICTED})
    reference = replace(FIXED, about="lend_tool", text="Reference {reference}.",
                        slots={"reference": "[0-9]+"})
    rows = list(declarations(office(name, reference).platform, []))
    assert "outside text: slot say.count read_member.name (label personal)" in rows
    assert "outside text: slot say.hours lend_tool.reference (reads free text)" in rows


def test_gate_lists_unchecked_message_resources() -> None:
    from dataclasses import replace

    from causeway.cli.proof import declarations
    from causeway.stores import MemoryStore
    from guard_kit import Desk, fields_only

    desk = Desk(MemoryStore(), change=fields_only(
        "send_notice", lambda c: replace(c, bindings=replace(c.bindings, resource="letter_id"))
    ))
    assert "unchecked resource send_notice letter_id" in list(declarations(desk.platform, []))


def test_gate_shows_name_changes() -> None:
    from dataclasses import replace

    from causeway.cli.proof import declarations
    from causeway.sdk import Platform
    from test_begin_required import small_app

    spec = small_app()
    read, = spec.capabilities
    platform = Platform.build(replace(spec, retired=("order.cancel",),
                                      capabilities=(replace(read, formerly=("order.view",)),)))
    rows = list(declarations(platform, []))
    assert "order.read formerly=order.view" in rows
    assert "retired order.cancel" in rows


@pytest.mark.parametrize("separate", [True, False])
def test_gate_names_the_store_clock(tmp_path: Path, separate: bool) -> None:
    from dataclasses import replace
    from datetime import UTC, datetime, timedelta

    from causeway.cli.check import _platform_notes
    from causeway.cli.loading import Target
    from causeway.contracts.identity import WorkloadIdentity
    from causeway.sdk import Platform
    from causeway.templates.general.app import build

    now = datetime.now(UTC) - timedelta(days=400)

    def clock() -> datetime:
        return now

    spec = build()
    schedule = replace(spec.profile.retention[0], days=365)
    spec = replace(spec, profile=replace(spec.profile, retention=(schedule,)))
    with SqliteStore(tmp_path / "test.db", **({} if separate else {"clock": clock})) as store:
        platform = Platform.build(spec, store=store, signer=SIGNER, clock=clock)
        notes = _platform_notes(Target(spec, tmp_path, platform))
        warning = "SqliteStore uses a different clock"
        assert any(warning in note and "clock=" in note for note in notes) is separate
        sample = spec.samples[0]
        run = platform.begin(
            principal=replace(sample.principal, authenticated_at=now),
            workload=WorkloadIdentity("shop", "1", "test"), purpose=sample.purpose,
            subject=sample.subject, capabilities=frozenset({sample.capability}),
        )
        read = run.act(sample.capability, sample.arguments)
        run.end()
        now += timedelta(days=400)
        store.dispose(before=now - timedelta(days=365), retention_class=schedule.id,
                      authority="records")
        assert bool(store.action(read.action_id).intent.arguments) is separate


def test_gate_names_units_and_groups_money() -> None:
    from causeway.cli.proof import declarations
    from causeway.stores import MemoryStore
    from guard_kit import Desk
    from test_limits import quantity

    rows = list(declarations(Desk(MemoryStore(), change=quantity).platform, []))
    assert any("quantity" in row and "max_total=40" in row for row in rows)
    assert any("amount=1,000" in row for row in rows)

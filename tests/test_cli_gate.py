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
from store_helpers import draft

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
        [sys.executable, "-m", "pytest", "-q", "my_app"],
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
    assert code == 0, document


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
    assert part(document, "conformance")["state"] == "skipped"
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
    assert part(document, "evidence")["state"] == "could not run"
    assert part(document, "policy")["state"] == "fail"

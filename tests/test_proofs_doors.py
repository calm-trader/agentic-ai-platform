"""A named input still has to contain what the review asks for."""

import json
from pathlib import Path

import pytest
from skills.evals.base.claims_desk.app import build

from causeway.lint import lint_app, lint_paths
from skills_support import intake
from test_cli_evidence import command
from test_skills_checks import change
from test_skills_checks import desk as desk
from test_skills_checks import release as release
from test_verdict_q2 import review as review
from test_verdict_q2 import sign


@pytest.mark.parametrize("ext", [".py", ".pyw"])
def test_checked(tmp_path, ext):
    path = tmp_path / ("décision" + ext)
    path.write_bytes(
        b"import requests\r\nrequests.post('x')  # causeway: allow CWL101 -- test only\r\n"
    )
    code, result = command("lint", path)
    assert code == 0 and result["files_read"] == [str(path)]
    assert len(result["waivers"]) == 1 and result["waivers"][0]["used"]


@pytest.mark.parametrize("ext", [".ipynb", ".json", ".pyx", ""])
def test_named_file(tmp_path, ext):
    path = tmp_path / ("café" + ext)
    path.write_text(json.dumps({"cells": [{"cell_type": "code", "source": ["import requests"]}]}))
    good = tmp_path / "read.py"
    good.touch()
    for paths in ([path], [good, path], [path, good]):
        code, result = command("lint", *paths)
        assert code == 2 and result["state"] == "open"
        assert str(path) not in result["files_read"]
        assert [(f["rule"], f["path"]) for f in result["findings"]] == [("CWL004", str(path))]


@pytest.mark.parametrize("name", [".analysis", "build"])
def test_skipped(tmp_path, name):
    (tmp_path / "desk.py").touch()
    folder = tmp_path / name
    folder.mkdir()
    (folder / "one.IPYNB").write_text('{"cells":[]}')
    code, result = command("lint", tmp_path)
    assert code == 2
    assert [(f["rule"], f["path"]) for f in result["findings"]] == [("CWL004", str(folder))]


def test_bare_notebook(tmp_path):
    (tmp_path / "desk.py").touch()
    path = tmp_path / ".ipynb"
    path.write_text('{"cells":[]}')
    report = lint_paths([tmp_path])
    assert [(f.rule, f.path) for f in report.findings] == [("CWL004", str(path))]


def test_clear_declarations(tmp_path):
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "desk.pyc").touch()
    (tmp_path / "desk.py").touch()
    assert lint_paths([tmp_path]).ok
    assert lint_app(build(), source_paths=[Path("skills/evals/base/claims_desk"), tmp_path]).ok


def test_declarations(tmp_path):
    path = tmp_path / "desk.ipynb"
    path.write_text('{"cells":[]}')
    report = lint_app(build(), source_paths=[Path("skills/evals/base/claims_desk"), path])
    assert report.verdict.state == "open"
    assert (str(path), "CWL004") in {(item.path, item.rule) for item in report.findings}


def test_decided(release, tmp_path, desk):
    assert sign(release, tmp_path / "sign", by="Na Soon", role="Équipe B") == 0
    change(desk, "intake.toml", "Assistant for claims officers", "Pending claims to be paid today")
    assert intake(desk).code == 0


@pytest.mark.parametrize("field", ["by", "role", "evidence"])
@pytest.mark.parametrize("value", [
    "To be determined", "TO\tbe\nassigned", "To be named",
    "TBA", "___", "To be nominated at launch",
])
def test_unanswered(release, tmp_path, capsys, field, value):
    assert sign(release, tmp_path / "sign", **{field: value}) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["verdict"] == "no-go"
    finding, = report["findings"]
    assert finding["code"] == "SIGNOFF" and field in finding["problem"]


@pytest.mark.parametrize("old", ["claims_supervisor", "Director of Claims"])
def test_intake(desk, old):
    change(desk, "intake.toml", f'"{old}"', '"To be assigned"')
    answer = intake(desk)
    assert answer.code == 1 and "INTAKE-GAP" in answer.blocking


def test_widening(review, desk):
    old = desk / "policy.previous.json"
    spec = build()
    approval = desk / "accepted.json"
    record = {
        "from": review.load(old).artifact_digest,
        "to": spec.domain_packs[0].artifact_digest,
        "accepted_by": "Équipe B",
        "widenings": [{"path": "limit", "reason": "To be determined"}],
    }
    approval.write_text(json.dumps(record))
    assert review.accepted(approval, spec, old) == {}
    approval.write_text(json.dumps(record | {"accepted_by": "To be confirmed"}))
    with pytest.raises(review.CannotCheck, match="accepted_by"):
        review.accepted(approval, spec, old)

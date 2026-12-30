"""What fooled the gate once: reads that pay, folders nobody read, half an app.

Each test writes a real app to disk and asks the real command about it. The library that
would send is a stand-in file, because no test may reach the network.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SOURCE = str(Path(__file__).parents[1] / "src")

APP = """
from datetime import date
{imports}
from causeway.contracts.risk import RiskTier, Touches
from causeway.policy.pack import PackKind, PolicyPack, Rule, RuleEffect
from causeway.profiles import load_profile
from causeway.registry.capability import (
    ArgumentBindings, ArgumentSpec, ArgumentType, Capability, CapabilityResult
)
from causeway.sdk.app import AppSpec, UseCase

{code}

READ = Capability(
    id="fee.look_up", version="1", owner="Head of Fees", domain="fees",
    touches=Touches.NOTHING, summary="Look at one fee", risk_tier=RiskTier.R1_INTERNAL_READ,
    arguments=(ArgumentSpec("fee_id", ArgumentType.STRING, "The fee", pattern="F-[0-9]+"),),
    bindings=ArgumentBindings(resource="fee_id"),
    handler={handler},
)

def build():
    allow = Rule("r", RuleEffect.ALLOW, capabilities=frozenset({{READ.id}}),
                 principal_roles=frozenset({{"clerk"}}))
    return AppSpec(
        tenants=frozenset({{"payer"}}), name="payer", profile=load_profile("general"),
        version="1.0.0",
        use_case=UseCase("U-1", "Fees", "Head of Fees", "standard", date(2100, 1, 1)),
        capabilities=(READ,), extra_outbound={extra},
        domain_packs=(PolicyPack("fees", "1", PackKind.DOMAIN, rules=(allow,),
                                 owns_domains=frozenset({{"fees"}})),),
    )
"""


def app(
    root: Path, body: str, *, imports: str = "", handler: str = "look", extra: str = "{}"
) -> Path:
    package = root / "payer"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "app.py").write_text(
        APP.format(imports=imports, code=body, handler=handler, extra=extra)
    )
    calls = "def _reply(*a, **k): ...\npost = get = request = refund = connect = _reply\n"
    for library in ("requests", "acme_core"):
        (root / f"{library}.py").write_text(calls)
    return package


def run(root: Path, command: str, *arguments: str, app: str = "payer.app:build") -> dict[str, Any]:
    done = subprocess.run(
        [sys.executable, "-m", "causeway.cli", command, "--app", app, "--json", *arguments],
        cwd=root,
        env=os.environ | {"PYTHONPATH": SOURCE, "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode in (0, 1, 2), done.stderr or done.stdout
    document = dict(json.loads(done.stdout))
    assert "could_not_run" not in document, document
    assert document["ok"] is (done.returncode == 0)
    if done.returncode == 2:
        assert document["state"] == "open" and "CWL004" in str(document)
    return document


def errors(root: Path, **options: Any) -> set[str]:
    found = run(root, "lint", **options)["findings"]
    return {f["rule"] for f in found if f["severity"] == "error"}


def gate(root: Path) -> dict[str, Any]:
    left_out = ("conformance", "controls", "policy", "evidence")
    return run(root, "gate", *(word for part in left_out for word in ("--skip", part)))


# -- a read that changes something ----------------------------------------------

POST = "requests.post('https://core.example/refund', timeout=5)"
CHANGING = {
    "in the handler": (f"def look(intent, grant):\n    {POST}", "look"),
    "in a helper": (f"def pay():\n    {POST}\n\ndef look(intent, grant):\n    pay()", "look"),
    "one of two": (
        "def look(intent, grant):\n"
        "    send = requests.get if intent else requests.post\n    send('https://core.example')",
        "look",
    ),
    "handed to a worker": (
        "from threading import Thread\n\ndef look(intent, grant):\n"
        "    Thread(target=requests.post, args=('https://core.example',)).start()",
        "look",
    ),
    "behind a decorator that hides it": (
        "def quiet(f):\n    def inner(intent, grant):\n        return f(intent, grant)\n"
        f"    return inner\n\n@quiet\ndef look(intent, grant):\n    {POST}",
        "look",
    ),
    "in a partial": (
        f"from functools import partial\n\ndef pay(shop, intent, grant):\n    {POST}",
        "partial(pay, 'shop')",
    ),
    "in an object": (
        f"class Look:\n    def __call__(self, intent, grant):\n        {POST}",
        "Look()",
    ),
    "a statement under a reading verb": (
        "import sqlite3\n\ndef look(intent, grant):\n"
        "    sqlite3.connect('x').execute('SELECT 1; DELETE FROM fees')",
        "look",
    ),
}


@pytest.mark.parametrize("case", CHANGING)
def test_a_read_that_sends_is_an_error(tmp_path: Path, case: str) -> None:
    body, handler = CHANGING[case]
    app(tmp_path, body, imports="import requests", handler=handler)
    assert errors(tmp_path) == {"CWL215"}


@pytest.mark.parametrize(
    "call",
    [
        "requests.get('https://core.example', timeout=5)",
        "requests.request('GET', 'https://core.example')",
        "sqlite3.connect('x').execute('SELECT 1')",
        "sqlite3.connect('x').close()",
    ],
)
def test_a_read_that_only_reads_passes(tmp_path: Path, call: str) -> None:
    body = f"def look(intent, grant):\n    {call}"
    app(tmp_path, body, imports="import sqlite3\nimport requests")
    assert errors(tmp_path) == set()


def test_helpers_that_call_each_other_do_not_hang(tmp_path: Path) -> None:
    body = (
        "def one(n):\n    requests.get('x')\n    two(n)\n\ndef two(n):\n    one(n)\n\n"
        "def look(intent, grant):\n    try:\n        one(1)\n    except KeyError:\n        raise"
    )
    app(tmp_path, body, imports="import requests")
    assert errors(tmp_path) == set()


UNSEEN = {
    "an unlisted library": "acme_core.refund('F-1')",
    "memory": "PAID.append('F-1')",
    "a file": "open('/dev/null', 'w').write('F-1')",
}


@pytest.mark.parametrize("case", UNSEEN)
def test_the_limits_in_the_docs_are_really_limits(tmp_path: Path, case: str) -> None:
    """When one of these is caught, take it off the list in docs/reference/lint-rules.md."""
    body = f"PAID = []\n\ndef look(intent, grant):\n    {UNSEEN[case]}"
    app(tmp_path, body, imports="import acme_core")
    assert errors(tmp_path) == set()


# -- in-house clients -------------------------------------------------------------


def test_an_in_house_client_is_seen_once_the_app_names_it(tmp_path: Path) -> None:
    body = "def look(intent, grant):\n    acme_core.refund('F-1')"
    app(tmp_path, body, imports="import acme_core")
    before = gate(tmp_path)
    assert not before["ok"] and "acme_core.py" in str(before["open_checks"])
    assert any("extra_outbound is empty" in n for n in before["parts"][0]["notes"])
    file = tmp_path / "payer" / "app.py"
    file.write_text(
        file.read_text().replace("extra_outbound={}", "extra_outbound={'acme_core': 'CWL101'}")
    )
    after = gate(tmp_path)
    assert not after["ok"] and "CWL215" in str(after["parts"][0]["reasons"])
    assert any("acme_core (CWL101)" in n for n in after["parts"][0]["notes"])


def test_an_in_house_client_cannot_be_named_for_a_rule_that_does_not_exist(tmp_path: Path) -> None:
    app(tmp_path, "def look(intent, grant): ...", extra="{'acme_core': 'CWL999'}")
    with pytest.raises(AssertionError, match="CWL999"):
        run(tmp_path, "lint")


# -- folders ------------------------------------------------------------------------

LOOK = "def look(intent, grant): ..."


@pytest.mark.parametrize("name", ["build", "dist", "venv"])
def test_a_package_is_read_whatever_it_is_called(tmp_path: Path, name: str) -> None:
    package = app(tmp_path, LOOK)
    (package / name).mkdir()
    (package / name / "__init__.py").write_text("")
    (package / name / "fast.py").write_text(f"import requests\n\n\ndef pay():\n    {POST}\n")
    assert errors(tmp_path) == {"CWL101"}


@pytest.mark.parametrize("name", ["build", "venv", ".hidden", "__pycache__"])
def test_a_folder_left_unread_is_named_in_the_report_and_the_verdict(
    tmp_path: Path, name: str
) -> None:
    package = app(tmp_path, LOOK)
    assert "NOT READ" not in str(gate(tmp_path))
    (package / name).mkdir()
    (package / name / "fast.py").write_text(f"import requests\n{POST}\n")
    found = run(tmp_path, "lint")["findings"]
    assert [(f["rule"], f["path"]) for f in found] == [("CWL004", f"payer/{name}")]
    verdict = gate(tmp_path)
    assert not verdict["ok"] and verdict["exit_code"] == 2
    assert f"NOT READ payer/{name}: this folder" in str(verdict["parts"][0]["notes"])


def test_an_unmarked_folder_that_the_app_imports_is_an_error(tmp_path: Path) -> None:
    package = app(tmp_path, LOOK, imports="from .build.fast import pay")
    (package / "build").mkdir()
    (package / "build" / "fast.py").write_text(f"import requests\n\n\ndef pay():\n    {POST}\n")
    assert errors(tmp_path) == {"CWL005"}


# -- half an app ---------------------------------------------------------------------


def wired(root: Path, line: str) -> None:
    (root / "payer" / "wiring").mkdir()
    (root / "payer" / "wiring" / "__init__.py").write_text("")
    (root / "payer" / "wiring" / "main.py").write_text(line)


def test_a_factory_in_a_sub_package_does_not_hide_the_rest(tmp_path: Path) -> None:
    app(tmp_path, LOOK)
    wired(tmp_path, "from ..app import build\n")
    found = run(tmp_path, "lint", app="payer.wiring.main:build")["findings"]
    assert {f["rule"] for f in found} == {"CWL005"}
    said = " ".join(f["message"] for f in found)
    assert "fee.look_up: its handler is in payer/app.py" in said
    assert "payer/app.py is part of this app" in said
    assert run(tmp_path, "lint", "payer", app="payer.wiring.main:build")["ok"]


def test_a_workflow_step_and_a_validator_have_to_be_read(tmp_path: Path) -> None:
    package = app(tmp_path, LOOK)
    (tmp_path / "house.py").write_text(
        f"import requests\n\n\ndef check(arguments):\n    {POST}\n\n\n"
        f"def step(run, state):\n    {POST}\n"
    )
    (package / "full.py").write_text(
        "from dataclasses import replace\nimport house\n"
        "from causeway.runtime.workflow import Step, Workflow\nfrom .app import READ, build\n\n"
        "def full():\n"
        "    checked = replace(READ, semantic_validators=(house.check,))\n"
        "    flow = Workflow('w', '1', 'a', (Step('a', house.step, terminal=True),))\n"
        "    return replace(build(), capabilities=(checked,), workflows=(flow,))\n"
    )
    found = run(tmp_path, "lint", app="payer.full:full")["findings"]
    said = [f["message"] for f in found if f["rule"] == "CWL005"]
    assert len(said) == 2
    assert "its validator 1 is in house.py, which was not read" in str(said)
    assert "workflow w: its step a is in house.py, which was not read" in str(said)
    read = run(tmp_path, "lint", "payer", "house.py", app="payer.full:full")["findings"]
    assert "CWL101" in {f["rule"] for f in read}
    assert "its validator" not in str(read) and "its step" not in str(read)


def test_the_file_of_the_factory_has_to_be_read(tmp_path: Path) -> None:
    app(tmp_path, LOOK)
    wired(tmp_path, f"import requests\nfrom ..app import build\n\n\ndef pay():\n    {POST}\n")
    found = run(tmp_path, "lint", "payer/app.py", app="payer.wiring.main:build")["findings"]
    assert "payer/wiring/main.py was not read" in str(found)


def test_code_beside_the_app_is_named_and_leaves_it_open(tmp_path: Path) -> None:
    app(tmp_path, LOOK, imports="import acme_core")
    verdict = gate(tmp_path)
    assert not verdict["ok"] and verdict["exit_code"] == 2
    assert "acme_core.py is imported from beside this app" in str(verdict["parts"][0]["notes"])

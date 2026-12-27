"""An approval follows the same declarations and files across workers."""

import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from tests.lint_cases.declared import CLEAN, pay

from causeway.contracts.risk import Touches
from causeway.errors import ConfigurationError
from causeway.registry import CapabilityRegistry, CapabilityResult, CodeDigest, code_digest
from causeway.sdk import Platform
from causeway.sdk.app import AppSpec, Daily


def handler(*args: Any) -> CapabilityResult:
    return CapabilityResult({"values": {"one", "two", "three"}})


def identify(spec: AppSpec) -> CodeDigest:
    return code_digest(spec, CapabilityRegistry(spec.capabilities))


def app() -> AppSpec:
    spec = CLEAN()
    return replace(spec, capabilities=(replace(spec.capabilities[0], handler=handler),))


def test_two_processes_agree() -> None:
    command = "from test_code_digest import app, identify; print(identify(app()).all)"
    paths = os.pathsep.join([str(Path(__file__).parent), "src", "."])
    results = [
        subprocess.check_output(
            [sys.executable, "-c", command], text=True,
            env=os.environ | {"PYTHONHASHSEED": str(seed), "PYTHONPATH": paths},
        ).strip()
        for seed in range(5)
    ]
    assert set(results) == {identify(app()).all}


def test_one_changed_line_changes_it(tmp_path: Path) -> None:
    root = tmp_path / "helpers"
    root.mkdir()
    file = root / "check.py"
    file.write_text("value = 1\n")
    spec = replace(app(), code_roots=(root,))
    first = identify(spec)
    file.write_text("value = 2\n")
    second = identify(spec)
    assert first.declarations == second.declarations
    assert first.files != second.files and first.all != second.all
    assert first.python and first.packages and all(not Path(k).is_absolute() for k in first.files)
    assert any(k.endswith("test_code_digest.py") for k in first.files)


def test_a_handler_swapped_from_a_second_module_changes_it() -> None:
    spec = app()
    cap, = spec.capabilities
    other = replace(spec, capabilities=(replace(cap, handler=pay),))
    assert identify(spec).declarations != identify(other).declarations


def test_every_word_counts() -> None:
    spec = app()
    cap, = spec.capabilities
    before = identify(spec)
    for change in [
        replace(spec, daily=Daily(runs=1)),
        replace(spec, capabilities=(replace(cap, summary="New title"),)),
        replace(spec, fact_providers=()),
    ]:
        assert before.declarations != identify(change).declarations
    assert cap.touches == {Touches.NOTHING}


def test_no_file_no_approval() -> None:
    spec = app()
    cap, = spec.capabilities
    with pytest.raises(ConfigurationError, match=r"its code cannot be read.*no approval"):
        identify(replace(spec, capabilities=(replace(cap, handler=len),)))


def test_a_new_sign_in_for_the_sample_is_the_same_build() -> None:
    from datetime import UTC, datetime

    from causeway.contracts.identity import Principal, PrincipalKind
    from causeway.sdk.app import Sample

    person = Principal("reader", PrincipalKind.HUMAN, "desk")
    sample = Sample("summarise_claim", {"claim_id": "CL-123456"}, person, "service")
    spec = replace(app(), samples=(sample,))
    signed = replace(person, authenticated_at=datetime.now(UTC), proof="fresh")
    same = replace(spec, samples=(replace(sample, principal=signed),))
    assert identify(spec).all == identify(same).all
    changed = replace(sample, principal=replace(signed, roles=frozenset({"supervisor"})))
    assert identify(spec).all != identify(replace(spec, samples=(changed,))).all


def test_a_callable_without_python_source() -> None:
    from operator import itemgetter

    spec = app()
    cap, = spec.capabilities
    with pytest.raises(ConfigurationError, match=r"its code cannot be read.*no approval"):
        identify(replace(spec, capabilities=(replace(cap, handler=itemgetter("one")),)))


def test_parent_folders_do_not_count(tmp_path: Path) -> None:
    builds = []
    spec = app()
    for parent in ("first", "second"):
        root = tmp_path / parent / "helpers"
        root.mkdir(parents=True)
        (root / "check.py").write_text("value = 1\n")
        builds.append(identify(replace(spec, code_roots=(root,))))
    assert builds[0] == builds[1]


def test_distribution_version_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    package = SimpleNamespace(name="helper", version="1", read_text=lambda _: None)
    monkeypatch.setattr("causeway.registry.code.distributions", lambda: [package])
    spec = app()
    first = identify(spec)
    package.version = "2"
    second = identify(spec)
    assert first.packages == {"helper": "1"} and second.packages == {"helper": "2"}
    assert first.all != second.all


def test_python_version_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = app()
    first = identify(spec)
    monkeypatch.setattr("platform.python_version", lambda: "0.0.1")
    second = identify(spec)
    assert second.python == "0.0.1"
    assert first.all != second.all


def interactive() -> AppSpec:
    from test_begin_required import small_app

    spec = small_app()
    cap, = spec.capabilities
    return replace(spec, capabilities=(replace(cap, handler=len),))


def test_production_needs_source() -> None:
    with pytest.raises(ConfigurationError) as caught:
        Platform.build(interactive(), environment="production")
    assert str(caught.value) == (
        "callback builtins.len: its code cannot be read, so no approval can be bound to it: "
        "define it in a Python source file"
    )


def test_sandbox_without_source() -> None:
    with Platform.build(interactive()) as platform:
        assert platform.code_digest.all


def test_same_process() -> None:
    with Platform.build(interactive()) as first, Platform.build(interactive()) as second:
        assert first.code_digest == second.code_digest


def worker(path: Path, task: str, *, shop: bool = False) -> str:
    script = """
import sys
from dataclasses import replace
from guard_kit import Desk
from causeway.stores import SqliteStore

if sys.argv[3] == "shop":
    sys.path.insert(0, sys.argv[4])
    from shopapp import pay
else:
    def pay(intent, grant):
        raise AssertionError("a stale approval ran")

def change(cap):
    return replace(cap, handler=pay) if cap.id == "refund_deposit" else cap

with SqliteStore(sys.argv[1]) as store:
    desk = Desk(store, change=change)
    if sys.argv[2] == "digest":
        print(desk.platform.code_digest.all)
    elif sys.argv[2] == "approve":
        _, pause = desk.approved()
        print(pause.action_id)
    else:
        intent = store.action(sys.argv[2]).intent
        print(desk.refused(lambda: desk.guard.resume(intent.action_id, run_id=intent.run_id)))
"""
    paths = os.pathsep.join([str(Path(__file__).parent), "src", "."])
    return subprocess.check_output(
        [sys.executable, "-c", script, str(path), task, "shop" if shop else "", str(path.parent)],
        text=True,
        env=os.environ | {"PYTHONPATH": paths}, timeout=60,
    ).strip()


def test_processes_differ(tmp_path: Path) -> None:
    path = tmp_path / "desk.db"
    assert worker(path, "digest") != worker(path, "digest")


def test_stale_code(tmp_path: Path) -> None:
    path = tmp_path / "desk.db"
    action = worker(path, "approve")
    assert worker(path, action) == "stale_code"


def test_generated_callback_in_a_module() -> None:
    from types import FunctionType

    spec = app()
    cap, = spec.capabilities
    generated = FunctionType(handler.__code__.replace(co_filename="<cell>"), globals())
    with pytest.raises(ConfigurationError, match="define it in a Python source file"):
        identify(replace(spec, capabilities=(replace(cap, handler=generated),)))


@pytest.mark.parametrize("build", [False, True])
def test_inside_is_a_distinct_declaration(build: bool) -> None:
    from causeway.registry import INSIDE

    spec = app()

    def signature(destinations: frozenset[str]) -> str:
        cap = replace(spec.capabilities[0], destinations=destinations)
        if build:
            return identify(replace(spec, capabilities=(cap,))).declarations
        return CapabilityRegistry([cap]).digest

    assert signature(INSIDE) != signature(frozenset())


def test_a_changed_import_ends_an_approval(tmp_path: Path) -> None:
    shop = tmp_path / "shopapp"
    client = tmp_path / "paylib"
    shop.mkdir()
    client.mkdir()
    (shop / "__init__.py").write_text(
        "def pay(intent, grant):\n"
        "    from paylib import client\n"
        "    return client.pay(intent, grant)\n"
    )
    (client / "__init__.py").write_text("")
    (client / "client.py").write_text(
        "from .ledger import pay\nraise AssertionError('import ran')\n"
    )
    ledger = client / "ledger.py"
    ledger.write_text("import paylib.client\naccount = 'original'\n")

    path = tmp_path / "desk.db"
    action = worker(path, "approve", shop=True)
    first = worker(path, "digest", shop=True)
    assert first == worker(path, "digest", shop=True)
    ledger.write_text("import paylib.client\naccount = 'changed'\n")
    assert first != worker(path, "digest", shop=True)
    assert worker(path, action, shop=True) == "stale_code"


def test_imports_from_code_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "hooks"
    root.mkdir()
    (root / "callback.py").write_text("import local_rates, json\n")
    (tmp_path / "local_rates.py").write_text("from region.bank import rate\n")
    bank = tmp_path / "region" / "bank"
    bank.mkdir(parents=True)
    (bank / "__init__.py").write_text("from .constants import rate\n")
    (bank / "constants.py").write_text("rate = 1\n")
    dist = tmp_path / "local_rates-1.dist-info"
    dist.mkdir()
    (dist / "METADATA").write_text("Name: local_rates\nVersion: 1\n")
    (dist / "RECORD").write_text("local_rates.py,,\n")
    (dist / "direct_url.json").write_text('{"dir_info":{"editable":true}}')
    monkeypatch.syspath_prepend(str(tmp_path))
    files = identify(replace(app(), code_roots=(root,))).files
    assert {"local_rates.py", "region/bank/__init__.py", "region/bank/constants.py"} <= files.keys()
    assert not any(name.startswith(("json/", "pytest/")) for name in files)


def test_unreadable_imports(tmp_path: Path) -> None:
    (tmp_path / "client.py").write_text("from import\n")
    with pytest.raises(ConfigurationError, match=r"client.py.*fix the Python source"):
        identify(replace(app(), code_roots=(tmp_path,)))


def test_relative_import_above_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    package = tmp_path / "shop"
    hooks = package / "hooks"
    hooks.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (hooks / "__init__.py").write_text("from .. import ledger\n")
    (package / "ledger.py").write_text("account = 1\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    files = identify(replace(app(), code_roots=(hooks,))).files
    assert "shop/ledger.py" in files


def test_local_module_under_an_installed_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "hooks"
    root.mkdir()
    (root / "handler.py").write_text("from payments import custom, standard\n")
    package = tmp_path / "payments"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "custom.py").write_text("account = 1\n")
    (package / "standard.py").write_text("account = 2\n")
    dist = tmp_path / "payments-1.dist-info"
    dist.mkdir()
    (dist / "METADATA").write_text("Name: payments\nVersion: 1\n")
    (dist / "RECORD").write_text("payments/__init__.py,,\npayments/standard.py,,\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    build = identify(replace(app(), code_roots=(root,)))
    assert build.packages["payments"] == "1"
    assert {k for k in build.files if k.startswith("payments/")} == {"payments/custom.py"}


def test_only_named_prompts_change_the_build(tmp_path: Path) -> None:
    from causeway.cli.proof import declarations, write
    from causeway.sdk.release import check_release
    from causeway.templates.general.app import build

    prompt = tmp_path / "task.md"
    prompt.write_bytes(b"Offer help.\r\n")
    extra = [tmp_path / f"other{suffix}" for suffix in (".md", ".txt", ".j2", ".jinja", ".prompt")]
    for file in extra:
        file.write_text("Other text.")
    spec = replace(build(), code_roots=(tmp_path,), prompts=(prompt,))
    first = identify(spec)
    proof = tmp_path / "release.json"
    states = dict.fromkeys(("lint", "conformance", "controls"), "pass")
    write(str(proof), Platform.build(spec), states, {}, ())
    prompt.write_bytes(b"Offer help.\n")
    second = identify(spec)
    assert first.files != second.files and first.all != second.all
    assert not any(Path(key).is_absolute() for key in second.files)
    extra[0].write_text("Edited.")
    assert second == identify(spec)
    changed = Platform.build(spec)
    _, problems = check_release(
        proof, spec, changed.code_digest, changed.policy.pack.artifact_digest,
    )
    assert any("other files" in line and prompt.name in line for line in problems)
    report = "\n".join(declarations(changed, []))
    assert all(file.name in report for file in extra) and prompt.name not in report
    prompt.unlink()
    with pytest.raises(ConfigurationError, match=r"task\.md.*prompts"):
        identify(spec)


def test_a_single_prompt_needs_a_tuple(tmp_path: Path) -> None:
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Give the opening hours.")
    with pytest.raises(ConfigurationError, match=r"prompts=\(Path"):
        identify(replace(app(), prompts=prompt))

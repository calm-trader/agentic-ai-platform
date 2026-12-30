"""A gate keeps all requested observations and publishes at most one proof."""

import json
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from causeway.cli import check, main
from causeway.errors import ConfigurationError, StoreUnavailable
from causeway.sdk import AppSpec, Platform
from causeway.sdk import release as reader
from causeway.templates.general.app import build

APP = "causeway.templates.general.app:build"


def offline(name: str) -> Any:
    raise ConnectionError("test store offline")


def command(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, dict[str, Any]]:
    code = main([*args, "--json"])
    return code, json.loads(capsys.readouterr().out)


def test_store(capsys: pytest.CaptureFixture[str]) -> None:
    for args in (["controls", "--run"], ["conformance", "--only", "CW-REG-01"],
                 ["gate", "--skip", "policy", "--skip", "evidence", "--skip", "conformance"]):
        code, data = command(capsys, *args, "--app", APP, "--open-store", __name__ + ":offline")
        assert code == 1 and not data["ok"]
        assert "test store offline" in str(data["store_contract"])


def test_unrun_store(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from causeway import conformance

    report = conformance.run_conformance(build(), only=())
    monkeypatch.setattr(conformance, "run_conformance", lambda *a, **kw: report)
    for args in (["controls", "--run"], ["conformance"]):
        code, data = command(capsys, *args, "--app", APP, "--open-store", __name__ + ":offline")
        assert code == 2 and "store" in data.get("could_not_run", "")


def test_listing(capsys: pytest.CaptureFixture[str]) -> None:
    code, data = command(capsys, "controls", "--app", APP)
    assert code == 0 and data["controls"] and data["ok"]


def test_check_details(capsys: pytest.CaptureFixture[str]) -> None:
    code, data = command(capsys, "conformance", "--app", APP, "--only", "CW-REG-01")
    assert code == 0 and "checks" in data
    assert data["exit_code"] == 0 and data["facts"]
    assert {r["case_id"] for c in data["checks"] for r in c["results"] if r["facts"]}


def test_factory_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    made = Platform.build(build())
    monkeypatch.setattr(sys.modules[__name__], "factory", lambda: made, raising=False)
    assert main(["failures", "--app", __name__ + ":factory", "--only", "gone"]) == 2
    with pytest.raises(StoreUnavailable):
        made.store.head()


def test_incomplete_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.modules[__name__], "empty", replace(build(), samples=()), raising=False)
    assert main(["failures", "--app", __name__ + ":empty", "--only", "KF-05"]) == 2


NODE = "tests/test_a.py::test_case"


@pytest.fixture
def parameters(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_a.py").write_text(
        "import pytest\n@pytest.mark.parametrize('n', [1, 2])\ndef test_case(n): assert n\n"
    )
    return tmp_path


def test_filtered(parameters: Path) -> None:
    (parameters / "conftest.py").write_text(
        "def pytest_collection_modifyitems(config, items):\n"
        "    if not config.option.collectonly: items.pop()\n"
    )
    assert check._run_tests([NODE])[NODE] != "pass"


def test_all_parameters(parameters: Path) -> None:
    assert check._run_tests([NODE])[NODE] == "pass"


def test_automatic(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, data = command(capsys, "gate", "--app", APP, "--proof", str(tmp_path / "proof"),
                         "--skip", "conformance", "--skip", "controls")
    for part in data["parts"]:
        if part["name"] in ("policy", "evidence"):
            assert part["reasons"] == ["no input supplied"]
    assert code == 2 and not (tmp_path / "proof").exists()


def test_explicit(capsys: pytest.CaptureFixture[str]) -> None:
    code, data = command(capsys, "gate", "--app", APP, "--skip", "policy", "--skip", "evidence",
                         "--skip", "conformance", "--skip", "controls")
    assert code == 0
    assert all(p["reasons"] == ["left out with --skip"]
               for p in data["parts"] if p["name"] in {"policy", "evidence"})


def test_key_only(capsys: pytest.CaptureFixture[str]) -> None:
    args = ("gate", "--app", APP, "--skip", "policy", "--skip", "evidence",
            "--skip", "conformance", "--skip", "controls", "--public-key", "missing")
    code, data = command(capsys, *args)
    assert code == 2 and "anchor" in data["could_not_run"]


def test_overlap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "proof"
    target.write_text("earlier")
    gate = check._gate
    args = ["gate", "--app", APP, "--proof", str(target)]
    seen = []

    def second(*a: Any, **kw: Any) -> Any:
        monkeypatch.setattr(check, "_gate", gate)
        seen.append(main(args))
        return gate(*a, **kw)

    monkeypatch.setattr(check, "_gate", second)
    assert main(args) == 0
    assert seen == [2]
    assert any(p.read_text() == "earlier" for p in tmp_path.glob(".proof.old-*"))
    assert reader.read_proof(target).app == build().name


def test_one_writer(tmp_path: Path) -> None:
    path = tmp_path / "release"
    assert main(["gate", "--app", APP, "--proof", str(path)]) == 0
    assert reader.read_proof(path).parts["conformance"] == "pass"


@pytest.fixture
def saved(tmp_path: Path) -> Path:
    path = tmp_path / "release"
    assert main(["gate", "--app", APP, "--proof", str(path)]) == 0
    return path


def test_proof(saved: Path) -> None:
    proof = reader.read_proof(saved)
    assert proof.parts["lint"] == "pass"
    assert {r.key for r in proof.results} == set(proof.expected)
    assert any(r.facts and r.key.case_id for r in proof.results)


def test_missing_results(saved: Path) -> None:
    data = json.loads(saved.read_text())
    assert "results" in data
    data["results"].pop()
    saved.write_text(json.dumps(data))
    with pytest.raises((ValueError, ConfigurationError), match="missing"):
        reader.read_proof(saved)


def test_waiver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.cli.proof import waiver_ids
    from causeway.lint import LintReport, Waiver

    monkeypatch.chdir(tmp_path)
    item = Waiver("CWL120", str(tmp_path / "src/one.py"), 3, "À revoir", True)

    def key(w: Waiver, build: str = "build") -> tuple[str, ...]:
        return waiver_ids(LintReport((), waivers=(w,)), build)

    assert key(item) == key(replace(item, path="src/one.py"))
    assert len({
        key(item), key(replace(item, path="lib/one.py")), key(replace(item, reason="review")),
        key(replace(item, line=4)), key(item, "next"),
    }) == 5


def sample_proof(spec: AppSpec | None = None) -> reader.ReleaseProof:
    from causeway.conformance.assessment import Result
    from test_platform_start import proof_for

    if spec is None:
        spec = build()
    with Platform.build(spec) as platform:
        proof = proof_for(spec, platform.registry)
    rows = [
        Result(r.key, "pass", "test system") if r.key.id == "adapters" else r
        for r in proof.results
    ]
    from causeway.conformance.adapters import adapter_plan

    rows.extend(Result(k, "pass", "sample checked") for k in sorted(adapter_plan(spec)))
    probes = reader.fact_cases({r.key for r in rows})
    rows = [replace(r, evidence=probes) if r.key.id == "adapters" else r for r in rows]
    return replace(proof, parts=proof.parts | {"adapters": "pass"}, adapters="pass",
                   results=tuple(rows), expected=frozenset(r.key for r in rows))


def problems(proof: reader.ReleaseProof) -> list[str]:
    return reader.check_release(proof, build(), proof.code, proof.policy_digest)[1]


def test_checked_inventory() -> None:
    assert not problems(sample_proof())


def test_lost_adapter() -> None:
    proof = sample_proof()
    results = tuple(r for r in proof.results if r.key.id != "CW-ADP-03")
    assert problems(replace(proof, results=results, expected=frozenset(r.key for r in results)))


def with_waiver(key: str) -> reader.ReleaseProof:
    proof = sample_proof()
    rows = tuple(
        replace(r, evidence=(key,)) if r.key.id == "lint" else r for r in proof.results
    )
    return replace(proof, lint_comments=(key,), results=rows)


def test_bound_waiver() -> None:
    key = reader.waiver_id("CWL101", "src/module.py", 1, "explained", sample_proof().code.all)
    assert not problems(with_waiver(key))


def test_wrong_waiver() -> None:
    build_id = sample_proof().code.all
    for path, tag in [("../other.py", build_id), ("a.py", "other")]:
        key = reader.waiver_id("CWL101", path, 1, "explained", tag)
        assert problems(with_waiver(key))
    assert problems(with_waiver("waiver:CWL101:a.py:1:missing:" + build_id))


def test_contract_omitted() -> None:
    from causeway.conformance.assessment import CheckKey, Result

    proof = sample_proof()
    key = CheckKey("store", "contract", proof.app)
    row = Result(key, "not_applicable", "no store")
    given = replace(proof, expected=proof.expected | {key}, results=(*proof.results, row))
    with pytest.raises(ValueError, match="contract"):
        reader.read_proof(given)


def contract() -> reader.ReleaseProof:
    from causeway.conformance.assessment import CheckKey, Result
    from causeway.conformance.stores import REQUIRED

    proof = sample_proof()
    rows = [
        replace(r, scope="durable", evidence=("example:open", "FixtureStore"))
        if r.key.id == "conformance" else r for r in proof.results
    ]
    rows.append(Result(CheckKey("store", "contract", proof.app), "pass", "FixtureStore"))
    for name in REQUIRED:
        key = CheckKey("store", name, "FixtureStore")
        rows.append(Result(key, "pass", "checked", scope="durable"))
    return replace(proof, results=tuple(rows), expected=frozenset(r.key for r in rows))


def test_store_evidence() -> None:
    assert not problems(contract())


def test_store_erased() -> None:
    proof = contract()
    rows = tuple(r for r in proof.results if r.key.part != "store")
    assert problems(replace(proof, results=rows, expected=frozenset(r.key for r in rows)))


def test_lost_fact_probe() -> None:
    proof = sample_proof()
    assert not problems(proof)
    rows = tuple(replace(r, evidence=()) if r.key.id == "adapters" else r
                 for r in proof.results)
    assert problems(replace(proof, results=rows))


def test_repeated_provider_requests() -> None:
    spec = build()
    spec = replace(spec, samples=(*spec.samples, spec.samples[-1]))
    proof = sample_proof(spec)
    extra = next(r for r in proof.results
                 if r.key.id == "CW-ADP-02" and r.key.case_id == "1")
    assert not reader.check_release(proof, spec, proof.code, proof.policy_digest)[1]
    kept = tuple(r for r in proof.results if r != extra)
    keys = frozenset(r.key for r in kept)
    probes = reader.fact_cases(set(keys))
    rows = tuple(replace(r, evidence=probes) if r.key.id == "adapters" else r for r in kept)
    lost = replace(proof, results=rows, expected=keys)
    assert reader.check_release(lost, spec, proof.code, proof.policy_digest)[1]


def open_memory(name: str) -> Any:
    from causeway.stores import MemoryStore

    return MemoryStore()


def test_gate_keeps_store(tmp_path: Path) -> None:
    path = tmp_path / "proof"
    opener = __name__ + ":open_memory"
    assert main(["gate", "--app", APP, "--proof", str(path), "--open-store", opener]) == 0
    proof = reader.read_proof(path)
    review, = (r for r in proof.results if r.key.id == "conformance")
    assert review.scope == "one connection" and review.evidence == (opener, "MemoryStore")
    assert any(r.key.part == "store" and r.key.id == "contract" for r in proof.results)


def control_problems(state: str, fact: str, *more: str) -> list[str]:
    from test_cli_commands import with_control
    from test_platform_start import proof_for

    spec = with_control("CW-ID-01")
    earlier = spec.profile.controls[:-1]
    claim = replace(spec.profile.controls[-1], facts=("order.in_return_window", *more))
    spec = replace(spec, profile=replace(spec.profile, controls=(*earlier, claim)))
    with Platform.build(spec) as platform:
        proof = proof_for(spec, platform.registry)
    rows = tuple(
        replace(r, state=state, facts=frozenset({fact})) if r.key.id == "CW-ID-01"
        else replace(r, facts=frozenset({"order.in_return_window"}))
        if r.key.id == "CW-APP-01" else r
        for r in proof.results
    )
    return reader.check_release(
        replace(proof, results=rows), spec, proof.code, proof.policy_digest,
    )[1]


def test_no_control_witness() -> None:
    assert control_problems("not_applicable", "order.in_return_window")
    assert control_problems("pass", "other")


def test_control_witness() -> None:
    assert not control_problems("pass", "order.in_return_window")


def test_store_disowned() -> None:
    proof = contract()
    rows = tuple(
        replace(r, scope="app") if r.key.id == "conformance" else r
        for r in proof.results if r.key.part != "store"
    )
    assert problems(replace(proof, results=rows, expected=frozenset(r.key for r in rows)))


def test_one_fact_missing() -> None:
    assert control_problems("pass", "order.in_return_window", "other")


def test_erased_provider() -> None:
    proof = sample_proof()
    rows = tuple(replace(r, state="not_applicable", reason="no fact")
                 if r.key.id == "CW-ADP-02" else r for r in proof.results)
    assert problems(replace(proof, results=rows))

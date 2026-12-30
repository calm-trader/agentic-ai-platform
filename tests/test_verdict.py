"""Each scope needs its own witness. A second sample can supply it."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from causeway.cli import check, main
from causeway.conformance import CheckResult, ConformanceReport
from causeway.publish import publish


def _samples(second: str) -> ConformanceReport:
    idle = CheckResult("CW-DATA-06", "mask", "read", "not_applicable",
                       "not tested: give a sample reading a protected field", case_id="0")
    tried = replace(idle, capability=second, status="pass", detail="masked", case_id="1")
    return ConformanceReport((idle, tried), expected=frozenset({idle.key, tried.key}))


def test_fitting_sample() -> None:
    report = _samples("read")
    assert report.ok and report.status_of("CW-DATA-06") == "pass"
    idle, tried = report.results
    assert not replace(report, results=(replace(idle, status="fail"), tried)).ok


def test_neighbour_open() -> None:
    report = _samples("other")
    assert not report.ok
    assert "protected field" in report.as_text()


def test_private_replacement(tmp_path: Path) -> None:
    target = tmp_path / "private"
    target.touch(mode=0o600)

    def build(path: Path) -> None:
        path.write_text("fresh")
        path.chmod(0o644)

    publish(target, build, kind="file", replace_owned=True)
    assert target.stat().st_mode & 0o777 == 0o600


def test_no_controls(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    app = "causeway.templates.general.app:build"
    code = main(["gate", "--app", app, "--proof", str(tmp_path / "proof"), "--json"])
    data = json.loads(capsys.readouterr().out)
    part = next(p for p in data["parts"] if p["name"] == "controls")
    assert part["state"] == "not_applicable" and "enforces none" in str(part)
    assert code == 0


def read_only():
    from causeway.templates.general.app import build

    spec = build()
    return replace(spec, capabilities=spec.capabilities[:1], samples=spec.samples[:1],
                   statements=(), domain_packs=(replace(spec.domain_packs[0],
                                                       rules=spec.domain_packs[0].rules[:1]),))


def test_only_idle(capsys: pytest.CaptureFixture[str]) -> None:
    app = __name__ + ":read_only"
    code = main(["conformance", "--app", app, "--only", "CW-RUN-05", "--json"])
    data = json.loads(capsys.readouterr().out)
    assert code == 2 and not data["ok"] and "CW-RUN-05" in data["verdict"]


def test_silent_filter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    Path("tests").mkdir()
    Path("tests/test_c.py").write_text(
        "import pytest\n@pytest.mark.parametrize('n', [1, 0])\ndef test_control(n): assert n\n"
    )
    Path("conftest.py").write_text("def pytest_collection_modifyitems(items): items.pop()\n")
    node = "tests/test_c.py::test_control"
    assert check._run_tests([node])[node] != "pass"


def _production(spec, proof: Path, database: Path) -> None:
    import secrets

    from causeway.authority.ecdsa import EcdsaSigner
    from causeway.conformance.bench import StandInJudge
    from causeway.registry.models import ModelCatalog
    from causeway.sdk.platform import PRODUCTION, offline_catalog
    from causeway.stores import SqliteStore
    from causeway.templates.production import production

    class Broker:
        sandbox = False

        def mint(self, **request):
            raise AssertionError("startup requested a grant")

    class Login:
        def verify(self, token, *, now):
            raise AssertionError("startup requested sign-in")

    judge = StandInJudge()
    judge.model_id = "test-judge"
    card, = offline_catalog(spec).all()
    card = replace(card, id=judge.model_id, serves=frozenset({judge.model_id}),
                   residency=min(spec.profile.requirements.model_residency, default="local"),
                   agreements=card.agreements | spec.profile.requirements.model_agreements)
    private, _ = EcdsaSigner.generate()
    signer = EcdsaSigner(active_key_id="local", private_key=private,
                         tag_key=secrets.token_bytes(32))
    with SqliteStore(database) as store, production(
        spec, release=proof, sign_in=Login(), credentials=Broker(),
        judge=judge, judge_model_id=judge.model_id, catalog=ModelCatalog([card]), store=store,
        signer=signer, can_read_packet=lambda reader, queue, tenant: reader.tenant == tenant,
    ) as live:
        assert live.environment == PRODUCTION


@pytest.mark.parametrize("name", [
    "causeway.templates.general", "causeway.templates.financial",
    "causeway.templates.government", "causeway.templates.healthcare",
    "apps.benefits_casework", "apps.client_service", "apps.patient_access",
    "apps.sparring_partner", "reads", "no_payments", "no_protected",
])
def test_gate_then_start(name, tmp_path, monkeypatch, capsys):
    from importlib import import_module

    module = import_module({
        "reads": "causeway.templates.government",
        "no_payments": "causeway.templates.general",
        "no_protected": "causeway.templates.general",
    }.get(name, name) + ".app")
    if name == "reads":
        from causeway.templates import write_template

        write_template("government", "read_office", tmp_path)
        # Removing the writer also removes its waiver.
        file = tmp_path / "read_office" / "capabilities.py"
        file.write_text("".join(line for line in file.read_text().splitlines(keepends=True)
                                if "# causeway: allow CWL202" not in line))
        monkeypatch.syspath_prepend(str(tmp_path))
        module = import_module("read_office.app")
    if name in {"reads", "no_payments", "no_protected"}:
        full = module.build()
        spec = replace(full, capabilities=full.capabilities[:1], samples=full.samples[:1],
                       statements=(), domain_packs=(replace(full.domain_packs[0],
                                                           rules=full.domain_packs[0].rules[:1]),))
        if name == "no_protected":
            pack, = spec.domain_packs
            grant = replace(pack.rules[0], permitted_fields=frozenset({"paid"}))
            spec = replace(spec, domain_packs=(replace(pack, rules=(grant,)),))
        monkeypatch.setattr(module, "build", lambda: spec)
    proof = tmp_path / "proof"
    code = main(["gate", "--app", module.__name__ + ":build", "--proof", str(proof), "--json"])
    data = json.loads(capsys.readouterr().out)
    assert code == 0, data.get("could_not_run") or data["parts"]
    assert data["ok"] and not data["open_conditions"]
    _production(module.build(), proof, tmp_path / "site.db")


def test_retired_private_proof(tmp_path, capsys):
    proof = tmp_path / "proof"
    proof.touch(mode=0o600)
    assert main(["gate", "--app", "causeway.templates.general.app:build",
                 "--proof", str(proof)]) == 0
    assert proof.stat().st_mode & 0o777 == 0o600


def test_erased_witness(tmp_path, capsys):
    from causeway.sdk.release import check_release, read_proof
    from causeway.templates.general.app import build

    path = tmp_path / "proof"
    assert main(["gate", "--app", "causeway.templates.general.app:build",
                 "--proof", str(path)]) == 0
    proof = read_proof(path)
    for check_id in {r.key.id for r in proof.results
                     if r.key.part == "conformance" and r.state == "pass"}:
        rows = tuple(replace(r, state="not_applicable", reason="no role")
                     if r.key.id == check_id else r for r in proof.results)
        _, issues = check_release(replace(proof, results=rows), build(),
                                  proof.code, proof.policy_digest)
        assert check_id in str(issues)


def test_reachable_field():
    from apps.client_service.app import build

    from causeway.conformance import run_conformance

    spec = build()
    original = next(s for s in spec.samples if s.capability == "research.lookup")
    adviser = next(s.principal for s in spec.samples if "adviser" in s.principal.roles)
    public = replace(original, principal=adviser, purpose="investment_research",
                     arguments={"issuer_id": "iss-alder", "fields": ["rating", "summary"]})
    app = replace(spec, samples=tuple(public if s == original else s for s in spec.samples))
    packs = tuple(replace(pack, rules=tuple(
        replace(r, principal_roles=frozenset({"adviser"}),
                purposes=frozenset({"investment_research"}))
        if r.id == "allow-research-lookup" else r for r in pack.rules
    )) for pack in app.domain_packs)
    gap = run_conformance(app, only=["CW-DATA-06", "CW-FACT-01", "CW-FACT-04"]).verdict
    assert gap.state == "open" and "deal_execution" in gap.reason
    for allowed in (replace(app, domain_packs=packs),
                    replace(app, samples=(*app.samples, original))):
        report = run_conformance(allowed, only=["CW-DATA-06", "CW-FACT-01", "CW-FACT-04"])
        assert report.ok, report.verdict.reason


def test_unsupported_exception(tmp_path, capsys):
    target = tmp_path / "proof"
    code = main(["gate", "--app", "apps.patient_access.app:build", "--proof", str(target),
                 "--not-here", "part2.consent=not needed", "--json"])
    doc = json.loads(capsys.readouterr().out)
    assert code == 2 and "cannot confirm" in doc["verdict"]
    assert "part2.consent" in doc["verdict"] and not target.exists()

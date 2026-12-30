"""Independent lists and observations for the gate."""

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from causeway.canonical import canonical_json
from causeway.errors import ProfileViolation
from causeway.sdk import Platform
from test_platform_start import site as site_fixture


def test_complete() -> None:
    from causeway.conformance.assessment import CheckKey, Result, assess

    key = CheckKey("lint", "sources", "app")
    result = Result(key, "pass", "read app")
    assert assess(frozenset({key}), (result,)).ok
    assert assess(frozenset({key}), (replace(result, state="fail"),)).exit_code == 1


def test_inventory() -> None:
    from causeway.conformance.assessment import CheckKey, Result, assess

    key = CheckKey("lint", "sources", "app")
    other = replace(key, subject="other")
    result = Result(key, "pass", "read app")
    want = frozenset({key})
    for expected, rows in [
        (want, (result, result)), (want, (result, replace(result, key=other))),
        (want | {other}, (result,)), (want, (replace(result, state="unknown"),)),
        (want, (replace(result, state="pass", origin="automatic"),)),
        (want, (replace(result, state="not_applicable"),)), (frozenset(), ()),
    ]:
        assert assess(expected, rows).exit_code == 2


@pytest.fixture
def deployment() -> Any:
    return site_fixture.__wrapped__()


@pytest.mark.parametrize(("part", "summary"), [
    ("pass", "skipped"), ("skipped", "pass"), (None, "pass"),
])
@pytest.mark.parametrize("file", [False, True])
def test_contradiction(
    deployment: Any, part: str | None, summary: str, file: bool, tmp_path: Path,
) -> None:
    spec, proof, options = deployment
    parts = dict(proof.parts)
    if part is None:
        del parts["adapters"]
    else:
        parts["adapters"] = part
    given = replace(proof, parts=parts, adapters=summary)
    if file:
        path = tmp_path / "proof.json"
        path.write_text(canonical_json(given))
        given = path
    with pytest.raises(ProfileViolation, match="adapters: summary disagrees"):
        Platform.build(spec, release=given, **options)


def test_matching(deployment: Any) -> None:
    from causeway.templates.general.app import build
    from test_cli_controls_edge import sample_proof

    spec, proof, options = deployment
    with Platform.build(spec, release=proof, **options):
        pass
    sampled = replace(build(), profile=spec.profile)
    with Platform.build(sampled, release=sample_proof(sampled), **options):
        pass


@pytest.mark.parametrize("fault", ["extra", "missing", "unused", "waiver"])
def test_part_inventory(deployment: Any, fault: str) -> None:
    spec, proof, options = deployment
    if fault == "extra":
        proof = replace(proof, parts=proof.parts | {"invented": "pass"})
    if fault == "missing":
        proof = replace(proof, parts={k: v for k, v in proof.parts.items() if k != "policy"})
    if fault == "unused":
        proof = replace(proof, not_here={"unused": "never applies"})
    if fault == "waiver":
        proof = replace(proof, waivers=("unused",))
    with pytest.raises(ProfileViolation, match="causeway gate"):
        Platform.build(spec, release=proof, **options)


def test_key_without_anchor() -> None:
    from causeway.conformance.assessment import evidence_options

    for anchor in (None, ""):
        with pytest.raises(ValueError, match="anchor"):
            evidence_options(anchor, "missing")


def test_anchor() -> None:
    from causeway.conformance.assessment import evidence_options

    evidence_options(None, None)
    evidence_options("held", None)
    evidence_options("held", "public")


def test_automatic() -> None:
    from causeway.conformance.assessment import omission

    for name in ("policy", "evidence"):
        row = omission(name, "desk", frozenset({"controls"}))
        assert row.origin == "automatic" and "--skip" not in row.reason


def test_explicit() -> None:
    from causeway.conformance.assessment import omission

    row = omission("policy", "desk", frozenset({"policy"}))
    assert row.origin == "explicit" and "--skip" in row.reason


def test_invented_state(deployment: Any) -> None:
    spec, proof, options = deployment
    given = replace(proof, parts=proof.parts | {"policy": "invented"})
    with pytest.raises(ProfileViolation, match="policy: unknown state"):
        Platform.build(spec, release=given, **options)


def _condition(closed: dict[str, str]) -> list[str]:
    from causeway.sdk.release import check_release
    from causeway.templates.government.app import build
    from test_platform_start import proof_for

    spec = build()
    with Platform.build(spec) as platform:
        proof = proof_for(spec, platform.registry)
        rows = tuple(
            replace(r, state="not_applicable", reason=closed[r.key.id], origin="explicit")
            if r.key.part == "controls" and r.key.id in closed
            else replace(r, state="pass", reason="fixture", origin="executed")
            if r.key.part == "controls" else r
            for r in proof.results
        )
        proof = replace(proof, not_here=closed, results=rows)
        digest = platform.policy.pack.artifact_digest
        return check_release(proof, spec, platform.code_digest, digest)[1]


def test_missing_condition() -> None:
    assert any("not_here" in issue for issue in _condition({}))
    assert any("not_here" in issue for issue in _condition({"GOV-DP-01": "unrelated"}))


def test_supported_condition() -> None:
    assert not _condition({"GOV-PA-01": "No outside disclosure in this service."})

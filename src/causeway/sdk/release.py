"""What the gate checked for this build."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import __version__, strict
from ..canonical import canonical_json, digest
from ..errors import ConfigurationError
from ..policy.pack import NoPerson
from ..profiles.controls import Coverage
from ..registry.capability import CapabilityRegistry
from ..registry.code import CodeDigest
from ..stores import MemoryStore
from .app import AppSpec

if TYPE_CHECKING:
    from ..conformance.assessment import CheckKey, Result


@dataclass(frozen=True, slots=True)
class ReleaseProof:
    """The build, checks, exceptions and time of a release decision."""

    app: str
    version: str
    profile: str
    code: CodeDigest
    policy_digest: str
    parts: Mapping[str, str]
    not_here: Mapping[str, str]
    adapters: str
    waivers: tuple[str, ...]
    lint_comments: tuple[str, ...]
    made_at: datetime
    causeway_version: str
    expected: frozenset[CheckKey]
    results: tuple[Result, ...]


REMAKE = (
    "run `causeway gate --app ... --proof release.json` on this build "
    "and pass release='release.json'"
)


def _strings(raw: Any, path: str) -> dict[str, str]:
    # A file name can have spaces, unlike a policy id.
    if not isinstance(raw, Mapping):
        strict.fail(path, "expected an object")
    return {strict.text(k, path): strict.text(v, path) for k, v in raw.items()}


def _code(raw: Any, path: str) -> CodeDigest:
    with strict.StrictObject(raw, path) as obj:
        return CodeDigest(
            obj.need("declarations", strict.text),
            obj.need("files", _strings),
            obj.need("packages", _strings),
            obj.need("python", strict.text),
            obj.need("all", strict.text),
        )


def _key(raw: Any, path: str) -> CheckKey:
    from ..conformance.assessment import CheckKey

    with strict.StrictObject(raw, path) as obj:
        return CheckKey(
            obj.need("part", strict.text), obj.need("id", strict.text),
            obj.need("subject", strict.text), obj.need("case_id", strict.optional_text),
        )


def _result(raw: Any, path: str) -> Result:
    from ..conformance.assessment import Result

    with strict.StrictObject(raw, path) as obj:
        return Result(
            obj.need("key", _key), obj.need("state", strict.text),
            obj.need("reason", strict.text), obj.need("origin", strict.text),
            obj.need("facts", strict.optional(strict.set_of(strict.text, allow_empty=True))),
            obj.need("evidence", strict.list_of(strict.text, allow_empty=True)),
            obj.need("scope", strict.optional_text),
        )


def waiver_id(rule: str, path: str, line: int, reason: str, build: str) -> str:
    return f"waiver:{rule}:{path}:{line}:{digest(reason)}:{build}"


def valid_waivers(entries: tuple[str, ...], build: str) -> bool:
    from ..lint.catalogue import RULES

    if len(set(entries)) != len(entries):
        return False
    for entry in entries:
        match = re.fullmatch(
            r"waiver:(CWL[12][0-9]{2}):(.+):[1-9][0-9]*:sha256:[0-9a-f]{64}:" + re.escape(build),
            entry,
        )
        if not match or match[1] not in RULES:
            return False
        file = Path(match[2])
        if file.is_absolute() or ".." in file.parts or file.as_posix() != match[2] or not file.name:
            return False
    return True


def read_proof(source: ReleaseProof | str | Path) -> ReleaseProof:
    """Use the same checks on a file and on a proof handed in directly."""
    if isinstance(source, ReleaseProof):
        raw = strict.parse_json(canonical_json(source), "release")
    else:
        raw = strict.read_json(Path(source))
    with strict.StrictObject(raw, "release") as obj:
        proof = ReleaseProof(
            app=obj.need("app", strict.text),
            version=obj.need("version", strict.text),
            profile=obj.need("profile", strict.text),
            code=obj.need("code", _code),
            policy_digest=obj.need("policy_digest", strict.text),
            parts=obj.need("parts", strict.map_of(strict.text)),
            not_here=obj.need("not_here", strict.map_of(strict.text)),
            adapters=obj.need("adapters", strict.text),
            waivers=obj.need("waivers", strict.list_of(strict.text, allow_empty=True)),
            lint_comments=obj.need("lint_comments", strict.list_of(strict.text, allow_empty=True)),
            made_at=obj.need("made_at", strict.moment),
            causeway_version=obj.need("causeway_version", strict.text),
            expected=obj.need("expected", strict.set_of(_key)),
            results=obj.need("results", strict.list_of(_result)),
        )
    validate_parts(proof)
    return proof


PARTS = ("lint", "conformance", "controls", "policy", "evidence", "adapters")


def waivers(spec: AppSpec) -> list[NoPerson]:
    return [w for pack in (spec.profile.guardrails, *spec.domain_packs) for w in pack.no_person]


def validate_parts(proof: ReleaseProof) -> None:
    """Check every summary against the observations before a caller uses it."""
    parts = proof.parts
    if proof.adapters != parts.get("adapters", "skipped"):
        raise ValueError("adapters: summary disagrees with the gate parts")
    if extra := parts.keys() - PARTS:
        raise ValueError(f"parts: unknown checks {sorted(extra)}")
    if missing := set(PARTS) - parts.keys():
        raise ValueError(f"parts: missing checks {sorted(missing)}")
    from ..conformance import assessment

    for name, state in parts.items():
        if state not in assessment.STATES:
            raise ValueError(f"{name}: unknown state {state!r}")
    from ..conformance.assessment import CheckKey, assess
    from ..conformance.catalogue import APP_CHECK, WIRING_CHECK

    required = frozenset(
        k for k in proof.expected if (
            (k.part == "release" and k.id in {"lint", "conformance"})
            or k.part == "tests"
            or (k.part == "conformance" and k.id in {APP_CHECK, WIRING_CHECK})
            or (k.part == "controls" and k.id not in proof.not_here)
            or (k.part == "store" and k.id != "CW-STO-08")
            or (k.part == "adapters" and k.id == "CW-ADP-01")
        )
    )
    report = assess(proof.expected, proof.results, required=required)
    if not report.ok:
        raise ValueError(f"results: {report.reason}: repeat the gate")
    by_key = {r.key: r for r in report.results}
    for part in PARTS:
        row = by_key.get(CheckKey("release", part, proof.app))
        if row is None or parts[part] != row.state:
            raise ValueError(f"{part}: missing or contradictory result: repeat the gate")
        if row.state == "not_applicable" and row.origin == "executed":
            raise ValueError(f"{part}: missing omission reason: repeat the gate")
    lint = by_key[CheckKey("release", "lint", proof.app)]
    if lint.evidence != proof.lint_comments:
        raise ValueError("lint: waiver identities disagree: repeat the gate")
    if not valid_waivers(proof.lint_comments, proof.code.all):
        raise ValueError("lint: invalid waiver identity: repeat the gate")
    for row in report.results:
        if (row.key.part == "store" and row.key.id == "CW-STO-08"
                and row.state != "pass" and row.scope != "one connection"):
            raise ValueError("store: missing restart check: run the full contract")
        if row.key.part == "controls":
            reason = proof.not_here.get(row.key.id)
            if (reason is None) != (row.state == "pass") or (reason and reason != row.reason):
                raise ValueError("not_here: control disagrees with its reason: repeat the gate")


def _builtins(spec: AppSpec) -> set[str]:
    from ..conformance.runner import _allowed
    from .speech import Statements

    if not any(name.startswith("say.") for pack in spec.domain_packs
               for rule in pack.rules for name in rule.capabilities):
        return set()
    registry = CapabilityRegistry(spec.capabilities)
    with MemoryStore() as store:
        Statements(spec, registry=registry, store=store)
        return {c.id for c in _allowed(spec, registry.all())} - {c.id for c in spec.capabilities}


def fact_cases(keys: set[CheckKey]) -> tuple[str, ...]:
    """Each provider request gets its own ordinal within the fact."""
    return tuple(canonical_json(k) for k in sorted(keys) if k.id == "CW-ADP-02")


def adapter_inventory(spec: AppSpec, actual: set[CheckKey]) -> str:
    """All samples need their own checks. Each fact can have several distinct requests."""
    from ..conformance.adapters import adapter_plan

    required = adapter_plan(spec)
    if not required <= actual:
        return f"adapters: missing results for {sorted(required - actual)}"
    if actual - required:
        return f"adapters: unexpected results for {sorted(actual - required)}"
    return ""


def inventory(spec: AppSpec) -> set[CheckKey]:
    """Use the declared samples and registered scopes, independent of the proof file."""
    from ..conformance.assessment import CheckKey
    from ..conformance.attacks import ATTACKS
    from ..conformance.catalogue import APP_CHECK, WIRING_CHECK
    from ..conformance.runner import _cases, _is_prohibited

    keys = {CheckKey("release", part, spec.name) for part in PARTS}
    keys.update(CheckKey("controls", c.id, spec.name) for c in spec.profile.controls
                if c.coverage is Coverage.ENFORCED)
    keys.update(CheckKey("tests", name, spec.name) for c in spec.profile.controls
                if c.coverage is Coverage.ENFORCED for name in c.checks
                if not name.startswith("CW-"))
    keys.add(CheckKey("conformance", WIRING_CHECK, "*"))
    keys.update(CheckKey("conformance", APP_CHECK, name) for name in _builtins(spec))
    for number, case in enumerate(_cases(spec)):
        place = case.capability.id
        keys.add(CheckKey("conformance", APP_CHECK, place, str(number)))
        keys.update(CheckKey("conformance", name, place, str(number))
                    for name, entries in ATTACKS.items()
                    if any(scope == "capability" for scope, _ in entries))
    for name, entries in ATTACKS.items():
        for scope, _ in entries:
            if scope == "app":
                keys.add(CheckKey("conformance", name, "*"))
            if scope == "prohibited":
                keys.update(CheckKey("conformance", name, cap.id) for cap in spec.capabilities
                            if _is_prohibited(spec, cap))
    return keys


def _review(proof: ReleaseProof, spec: AppSpec) -> str:
    from ..conformance.assessment import CheckKey
    from ..conformance.stores import REQUIRED

    wanted = inventory(spec)
    decisions = {r.key.id: r for r in proof.results if r.key.part == "release"}
    recorded = decisions["adapters"]
    adapters = {key for key in proof.expected if key.part == "adapters"}
    if bool(adapters) != (proof.adapters == "pass"):
        return "adapters: results disagree with the gate"
    if adapters and (problem := adapter_inventory(spec, adapters)):
        return problem
    if recorded.evidence != fact_cases(adapters):
        return "adapters: fact cases disagree with the gate"
    scope = decisions["conformance"]
    if scope.scope == "app" and scope.evidence:
        return "store: unexpected opener for an app-only review"
    if scope.scope != "app":
        if scope.scope not in {"durable", "one connection"} or len(scope.evidence) != 2:
            return "store: missing opener or scope"
        _, kind = scope.evidence
        for row in proof.results:
            if row.key.part != "store":
                continue
            if row.key.id == "contract":
                if row.reason != kind:
                    return "store: the contract is for another store"
            elif row.scope != scope.scope:
                return "store: the contract tests a different scope"
        wanted.add(CheckKey("store", "contract", spec.name))
        wanted.update(CheckKey("store", check, kind) for check in REQUIRED)
    if proof.expected != wanted | adapters:
        return "results: missing or unexpected checks for this application"
    from ..conformance import assessment

    planned = assessment.apply_plan(proof.results, assessment.obligations(spec))
    checked = assessment.assess(proof.expected, planned)
    if not checked.ok:
        return checked.reason
    if adapters:
        observed = tuple(r for r in proof.results if r.key.part == "adapters")
        review = assessment.adapter_review(spec, frozenset(adapters), observed)
        if not review.ok:
            return review.reason
    tests = {r.key.id: r.state for r in proof.results if r.key.part == "tests"}
    claims = assessment.claim_results(spec, proof.results, tests, proof.not_here)
    recorded_claims = {r.key.id: r.state for r in proof.results if r.key.part == "controls"}
    for claim in claims:
        if recorded_claims.get(claim.key.id) != claim.state:
            return f"controls: {claim.key.id} lacks evidence: {claim.reason}"
    control = assessment.controls_review(claims + assessment.test_results(spec.name, tests))
    if decisions["controls"].state != control.state or decisions["controls"].origin == "explicit":
        return f"controls: summary disagrees with profile: {control.reason}"
    return ""


def check_release(
    source: ReleaseProof | str | Path | None,
    spec: AppSpec,
    code: CodeDigest,
    policy_digest: str,
) -> tuple[ReleaseProof | None, list[str]]:
    """Keep proof problems with all the other reasons a deployment cannot start."""
    if source is None:
        return None, []
    try:
        proof = read_proof(source)
    except (ConfigurationError, TypeError, ValueError) as exc:
        return None, [f"release: {exc}: {REMAKE}"]
    return proof, _proof_problems(proof, spec, code, policy_digest)


def _proof_problems(
    proof: ReleaseProof, spec: AppSpec, code: CodeDigest, policy_digest: str
) -> list[str]:
    """An open condition must leave controls short of pass, even on a green gate."""
    from ..conformance.assessment import exceptions_for

    problems: list[str] = []
    for name, recorded, expected in (
        ("app", proof.app, spec.name),
        ("version", proof.version, spec.version),
        ("profile", proof.profile, f"{spec.profile.id}@{spec.profile.version}"),
        ("policy", proof.policy_digest, policy_digest),
        ("Causeway version", proof.causeway_version, __version__),
        ("declarations", proof.code.declarations, code.declarations),
        ("Python", proof.code.python, code.python),
    ):
        if recorded != expected:
            problems.append(f"the proof is for another {name}")
    for part, given, actual in (
        ("files", proof.code.files, code.files),
        ("packages", proof.code.packages, code.packages),
    ):
        changed = {name for name in actual if given.get(name) != actual[name]}
        if part == "files":
            changed.update(given.keys() - actual.keys())
        if changed:
            first = ", ".join(sorted(changed)[:5])
            problems.append(f"the proof is for other {part} than these: {first}")
    if proof.code.packages == code.packages and proof.code.all != code.all:
        problems.append("the proof is for another build")
    if issue := _review(proof, spec):
        problems.append(issue)
    if difference := proof.not_here.keys() ^ exceptions_for(spec).keys():
        problems.append(f"not_here: inconsistent controls {sorted(difference)}: "
                        "remove unsupported exceptions")
    ids = [w.id for w in waivers(spec)]
    if sorted(proof.waivers) != sorted(ids) or len(set(proof.waivers)) != len(ids):
        problems.append("waivers differ from this policy")
    return [f"release: {problem}: {REMAKE}" for problem in problems]

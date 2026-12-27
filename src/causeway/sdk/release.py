"""What the gate checked for this build."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import __version__
from ..canonical import canonical_json
from ..errors import ConfigurationError
from ..policy import strict
from ..registry.code import CodeDigest
from .app import AppSpec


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


def _made_at(raw: Any, path: str) -> datetime:
    try:
        moment = datetime.fromisoformat(strict.text(raw, path))
    except ValueError:
        strict.fail(path, "expected a time with a time zone")
    if moment.tzinfo is None:
        strict.fail(path, "expected a time with a time zone")
    return moment


def read_proof(source: ReleaseProof | str | Path) -> ReleaseProof:
    """Use the same checks on a file and on a proof handed in directly."""
    if isinstance(source, ReleaseProof):
        raw = strict.parse_json(canonical_json(source), "release")
    else:
        raw = strict.read_json(Path(source))
    with strict.StrictObject(raw, "release") as obj:
        return ReleaseProof(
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
            made_at=obj.need("made_at", _made_at),
            causeway_version=obj.need("causeway_version", strict.text),
        )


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
    for part in sorted({"lint", "conformance", "controls"} | proof.parts.keys()):
        state = proof.parts.get(part, "missing")
        if state == "skipped" and part in {"policy", "evidence", "adapters"}:
            continue
        if state != "pass":
            problems.append(f"{part} is {state}")
    if proof.adapters not in {"pass", "skipped"}:
        problems.append(f"adapters is {proof.adapters}")
    return [f"release: {problem}: {REMAKE}" for problem in problems]

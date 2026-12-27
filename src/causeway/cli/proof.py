"""What the gate can tell a reviewer, and what a production start reads back."""

from __future__ import annotations

import ast
import json
from collections.abc import Iterable
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from string import Formatter
from tempfile import NamedTemporaryFile

from .. import __version__
from ..adapters.tools import export_tools
from ..canonical import canonical_json
from ..contracts.risk import Touches
from ..knowledge.retrieval import SHARED
from ..lint import LintReport
from ..policy.pack import NoPerson, compose
from ..registry.capability import ArgumentType, Capability
from ..sdk.app import MANY, AppSpec
from ..sdk.platform import Platform
from ..sdk.release import ReleaseProof
from .loading import CannotRun
from .reading import StoreToCheck


def exceptions(given: list[str]) -> dict[str, str]:
    result = {}
    for line in given:
        name, _, why = line.partition("=")
        if not name.strip() or not why.strip() or name in result:
            raise CannotRun("--not-here: missing or repeated condition: write ID=WHY once per id")
        result[name] = why.strip()
    return result


def comments(report: LintReport) -> tuple[str, ...]:
    return tuple(f"{w.rule} {w.path}:{w.line}: {w.reason}" for w in report.waivers)


def waivers(spec: AppSpec) -> list[NoPerson]:
    return [w for pack in (spec.profile.guardrails, *spec.domain_packs) for w in pack.no_person]


def _largest(spec: AppSpec, cap: Capability, currency: str | None, unit: str | None) -> str:
    bound = cap.bindings
    name = unit or bound.amount
    amounts = []
    for sample in spec.samples:
        if sample.capability != cap.id or not name:
            continue
        values = sample.arguments
        code = values.get(bound.currency) if bound.currency else bound.fixed_currency
        if currency and code != currency:
            continue
        if name in values:
            amounts.append(Decimal(str(values[name])))
    return f"{max(amounts):,}" if amounts else "unknown"


def _runs(paths: Iterable[str]) -> Iterable[str]:
    """A reviewer can see the expression even where only the running app knows its value."""
    for path in paths:
        if not path.endswith(".py"):
            continue
        try:
            module = ast.parse(Path(path).read_bytes())
        except (SyntaxError, OSError):
            yield f"run scope unknown in {path}"
            continue
        for node in ast.walk(module):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr == "begin":
                fields = {kw.arg: ast.unparse(kw.value) for kw in node.keywords}
                yield (f"run {path}:{node.lineno} "
                       f"capabilities={fields.get('capabilities', 'unknown')}"
                       f" subject={fields.get('subject', 'unknown')}")


def _open_outputs(caps: Iterable[Capability]) -> Iterable[str]:
    def personal_read(cap: Capability) -> bool:
        return not cap.risk_tier.has_side_effect and bool(cap.bindings.subject)

    for cap in sorted(caps, key=lambda c: (not personal_read(c), c.id)):
        subject = "of one person" if cap.bindings.subject else "with no subject bound"
        if cap.risk_tier.has_side_effect:
            effect = ", ".join(sorted(cap.touches))
            who = f"one person via {cap.bindings.subject}" if cap.bindings.subject else "no subject"
            about = f"touches {effect}, {who}"
        else:
            about = f"reads a record {subject}"
        for output in cap.outputs:
            if output.label is None:
                yield f"OPEN {cap.id}.{output.name} ({about})"


def declarations(platform: Platform, sources: list[str]) -> Iterable[str]:
    spec = platform.spec
    yield f"daily runs={spec.daily.runs} model_tokens={spec.daily.model_tokens}"
    if spec.tenants is MANY:
        yield "tenants=MANY"
    for chunk in spec.knowledge:
        if chunk.tenant == SHARED:
            yield f"SHARED document {chunk.id}"
    prompts = {path.resolve() for path in spec.prompts}
    for index, root in enumerate(spec.code_roots):
        for path in sorted(root.rglob("*")):
            if (path.suffix.lower() in {".md", ".txt", ".j2", ".jinja", ".prompt"}
                    and path.is_file() and path.resolve() not in prompts):
                yield (f"root-{index}/{path.relative_to(root)} outside the build: "
                       "list it in prompts if it gives instructions")
    yield from _runs(sources)
    caps = platform.registry.all()
    for name in sorted(spec.retired):
        yield f"retired {name}"
    yield from _open_outputs(caps)
    for cap in caps:
        yield f"{', '.join(sorted(cap.touches))}: {cap.id}"
        for old in cap.formerly:
            yield f"{cap.id} formerly={old}"
        if cap.approval and cap.approval.named_may_decide:
            yield f"named_may_decide=True {cap.id}"
        for name in sorted(cap.approval.decider_arguments if cap.approval else ()):
            yield f"decider argument {cap.id} {name}"
        if cap.unchecked_resource:
            yield f"unchecked resource {cap.id} {cap.bindings.resource}"
        if cap.compensation_capability:
            undo = platform.registry.get(cap.compensation_capability)
            target = undo.bindings.undo_argument
            if not target:
                yield (f"undo {cap.id}: two at a time cannot be told apart: "
                       "return an id and bind it on the undo")
            elif (not cap.bindings.items and target != cap.bindings.resource
                  and target not in {o.name for o in cap.outputs}):
                yield (f"undo {cap.id}: {undo.id} uses {target} but no such output is declared: "
                       f"return {target} as external_ref or bind the same resource")
        for limit in cap.limits:
            amount = f"{limit.max_amount:,}" if limit.max_amount is not None else "None"
            total = (f"max_total={limit.max_total} of={limit.of}" if limit.of
                     else f"amount={amount} currency={limit.currency or 'all'}")
            largest = _largest(spec, cap, limit.currency, limit.of)
            yield (f"{cap.id} {limit.scope.name} {limit.window} {total} "
                   f"count={limit.max_count} largest sample={largest}")
        if cap.stays_inside:
            yield f"INSIDE {cap.id}"
        for destination in sorted(cap.destinations or ()):
            yield f"{cap.class_for(destination).name} destination {cap.id} {destination}"
        for arg in cap.arguments:
            if (Touches.NOTHING not in cap.touches and not cap.compiled and cap.unbound(arg)
                    and arg.text is None and arg.type in (ArgumentType.STRING,
                                                         ArgumentType.STRING_LIST,
                                                         ArgumentType.ENUM)
                    and arg.name not in (cap.bindings.fields, cap.bindings.currency)):
                yield f"unbound id {cap.id} {arg.name}"
            if arg.holds_address:
                yield f"holds_address=True {cap.id} {arg.name}"
    for tool in export_tools(caps):
        yield f"tool {tool.capability} {tool.description} {json.dumps(tool.schema, sort_keys=True)}"
    for words in spec.statements:
        yield f"say.{words.id} {words.text}"
        if words.about is None:
            continue
        source = platform.registry.get(words.about)
        outputs = {out.name: out.label for out in source.outputs}
        for _, field, _, _ in Formatter().parse(words.text):
            if not field:
                continue
            slot = f"slot say.{words.id} {source.id}.{field}"
            yield f"{slot} {words.slots.get(field, '')}"
            if field in words.slots and outputs[field]:
                yield f"outside text: {slot} (label {outputs[field]})"
            if any(arg.text is not None for arg in source.arguments):
                yield f"outside text: {slot} (reads free text)"
    for item in waivers(spec):
        yield f"waiver {item.id} {item.capability} {item.owner} until {item.until}: {item.reason}"


def waiting(path: str, platform: Platform) -> int:
    with closing(StoreToCheck(Path(path))) as store:
        return store.other_builds(platform.code_digest.all)


def retire(path: Path) -> str:
    """Keep the old file safe even if the caller named the wrong path."""
    if not path.is_symlink() and not path.exists():
        return ""
    if not path.is_symlink() and not path.is_file():
        raise CannotRun(f"{path}: not a proof file: choose a regular file for --proof")
    with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.old-", delete=False) as old:
        backup = Path(old.name)
    try:
        path.replace(backup)
    except OSError:
        backup.unlink(missing_ok=True)
        raise
    return f"moved previous proof from {path} to {backup}"


def write(
    path: str, platform: Platform, states: dict[str, str], closed: dict[str, str],
    lint_comments: tuple[str, ...],
) -> None:
    spec = platform.spec
    pack = compose(spec.profile.guardrails, *spec.domain_packs)
    proof = ReleaseProof(
        spec.name, spec.version, f"{spec.profile.id}@{spec.profile.version}",
        platform.code_digest, pack.artifact_digest, states, closed,
        states.get("adapters", "skipped"), tuple(w.id for w in waivers(spec)), lint_comments,
        datetime.now(UTC), __version__,
    )
    target = Path(path)
    with NamedTemporaryFile(dir=target.parent, mode="w", encoding="utf-8", delete=False) as out:
        temporary = Path(out.name)
        try:
            out.write(canonical_json(proof) + "\n")
            out.close()
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)

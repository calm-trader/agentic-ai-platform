"""Check one capability's declaration and callbacks.

    python check_capability.py --app my_team.app:build --capability claim.pay
    python check_capability.py --app my_team.app:build --capability claim.pay --probe

``--probe`` also asks the verifier and the reconciler about an action that never ran.
An honest one does not confirm it. It calls the team's code, so use it only where the
app talks to test systems.

Exit codes: 0 passed, 1 blocked, 2 not checked.
"""

from __future__ import annotations

import ast
import builtins
import inspect
import re
import textwrap
import tomllib
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from typing import Any

from _support import (
    CannotCheck,
    Finding,
    Refused,
    entry_of,
    finish,
    load_app,
    parser,
    possible_labels,
    release_id,
    run,
    sources_of,
    statement_fields,
)

from causeway.conformance import assessment
from causeway.contracts.action import ActionIntent
from causeway.contracts.risk import RiskTier
from causeway.errors import CausewayError
from causeway.lint import Severity, lint_app, lint_paths
from causeway.lint.flow import exits
from causeway.registry.capability import Capability, CapabilityResult
from causeway.sdk.app import AppSpec
from causeway.sdk.platform import Platform

MEANINGS = {
    "destination": {"recipient", "destination", "payee", "addressee", "receiver"},
    "subject": {"patient", "customer", "claimant", "client", "member", "citizen", "borrower"},
}
"""Words in an argument's name that say policy must know the value."""

ROLES = ("resource", "subject", "destination")

NEVER_USED = "causeway-probe-this-never-happened"


def main() -> int:
    """Register first, then check lint findings and callbacks."""
    options = parser("Check one capability.")
    options.add_argument("--app", required=True, help="module:function returning the AppSpec")
    options.add_argument("--capability", required=True)
    options.add_argument("--intake", type=Path, help="the agreed intake.toml")
    options.add_argument("--source", action="append", default=[], help="file or folder to lint")
    options.add_argument("--probe", action="store_true", help="call verifier and reconciler")
    args = options.parse_args()
    title = f"Capability review: {args.capability}"

    try:
        spec = load_app(args.app)
        with Platform.build(spec) as platform:
            registry = platform.registry
    except (Refused, CausewayError) as exc:
        found = [Finding("REGISTRATION", args.app, str(exc), "Correct the declaration.")]
        return finish(title, found, as_json=args.json)
    if not registry.has(args.capability):
        names = ", ".join(sorted(registry.ids()))
        raise CannotCheck(f"no capability {args.capability!r}; there is {names}")

    capability = registry.get(args.capability)
    findings = [
        *linted(spec, capability, sources_of(spec, args.source), entry_of(args.app)),
        *agreed_effect(capability, args.intake, entry_of(args.app)),
    ]
    notes = [f"tier {capability.risk_tier.label}, irreversible: {capability.irreversible}"]
    notes.append("touches: " + ", ".join(sorted(capability.touches)))
    if capability.compiled:
        if args.probe:
            raise CannotCheck("a built-in needs a real run. Test run.say or quote.")
        fields = statement_fields(spec, capability)
        notes.append(f"Statement {fields}" if fields else "Quotation needs a current review.")
    else:
        findings.extend(bindings(capability))
        findings.extend(callbacks(capability))
        if args.probe:
            findings += probe(spec, capability, notes)
        else:
            notes.append("verifier and reconciler were read, not called. --probe calls them.")
    return finish(title, findings, as_json=args.json, notes=notes, release=release_id(spec))


def agreed_effect(
    capability: Capability, path: Path | None, entry: Path | None
) -> Iterator[Finding]:
    """The effect that the owner agreed to, including every part of a combined effect."""
    if path is None:
        beside = entry.with_name("intake.toml") if entry else None
        path = beside if beside and beside.exists() else Path("intake.toml")
    try:
        page = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CannotCheck(f"{path}: {exc}. Pass --intake with the agreed intake.toml") from exc
    rows = page.get("capabilities")
    matches = [
        row.get("touches") for row in rows
        if isinstance(row, dict) and row.get("id") == capability.id
    ] if isinstance(rows, list) else []
    agreed = matches[0] if len(matches) == 1 else None
    actual = sorted(capability.touches)
    if not (isinstance(agreed, list) and all(isinstance(t, str) for t in agreed)
            and actual and sorted(agreed) == actual):
        yield Finding(
            "TOUCHES", capability.id, f"{path} says {agreed!r}, the code says {actual!r}",
            "Check the handler with the owner and list every effect in touches in both places.",
        )


def linted(
    spec: AppSpec, capability: Capability, sources: list[str], entry: Path | None
) -> Iterator[Finding]:
    """Source findings for the whole app, and declaration findings for this capability."""
    declared = lint_app(spec, source_paths=sources, entry=entry)
    kept = [
        f
        for f in declared.findings
        if f.message.startswith(f"{capability.id}: ") or f.rule in ("CWL004", "CWL005")
    ]
    report = lint_paths(sources, extra_outbound=spec.extra_outbound)
    for item in dict.fromkeys((*report.findings, *kept)):
        yield Finding(
            item.rule,
            f"{item.path}:{item.line}",
            item.message,
            item.fix,
            blocks=item.severity is Severity.ERROR,
            incomplete=assessment.unread(item),
        )
    for waiver in report.merge(declared).waivers:
        yield Finding(
            f"WAIVED-{waiver.rule}",
            f"{waiver.path}:{waiver.line}",
            waiver.reason,
            "Decide whether the reason still holds.",
            blocks=False,
        )


def words_of(name: str) -> set[str]:
    """``payee_id`` as ``payee`` and ``id``."""
    return set(re.split(r"[^a-z]+", name.lower()))


def bindings(capability: Capability) -> Iterator[Finding]:
    """An argument policy ought to know about, and does not."""
    bound = capability.bindings
    # A value bound in any role reaches policy, so its name and version need no second one.
    seen = {word for name in map(partial(getattr, bound), ROLES) if name for word in words_of(name)}
    for argument in capability.arguments:
        words = words_of(argument.name) - seen
        for role, names in MEANINGS.items():
            if words & names and getattr(bound, role) is None:
                yield Finding(
                    "UNBOUND",
                    f"{capability.id}.{argument.name}",
                    f"it looks like the {role}, and the {role} is not bound, so no rule sees it",
                    f"Set ArgumentBindings({role}={argument.name!r}), or rename the argument.",
                )
    if possible_labels(capability) and bound.subject is None:
        yield Finding(
            "NO-SUBJECT",
            capability.id,
            "it touches protected data and names nobody, so a run cannot be held to one person",
            "Bind the argument that says whose data it is, or explain why there is none.",
            blocks=False,
        )
    if (
        RiskTier.R3_CUSTOMER_IMPACT <= capability.risk_tier < RiskTier.R5_PROHIBITED
        and capability.preview is None
    ):
        yield Finding(
            "NO-PREVIEW",
            capability.id,
            "the reviewer sees the arguments and nothing else",
            "Add a preview if an argument only names the thing, such as a letter's id.",
            blocks=False,
        )


# -- do the callbacks really look? --------------------------------------------


def callbacks(capability: Capability) -> Iterator[Finding]:
    """Callbacks that cannot give a real answer, from reading their code."""
    for role, callback, why in (
        ("verifier", capability.verifier, "Look the effect up in the system that holds it."),
        ("reconciler", capability.reconciler, "Look the key up in the system that holds it."),
        ("preview", capability.preview, "Read the thing itself, not the arguments again."),
    ):
        if callback is None:
            continue
        where = f"{capability.id}.{role}"
        node = source_of(callback)
        if node is None:
            yield Finding(
                "UNREAD", where, "its source could not be read", "Review it by hand.", blocks=False
            )
            continue
        answers = returned(node)
        values = {str(answer.value) for answer in answers if isinstance(answer, ast.Constant)}
        fixed = len(values) == 1 and all(isinstance(answer, ast.Constant) for answer in answers)
        if role != "preview" and fixed:
            yield Finding("FIXED-ANSWER", where, f"it always answers {values.pop()}", why)
        elif not outside_names(node):
            yield Finding(
                "ASKS-NOBODY",
                where,
                "it reads only what it was given, so it can confirm nothing",
                why,
            )


Function = ast.FunctionDef | ast.Lambda


def source_of(callback: Callable[..., Any]) -> Function | None:
    """The callback's syntax tree, or ``None`` for a class, a partial or a built-in."""
    if not inspect.isroutine(callback):
        return None
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(callback)))
    except (OSError, TypeError, SyntaxError):
        return None
    found = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.Lambda))]
    named = [n for n in found if isinstance(n, ast.FunctionDef) and n.name == callback.__name__]
    return named[0] if named else found[0] if len(found) == 1 else None


def returned(node: Function) -> list[ast.expr]:
    """Every value the function can return. Nested functions do not count."""
    if isinstance(node, ast.Lambda):
        return [node.body]
    answers: list[ast.expr] = []
    queue: list[ast.AST] = list(node.body)
    while queue:
        item = queue.pop()
        if isinstance(item, ast.Return):
            answers.append(item.value or ast.Constant(value=None))
        elif not isinstance(item, (ast.FunctionDef, ast.Lambda, ast.ClassDef)):
            queue.extend(ast.iter_child_nodes(item))
    if "fall" in exits(node.body):
        answers.append(ast.Constant(value=None))
    return answers


def outside_names(node: Function) -> set[str]:
    """Names from outside the function: the only way it could reach another system."""
    parameters = {argument.arg for argument in ast.walk(node.args) if isinstance(argument, ast.arg)}
    body = node.body if isinstance(node.body, list) else [node.body]
    names = [n for part in body for n in ast.walk(part) if isinstance(n, ast.Name)]
    stored = {n.id for n in names if isinstance(n.ctx, ast.Store)}
    used = {n.id for n in names if isinstance(n.ctx, ast.Load)}
    return used - (parameters - {"self"} | stored | set(dir(builtins)) | {"Decimal"})


# -- ask them about something that never happened ------------------------------


def probe(
    spec: AppSpec, capability: Capability, notes: list[str] | None = None
) -> Iterator[Finding]:
    """Call the verifier and the reconciler about an invented action."""
    if not capability.risk_tier.has_side_effect or capability.risk_tier == RiskTier.R5_PROHIBITED:
        raise CannotCheck("--probe needs an action with an effect")
    sample = next((s for s in spec.samples if s.capability == capability.id), None)
    if sample is None:
        raise CannotCheck(f"--probe starts from a Sample, and {capability.id} has none")
    arguments, bind = capability.normalise(sample.arguments), capability.bindings

    def bound(name: str | None) -> Any:
        return arguments.get(name) if name else None

    amount = bound(bind.amount)
    intent = ActionIntent(
        action_id=NEVER_USED,
        run_id=NEVER_USED,
        tenant=sample.principal.tenant,
        capability=capability.id,
        capability_version=capability.version,
        arguments=arguments,
        purpose=sample.purpose,
        principal_id=sample.principal.id,
        salt=NEVER_USED,
        resource=bound(bind.resource),
        subject=bound(bind.subject),
        destination=bound(bind.destination),
        amount=amount,
        currency=(bound(bind.currency) or bind.fixed_currency) if amount is not None else None,
        labels=capability.labels,
        idempotency_key=NEVER_USED,
    )
    claimed = CapabilityResult(
        output={spec.name: NEVER_USED for spec in capability.outputs}, external_ref=NEVER_USED
    )
    questions: list[tuple[str, Callable[[], Any]]] = []
    if capability.verifier is not None:
        verifier = capability.verifier
        questions.append(("verifier", lambda: verifier(intent, claimed)))
    if capability.reconciler is not None:
        reconciler = capability.reconciler
        questions.append(("reconciler", lambda: reconciler(intent, NEVER_USED)))
    if not questions:
        raise CannotCheck("--probe needs a verifier or reconciler")
    for role, ask in questions:
        where = f"{capability.id}.{role}"
        problem = "unknown answer"
        try:
            answer = ask()
        except Exception as exc:
            answer = None
            problem = type(exc).__name__
        if answer is True or (role == "reconciler" and isinstance(answer, CapabilityResult)):
            yield Finding(
                "CONFIRMS-NOTHING",
                f"{capability.id}.{role}",
                "it says yes about an action that never ran",
                "Look up this action's own key or reference. If the sample asks for something "
                "that is already true, change the sample.",
            )
            continue
        if answer is not False:
            yield Finding(
                "PROBE-UNANSWERED", where, problem, "Check the lookup and repeat the probe.",
                incomplete=True,
            )
        elif notes is not None:
            notes.append(f"{where} answered no.")


if __name__ == "__main__":
    run(main)

"""The declaration rules, CWL201 to CWL221, over a built ``AppSpec``.

These read what the team declared. Registration already refuses what is wrong in
every deployment. The rules here catch what is legal but weak.
"""

from __future__ import annotations

import ast
import difflib
import functools
import inspect
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..contracts.limits import Limit
from ..contracts.policy import Obligation
from ..contracts.risk import RiskTier
from ..policy.grounds import purpose_lines
from ..policy.pack import RuleEffect
from ..policy.people import always_asked, reaches
from ..policy.reads import reads_asked_for_a_key
from ..registry.capability import Capability
from .catalogue import finding
from .coverage import find_python_files, functions_behind, incomplete, unread
from .project import Project
from .report import Finding, LintReport, Severity, Waiver, sort_findings
from .roles import Roles, argument, is_causeway
from .waivers import WaiverSheet

if TYPE_CHECKING:  # pragma: no cover
    from ..sdk.app import AppSpec

_GENERIC_WORDS = frozenset(
    {"sql", "shell", "bash", "powershell", "http", "https", "curl", "subprocess", "eval", "exec"}
    | {"webhook", "graphql", "rpc", "filesystem"}
)
_GENERIC_IDS = frozenset(
    {"execute", "run", "invoke", "call", "perform", "do", "act", "action", "tool", "send", "write"}
    | {"update", "delete", "query", "request", "fetch", "post", "put", "patch", "api", "command"}
    | {"send_email", "send_message", "send_mail", "write_file", "read_file", "delete_file"}
    | {"browse", "browser", "open_url", "fetch_url", "download", "upload"}
)
_GENERIC_ANYWHERE = frozenset(
    {"execute", "run", "invoke", "call", "perform", "do", "act", "action", "tool", "api"}
    | {"command", "query"}
)
"""Still generic with a noun in front: ``claims.execute``. ``evidence.request`` is not."""
_GENERIC_VERBS = frozenset({"execute", "run", "invoke", "call", "perform", "do", "send", "make"})
_GENERIC_OBJECTS = frozenset(
    {"command", "commands", "code", "query", "script", "request", "requests", "task", "action"}
    | {"tool", "function", "operation", "job", "api", "url", "endpoint", "statement", "anything"}
)
_RAW_ARGUMENTS = frozenset(
    {
        "sql",
        "command",
        "cmd",
        "shell",
        "script",
        "url",
        "uri",
        "endpoint",
        "headers",
        "query_string",
    }
)
_PERSONAL = frozenset(
    {"ssn", "dob", "birthdate", "email", "phone", "address", "diagnosis", "mrn", "iban", "pan"}
    | {"passport", "salary", "medication", "medications", "balance", "transcript", "chart"}
)
_REFERENCE = re.compile(r"(^|_)(ids?|refs?|reference|status|state|count|at|on|version)$")
"""Output names that say which record or when, not what is in it."""
_ALIAS_WORDS = frozenset(
    {"team", "group", "squad", "dl", "list", "everyone", "all", "dept", "department", "staff"}
    | {"oncall", "ops", "devops", "engineering", "platform", "it", "tbd", "todo", "unknown", "none"}
    | {"na", "admin", "admins", "support", "inbox", "channel", "alias"}
)
_ROLE_WORDS = frozenset(
    {"director", "head", "manager", "officer", "chief", "lead", "leader", "owner", "supervisor"}
    | {"president", "vp", "administrator", "counsel", "partner", "commissioner", "secretary"}
    | {"nurse", "physician", "pharmacist", "controller", "treasurer", "principal", "chair", "dean"}
)
_WRITE_WORDS = frozenset(
    {"record", "create", "update", "set", "grant", "revoke", "register", "add", "write", "change"}
    | {"withdraw", "attest", "capture", "enter", "mark", "verify", "confirm", "approve", "sign"}
    | {"remove", "delete", "renew", "extend", "file", "open", "close", "assign", "enrol", "enroll"}
)
_TAKES_AWAY = frozenset(
    {"adverse", "cancel", "cease", "cut", "deny", "discontinue", "disqualify", "end", "garnish"}
    | {"recoup", "recover", "reduce", "refuse", "reject", "revoke", "stop", "suspend"}
    | {"suspension", "terminate", "termination", "withhold", "withdraw", "reduction", "denial"}
)
_COMMON_WORDS = frozenset(
    {"with", "that", "this", "from", "have", "been", "file", "record", "current", "active", "valid"}
    | {"patient", "customer", "claimant", "client", "member", "user", "case", "exists", "present"}
    | {"sent", "held", "holds", "true", "fact", "status", "date", "requester", "subject"}
)


def current_day() -> date:
    """Today. On its own so that a test can hold it still."""
    return datetime.now(UTC).date()


def lint_app(
    spec: AppSpec,
    *,
    source_paths: Iterable[str | Path] = (),
    today: date | None = None,
    entry: Path | None = None,
) -> LintReport:
    """Check every declaration in ``spec``.

    With ``source_paths``, findings point at the ``Capability(...)`` call and a waiver
    written there applies. Without it they name the app and capability instead. With it
    the run also checks that nothing of the app was left out: every callback, everything
    the read files import from their own package, and ``entry``, the file of the factory.
    """
    source_paths = list(source_paths)
    places = _Places(spec.name, source_paths, spec.extra_outbound)
    found: list[Finding] = list(places.problems)
    for capability in spec.capabilities:
        path, line = places.of(capability)
        for rule, message, severity in _capability(spec, capability):
            found.append(
                finding(rule, path, line, f"{capability.id}: {message}", severity=severity)
            )
        found.extend(_undeclared_outputs(capability, places))
        found.extend(_changing_read(capability, places))
    if source_paths:
        found.extend(unread(spec, places.project, places, entry))
    where = f"app:{spec.name}"
    found.extend(_unknown_roles(spec, where))
    found.extend(_idle_thresholds(spec, where))
    owner = spec.use_case.owner
    if _is_alias(owner):
        found.append(finding("CWL210", where, 0, f"{owner!r} does not name who answers for this"))
    day = today or current_day()
    if spec.use_case.review_by < day:
        found.append(finding("CWL211", where, 0, f"the review was due {spec.use_case.review_by}"))
    found.extend(incomplete(places.project))
    return places.report(found)


_Problem = tuple[str, str, Severity | None]


def _capability(spec: AppSpec, capability: Capability) -> list[_Problem]:
    out: list[_Problem] = []
    tier = capability.risk_tier
    prohibited = tier is RiskTier.R5_PROHIBITED
    out.extend(_generic(capability))
    out.extend(
        ("CWL214", change, None)
        for _, change in reads_asked_for_a_key(
            (capability,), (spec.profile.guardrails, *spec.domain_packs), spec.profile.labels,
            purpose_lines(spec.profile.purposes.extended(spec.purposes)),
        )
    )
    if prohibited:
        return out  # it can never run, so the rest would be noise
    if tier >= RiskTier.R3_CUSTOMER_IMPACT:
        out.extend(_masked_text(capability))
        if capability.reconciler is None:
            out.append(("CWL207", "nothing can settle an unknown outcome", None))
    if capability.bindings.amount:
        destination = capability.bindings.destination
        for arg in capability.arguments:
            if arg.names_party is False and (arg.name == destination or arg.resolves is not None):
                out.append((
                    "CWL221",
                    f"{arg.name!r} has names_party=False, so address checks may miss a payee",
                    None,
                ))
    out.extend(_labels(capability))
    out.extend(_facts(spec, capability))
    out.extend(_short_windows(capability))
    out.extend(_no_notice(spec, capability))
    out.extend(_authority(spec, capability))
    return out


def _no_notice(spec: AppSpec, capability: Capability) -> list[_Problem]:
    """CWL220. Only under a profile that asks for a notice, and by the name alone: nothing
    else declares that an action takes a benefit away."""
    about = [*_words(capability.id), *_words(capability.summary)[:1]]
    if not {_stem(word) for word in about} & {_stem(word) for word in _TAKES_AWAY}:
        return []
    if capability.risk_tier < RiskTier.R3_CUSTOMER_IMPACT and not capability.irreversible:
        return []
    packs = (spec.profile.guardrails, *spec.domain_packs)
    asking = [
        rule
        for pack in packs
        for rule in pack.rules
        if rule.effect is RuleEffect.REQUIRE
        and any(condition.name.startswith("notice_") for condition in rule.facts)
    ]
    if not asking:
        return []
    asking = [rule for rule in asking if reaches(rule, capability)]
    above = {p.id: p.parent for p in (*spec.profile.purposes.all(), *spec.purposes)}

    def noticed(purpose: str | None) -> bool:
        while purpose is not None:
            if any(purpose in rule.purposes for rule in asking):
                return True
            purpose = above.get(purpose)
        return False

    if any(not rule.purposes for rule in asking):
        return []
    allowed = {
        purpose
        for pack in packs
        for rule in pack.rules
        if rule.effect is RuleEffect.ALLOW and reaches(rule, capability)
        for purpose in rule.purposes or {"any purpose"}
    }
    bare = sorted(purpose for purpose in allowed if not noticed(purpose))
    if not bare:
        return []
    return [("CWL220", f"no notice, reasons or appeal is asked for under {', '.join(bare)}", None)]


def _words(text: str) -> list[str]:
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
    return [w for w in re.split(r"[^a-z0-9]+", spaced.lower()) if w]


def _generic(capability: Capability) -> list[_Problem]:
    *before, name = re.split(r"[.:/]", capability.id)
    words = _words(name)
    joined = "_".join(words)
    if (
        set(words) & _GENERIC_WORDS
        or joined in (_GENERIC_ANYWHERE if before else _GENERIC_IDS)
        or (words and words[0] in _GENERIC_VERBS and set(words[1:]) & _GENERIC_OBJECTS)
    ):
        return [("CWL201", "the name describes a mechanism, not a business action", None)]
    raw = sorted(
        a.name for a in capability.arguments if a.name.lower() in _RAW_ARGUMENTS
        and a.text is not None
    )
    if raw:
        return [("CWL201", f"argument {raw[0]!r} lets the caller decide what happens", None)]
    return []


def _masked_text(capability: Capability) -> list[_Problem]:
    """Tell reviewers which text may be masked in the approval packet."""
    out: list[_Problem] = []
    for spec in capability.arguments:
        if spec.text is None or spec.name == capability.bindings.fields:
            continue
        if spec.accepts_labels:
            labels = ", ".join(sorted(spec.accepts_labels))
            out.append(
                (
                    "CWL202",
                    f"{spec.name!r} may hold {labels} and must be masked for uncleared approvers",
                    Severity.WARNING,
                )
            )
    return out


def _labels(capability: Capability) -> list[_Problem]:
    out: list[_Problem] = []
    bare = [o.name for o in capability.outputs if o.label is None]
    telling = [n for n in bare if not _REFERENCE.search(n)]
    if capability.labels and telling and len(bare) == len(capability.outputs):
        # A read returns the data it touches. A write usually returns a reference.
        reads = not capability.risk_tier.has_side_effect
        out.append(
            (
                "CWL204",
                f"it touches {', '.join(sorted(capability.labels))} but no output is labelled",
                None if reads else Severity.WARNING,
            )
        )
        return out
    for name in bare:
        if set(_words(name)) & _PERSONAL:
            out.append(("CWL204", f"output {name!r} looks personal and has no label", None))
    return out


def _fact_names(spec: AppSpec) -> frozenset[str]:
    return frozenset().union(*(provider.names for provider in spec.fact_providers))


def _facts(spec: AppSpec, capability: Capability) -> list[_Problem]:
    if not capability.risk_tier.has_side_effect:
        return []
    words = _words(f"{capability.id} {capability.summary}")
    verbs = {_stem(w) for w in _WRITE_WORDS}
    if not any(_stem(w) in verbs for w in words):
        return []
    # Two records can both be "received". Look for what was received.
    common = {_stem(w) for w in _COMMON_WORDS}
    nouns = {_stem(w): w for w in words if len(w) >= 4 and not w.endswith("ed")}
    about = nouns.keys() - verbs - common
    out: list[_Problem] = []
    for name in sorted(_fact_names(spec) - capability.writes_facts):
        for word in _words(name):
            if _stem(word) in about:
                matched = nouns[_stem(word)]
                out.append(("CWL206", f"does {matched!r} mean you change fact {name!r}?", None))
                break
    return out


def _stem(word: str) -> str:
    for ending in ("ations", "ation", "ings", "ing", "ies", "ed", "es", "s", "e", "y"):
        if word.endswith(ending) and len(word) - len(ending) >= 4:
            return word[: -len(ending)]
    return word


SHORTEST_WINDOW = timedelta(hours=1)
"""Below this a limit slows things down and adds nothing up. A full limit of an hour can be
used 24 times a day, one of a second 86,400 times."""


def _short_windows(capability: Capability) -> list[_Problem]:
    """CWL219. Said once for a capability, and only when no longer limit stands beside it.

    With an amount, the limits that add it up are what counts, whatever else is counted.
    """
    if capability.bindings.amount is None:
        told, severity = list(capability.limits), Severity.WARNING
    else:
        told, severity = _adding_up(capability), None
    if not told or any(limit.window >= SHORTEST_WINDOW for limit in told):
        return []
    longest = max(limit.window for limit in told)
    return [("CWL219", f"its longest limit is empty again after {longest}", severity)]


def _adding_up(capability: Capability) -> list[Limit]:
    """The limits on what is paid: by amount, or by count when each payment has a cap."""
    return [
        limit
        for limit in capability.limits
        if limit.max_amount is not None
        or (limit.max_count is not None and capability.max_amount is not None)
    ]


def _idle_thresholds(spec: AppSpec, where: str) -> Iterator[Finding]:
    """CWL217. A rule that asks for a person above an amount, where one is always asked."""
    for pack in spec.domain_packs:
        packs = (spec.profile.guardrails, *spec.domain_packs)
        for rule in pack.rules:
            other = rule.min_auth_strength or rule.facts or rule.retention_class
            if (
                rule.amount_over is None
                or not rule.obligations
                or rule.obligations - {Obligation.REQUIRE_HUMAN_APPROVAL}
                or other
                or rule.permitted_fields is not None
            ):
                continue  # it does more than ask for a person
            reached = [
                c
                for c in spec.capabilities
                if c.bindings.amount and c.risk_tier.has_side_effect and reaches(rule, c)
                if c.risk_tier is not RiskTier.R5_PROHIBITED
            ]
            why = [always_asked(c, spec.profile.labels, packs, without=rule) for c in reached]
            if reached and all(why):
                message = (
                    f"rule {rule.id!r} asks for a person above {rule.amount_over:,}, but "
                    f"{reached[0].id} always asks one: {why[0][0]}"
                )
                yield finding("CWL217", where, 0, message)


def _unknown_roles(spec: AppSpec, where: str) -> Iterator[Finding]:
    """CWL216. Silent when the app lists no roles, because then nothing is known.

    A deny or require rule for a role nobody has is a hole. An allow rule or an approver
    like that only refuses too much, so it is a warning.
    """
    if not spec.roles:
        return
    for pack in spec.domain_packs:
        for rule in pack.rules:
            effect = _effect(rule)
            for role in sorted(rule.principal_roles - spec.roles):
                yield finding(
                    "CWL216",
                    where,
                    0,
                    f"{'allow' if effect == 'allow' else effect.upper()} rule {rule.id!r} is for "
                    f"{role!r}, which AppSpec.roles does not list{closest(role, spec.roles)}",
                    severity=Severity.WARNING if effect == "allow" else None,
                )
    for capability in spec.capabilities:
        needed = capability.approval.authority if capability.approval else frozenset()
        for role in sorted(needed - spec.roles):
            yield finding(
                "CWL216",
                where,
                0,
                f"approver {role!r} of {capability.id} is not in AppSpec.roles"
                f"{closest(role, spec.roles)}",
                severity=Severity.WARNING,
            )


def closest(name: str, known: Iterable[str]) -> str:
    """``; did you mean 'x'?`` when one of ``known`` is near."""
    near = difflib.get_close_matches(name, sorted(known), n=1)
    return f"; did you mean {near[0]!r}?" if near else ""


def _is_alias(owner: str) -> bool:
    text = owner.strip()
    words = _words(text)
    if not words or "@" in text or "#" in text:
        return True
    if set(words) & _ROLE_WORDS:
        return False
    if set(words) & _ALIAS_WORDS or text.lower() in ("n/a", "?"):
        return True
    # ``ml-platform`` is a handle. ``Registrar`` and ``Privacy Analyst`` are roles.
    return " " not in text and (text == text.lower())


def _effect(rule: Any) -> str:
    return str(getattr(rule.effect, "value", rule.effect)).lower()


def _authority(spec: AppSpec, capability: Capability) -> list[_Problem]:
    allows = [
        rule
        for pack in spec.domain_packs
        for rule in pack.rules
        if _effect(rule) == "allow" and capability.id in rule.capabilities
    ]
    out: list[_Problem] = []
    if not allows:
        denied = any(capability.id in pack.hard_deny_capabilities for pack in spec.domain_packs)
        if not denied:
            out.append(("CWL213", "no ALLOW rule names it, so it can never run", None))
    if capability.approval is not None:
        for rule in allows:
            both = sorted(capability.approval.authority & rule.principal_roles)
            if both:
                out.append(
                    ("CWL212", f"{', '.join(both)} can request (rule {rule.id}) and approve", None)
                )
                break
    return out


# --- places and waivers -----------------------------------------------------


@dataclass
class _Places:
    """Finds the source line of a declaration, and applies waivers found there."""

    app: str
    source_paths: Iterable[str | Path]
    extra_outbound: Mapping[str, str] = field(default_factory=dict)
    problems: list[Finding] = field(default_factory=list)
    project: Project = field(init=False)
    _roles: Roles | None = None
    _lines: dict[str, tuple[str, int]] = field(default_factory=dict)
    _sheets: dict[str, WaiverSheet] = field(default_factory=dict)
    _full: set[str] = field(default_factory=set)
    _trees: dict[str, ast.Module | None] = field(default_factory=dict)

    def __post_init__(self) -> None:
        project = self.project = Project(self.extra_outbound)
        for root in self.source_paths:
            for file in find_python_files(Path(root), self.problems):
                shown = file.as_posix()
                try:
                    source = file.read_text(encoding="utf-8-sig")
                    project.add(shown, file, source)
                    self._sheets[shown] = WaiverSheet(shown, source)
                except (OSError, SyntaxError, ValueError, RecursionError) as exc:
                    self.problems.append(finding("CWL001", shown, 0, f"cannot read file: {exc}"))
                    continue
                self._full.add(shown)
        for function in project.functions.values():
            for node in function.nodes:
                if not isinstance(node, ast.Call):
                    continue
                scope = project.scope_at[node]
                made = project.resolve(node.func, scope)
                name = argument(node, "id", 0)
                if name is None or not any(is_causeway(v, "Capability") for v in made):
                    continue
                text = project.text(name, scope)
                if text is not None:
                    self._lines.setdefault(text, (function.module.path, node.lineno))

    @property
    def roles(self) -> Roles:
        """Who calls whom. Worked out once, and only when a read has to be checked."""
        if self._roles is None:
            self._roles = Roles(self.project)
        return self._roles

    def of(self, capability: Capability) -> tuple[str, int]:
        return self._lines.get(capability.id, (f"app:{self.app}/{capability.id}", 0))

    def handler_node(self, handler: Any) -> tuple[str, ast.AST] | None:
        """The parsed source of a handler. Reads the file, does not import it."""
        target = handler
        while isinstance(target, functools.partial):
            target = target.func
        target = inspect.unwrap(target)
        if not hasattr(target, "__code__") and callable(target):
            target = inspect.getattr_static(type(target), "__call__", None)  # a callable object
        code = getattr(target, "__code__", None)
        if code is None:
            return None
        file = str(code.co_filename)
        if file not in self._trees:
            try:
                source = Path(file).read_text(encoding="utf-8-sig")
                self._trees[file] = ast.parse(source)
                if not any(Path(s).resolve() == Path(file).resolve() for s in self._sheets):
                    self._sheets[file] = WaiverSheet(file, source)
            except (OSError, SyntaxError, ValueError):
                self._trees[file] = None
        tree = self._trees[file]
        if tree is None:
            return None
        shown = next(s for s in self._sheets if Path(s).resolve() == Path(file).resolve())
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                first = min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", []))])
                named = getattr(node, "name", "<lambda>") == code.co_name
                if named and code.co_firstlineno in (first, node.lineno):
                    return shown, node
        return None

    def report(self, found: list[Finding]) -> LintReport:
        kept: list[Finding] = [f for f in found if f.path not in self._sheets]
        waivers: list[Waiver] = []
        for shown, sheet in self._sheets.items():
            mine = [f for f in found if f.path == shown]
            # Only a file given as source can hold every waiver this run could need.
            unused = "CWL2" if shown in self._full else "-"
            left, given = sheet.apply(mine, judge_unused=unused)
            kept.extend(left)
            waivers.extend(w for w in given if w.rule.startswith("CWL2"))
        return LintReport(sort_findings(kept), tuple(waivers), tuple(sorted(self._sheets)))


def _changing_read(capability: Capability, places: _Places) -> Iterator[Finding]:
    """CWL215. A read skips the key, the approval, the limit and the verifier."""
    if capability.risk_tier.has_side_effect:
        return
    change = places.roles.changes(functions_behind(capability, places.project))
    if change is not None:
        function, call, name = change
        path, line = places.of(capability)
        yield finding(
            "CWL215",
            path,
            line,
            f"{capability.id}: it is declared {capability.risk_tier.label}, and "
            f"{function.name}() calls {name.lstrip('?').replace('()', '')} "
            f"at {function.module.path}:{call.lineno}",
        )


def _undeclared_outputs(capability: Capability, places: _Places) -> list[Finding]:
    """CWL205, only where the handler returns a dictionary written out in full."""
    found = places.handler_node(capability.handler)
    if found is None:
        return []
    shown, node = found
    declared = {o.name for o in capability.outputs}
    out: list[Finding] = []
    for call in ast.walk(node):
        if not isinstance(call, ast.Call):
            continue
        name = call.func.attr if isinstance(call.func, ast.Attribute) else None
        name = call.func.id if isinstance(call.func, ast.Name) else name
        if name != "CapabilityResult":
            continue
        output = argument(call, "output", 0)
        if isinstance(output, ast.Name):
            given = [
                n.value
                for n in ast.walk(node)
                if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == output.id for t in n.targets)
            ]
            output = given[0] if len(given) == 1 else None
        if isinstance(output, ast.Dict):
            keys = [k.value for k in output.keys if isinstance(k, ast.Constant)]
        elif isinstance(output, ast.Call) and getattr(output.func, "id", "") == "dict":
            keys = [k.arg for k in output.keywords if k.arg]
        else:
            continue
        extra = sorted(str(k) for k in keys if k not in declared)
        if extra:
            message = f"{capability.id}: {', '.join(extra)} would be dropped, not returned"
            out.append(finding("CWL205", shown, call.lineno, message))
    return out

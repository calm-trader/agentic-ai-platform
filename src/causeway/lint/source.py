"""The source rules, CWL101 to CWL123."""

from __future__ import annotations

import ast
import hashlib
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path

from .catalogue import AUTHORITY_TYPES, DYNAMIC, finding, rule_for
from .coverage import find_python_files, incomplete
from .flow import exits, handles, wraps
from .project import Function, Module, Project, Scope, Values
from .report import Finding, LintReport, Waiver, sort_findings
from .roles import (
    Role,
    Roles,
    argument,
    is_causeway,
    is_harmless,
    last,
)
from .waivers import WaiverSheet

_SECRET = re.compile(
    r"KEY|TOKEN|SECRET|PASS(WORD|WD|PHRASE)?|PWD|CRED|PRIVATE|AUTH|CERT|DSN|_PAT$|"
    r"(DATABASE|DB|REDIS|MONGO|BROKER|POSTGRES\w*)_?(URL|URI)|CONN\w*STR|CONNECTION",
    re.IGNORECASE,
)
_GUARDED = frozenset({"guard", "store", "platform", "ledger", "vault", "signer"})
_GUARDED_TYPES = (
    *("TransactionGuard", "Store", "MemoryStore", "SqliteStore", "Platform", "TokenVault"),
    *("HmacSigner", "EcdsaSigner", "Signer"),
)
_STORE_WRITES = frozenset(
    {"create_action", "move_action", "begin_action", "save_review", "add_vote", "spend"}
)
_SUBMITS = frozenset({"submit", "resume", "invoke", "invoke_tool"})
_RUN_MAKERS = frozenset({"AgentRun", "begin", "rejoin", "spawn", "current"})
"""What gives an ``AgentRun``: ``platform.begin(...).act`` is an action."""
_NEW_EACH_TIME = frozenset(
    {"uuid1", "uuid4", "uuid7", "token_hex", "token_urlsafe", "token_bytes", "urandom"}
    | {"getrandbits", "random", "randint", "time", "time_ns", "monotonic", "perf_counter"}
    | {"now", "utcnow", "next"}
)
"""Calls that answer differently each time, so a key made from one is a new key."""
_REFUSALS = frozenset({"ApprovalRequired", "PolicyDenied", "OutcomeUnknown"})
_BROAD = frozenset({"Exception", "BaseException", "CausewayError"})
_NEVER_CONNECTED = frozenset(
    {"ConnectTimeout", "ConnectError", "ConnectTimeoutError", "NewConnectionError", "PoolTimeout"}
    | {"ConnectionRefusedError", "gaierror", "NameResolutionError", "ClientConnectorError"}
)
"""Errors raised before a request leaves. ``requests.ConnectionError`` is not here: it
also covers a connection that broke after the other side acted."""
_LOOKS = frozenset(
    {"builtins.isinstance", "builtins.issubclass", "builtins.getattr", "builtins.hasattr"}
    | {"typing.cast", "builtins.id"}
)
_CONTAINERS = (ast.Tuple, ast.List, ast.Set, ast.Dict)
_LOOKED_AT = (
    *(ast.Attribute, ast.Subscript, ast.Compare, ast.UnaryOp, ast.Expr, ast.If, ast.While),
    *(ast.AnnAssign, ast.NamedExpr, ast.withitem, ast.ExceptHandler, ast.Raise, ast.Assert),
    *(ast.FormattedValue, ast.match_case, ast.Match, ast.MatchClass, ast.MatchValue),
)
"""Parents that test, name or unwrap a value rather than pass it on."""
_LOG_METHODS = frozenset(
    {"debug", "info", "warning", "warn", "error", "critical", "exception", "log", "msg", "bind"}
)
_LOG_SINKS = frozenset(
    {"builtins.print", "pprint.pprint", "pprint.pp", "warnings.warn"}
    | {"sys.stdout.write", "sys.stderr.write", "syslog.syslog"}
)
_SAFE_FIELDS = frozenset(
    {"action_id", "run_id", "capability", "capability_version", "digest", "effect_digest"}
    | {"tenant", "purpose", "grant_id", "audience", "expires_at", "name", "at"}
)
"""Identifiers and codes of an intent, grant or fact request that carry nobody's data."""
_MEASURES = frozenset(
    {"builtins.len", "builtins.bool", "builtins.isinstance", "builtins.hash", "hashlib.new"}
    | {f"hashlib.{name}" for name in hashlib.algorithms_guaranteed}
)
_COPIES = frozenset(
    {"str", "repr", "dict", "list", "tuple", "set", "sorted", "format", "int", "float", "vars"}
    | {"dumps", "copy", "deepcopy", "asdict", "Decimal", "pformat", "getattr", "ascii", "bytes"}
    | {"values", "items", "encode", "join", "iter", "next", "zip", "map", "filter", "reversed"}
)


def lint_paths(
    paths: Iterable[str | Path], *, extra_outbound: Mapping[str, str] | None = None
) -> LintReport:
    """Read every Python file under ``paths`` and report routes around the guard.

    ``extra_outbound`` maps further library names to a rule id, for in-house clients:
    ``{"acme_core_client": "CWL101"}``.
    """
    project = Project(extra_outbound)
    found: list[Finding] = []
    sheets: dict[str, WaiverSheet] = {}
    seen: set[Path] = set()
    for path in paths:
        for file in find_python_files(Path(path), found):
            if file.resolve() in seen:
                continue
            seen.add(file.resolve())
            shown = file.as_posix()
            try:
                source = file.read_text(encoding="utf-8-sig")
                module = project.add(shown, file, source)
                sheets[shown] = WaiverSheet(shown, source)
            except (OSError, SyntaxError, ValueError, RecursionError) as exc:
                line = getattr(exc, "lineno", None) or 1
                found.append(finding("CWL001", shown, line, f"cannot read this file: {exc}"))
                continue
            found.extend(sheets[module.path].problems)
    if not sheets and not found:
        found.append(finding("CWL001", "paths", 0, "no source paths: name a Python file or folder"))
    found.extend(_Checker(project).run())
    found.extend(incomplete(project))
    kept: list[Finding] = []
    waivers: list[Waiver] = []
    for shown, sheet in sheets.items():
        left, given = sheet.apply(
            sort_findings(f for f in found if f.path == shown), judge_unused="CWL1"
        )
        kept.extend(left)
        waivers.extend(given)
    kept.extend(f for f in found if f.path not in sheets)
    return LintReport(
        findings=sort_findings(kept),
        waivers=tuple(waivers),
        files_read=tuple(sorted(sheets)),
    )


class _Checker:
    """Runs every source rule over a loaded project."""

    def __init__(self, project: Project) -> None:
        self._project = project
        self._roles = Roles(project)
        self._found: list[Finding] = []
        self._submits: dict[Function, frozenset[str]] = {}
        self._store_files = self._find_store_files()

    def run(self) -> list[Finding]:
        for function in self._project.functions.values():
            inside = function in self._roles.inside
            self._everywhere(function)
            self._refusals(function)
            if inside:
                self._swallowed_errors(function)
                self._unproven(function)
                self._constant_answer(function)
            else:
                self._outside(function)
        self._logged_arguments()
        self._unsafe_text()
        return self._found

    def _add(self, rule: str, function: Function, node: ast.AST, message: str) -> None:
        line = getattr(node, "lineno", 1)
        if rule == "CWL109":
            message += ": include code loaded at run time in AppSpec.code_roots"
        self._found.append(finding(rule, function.module.path, line, message))

    def _values(self, node: ast.expr) -> Values:
        return self._roles.values(node)

    def _parent(self, function: Function, node: ast.AST) -> ast.AST | None:
        return function.module.parents.get(node)

    # --- CWL101-107: outbound use outside a handler ------------------------

    def _outside(self, function: Function) -> None:
        direct: set[tuple[int, str]] = set()
        for call, rule, name in self._roles.outbound_calls(function):
            direct.add((call.lineno, rule))
            self._add(rule, function, call, f"{_show(name)} is used outside a capability handler")
        for node, value in self._references(function):
            rule_id = rule_for(value, self._project.outbound)
            is_type = last(value)[:1].isupper()  # retry_on(requests.Timeout) is no call
            if rule_id is not None and "(" not in value and not (is_type or is_harmless(value)):
                direct.add((node.lineno, rule_id))
                self._add(rule_id, function, node, f"{_show(value)} is handed on from here")
        for name in function.module.stars if function.node is None else ():
            rule_id = rule_for(name, self._project.outbound)
            if rule_id is not None:
                line = next(
                    n
                    for n in function.nodes
                    if isinstance(n, ast.ImportFrom) and n.names[0].name == "*" and n.module == name
                )
                self._add(rule_id, function, line, f"everything in {name} is imported here")
        for call in self._roles.calls(function):
            for target in self._roles.targets(call):
                if target not in self._roles.inside:
                    continue  # reported where it is written
                for rule_id, name in self._roles.reaches(target).items():
                    if Role.HANDLER in self._roles.roles.get(target, set()):
                        continue  # CWL112 says it better
                    if (call.lineno, rule_id) not in direct:
                        self._add(
                            rule_id,
                            function,
                            call,
                            f"{target.name}() reaches {_show(name)}, and this caller is not a "
                            "capability handler",
                        )

    def _references(self, function: Function) -> Iterator[tuple[ast.expr, str]]:
        """Library functions passed around as values instead of being called."""
        for node in function.nodes:
            if not isinstance(node, (ast.Name, ast.Attribute, ast.Subscript)):
                continue
            if not isinstance(node.ctx, ast.Load) or not self._is_handed_on(function, node):
                continue
            for value in sorted(self._values(node)):
                if not last(value).strip("_").isupper():  # a constant does nothing
                    yield node, value

    def _is_handed_on(self, function: Function, node: ast.AST) -> bool:
        """Whether the value goes somewhere this reader does not follow by name."""
        parent = self._parent(function, node)
        while isinstance(parent, (*_CONTAINERS, ast.Starred, ast.IfExp, ast.BoolOp)):
            boxed = isinstance(parent, _CONTAINERS)
            node, parent = parent, self._parent(function, parent)
            if boxed and isinstance(parent, (ast.Assign, ast.AnnAssign)):
                return True
        if isinstance(parent, ast.Call):
            return node is not parent.func and not self._values(parent.func) & _LOOKS
        if isinstance(parent, ast.Assign):
            # ``send = requests.post`` is followed by name. ``self.x["k"] = ...`` is not.
            return any(
                isinstance(t, ast.Subscript) or (isinstance(t, ast.Attribute) and not _on_self(t))
                for t in parent.targets
            )
        return not isinstance(parent, _LOOKED_AT)

    # --- rules that hold everywhere ----------------------------------------

    def _everywhere(self, function: Function) -> None:
        for node in function.nodes:
            if isinstance(node, ast.Call):
                self._dynamic(function, node)
                self._environment_call(function, node)
                self._direct_handler(function, node)
                self._forged(function, node)
                self._reflection(function, node)
                self._store_opened(function, node)
            if isinstance(node, (ast.Name, ast.Attribute, ast.Subscript, ast.Call)):
                self._environment_use(function, node)
            if isinstance(node, ast.Attribute):
                self._private(function, node)
            if isinstance(node, ast.ClassDef):
                self._class_rules(function, node)
        for node, value in self._references(function):
            rule = rule_for(value, DYNAMIC)
            if rule is not None and "(" not in value and not last(value)[:1].isupper():
                self._add(rule, function, node, f"{_show(value)} is handed on from here")
            if is_causeway(value, *AUTHORITY_TYPES) and "(" not in value:
                self._add("CWL113", function, node, f"{last(value)} is handed on from here")

    def _dynamic(self, function: Function, call: ast.Call) -> None:
        for value in sorted(self._values(call.func)):
            rule = rule_for(value, DYNAMIC)
            if value.split("(")[0] == "yaml.load":
                loader = argument(call, "Loader", 1)
                safe = loader is not None and any("Safe" in v for v in self._values(loader))
                rule = None if safe else "CWL111"
            if rule is not None and "()" not in value:
                self._add(rule, function, call, f"{_show(value)} hides what this code does")
                return
            if value == "builtins.getattr" and len(call.args) >= 2:
                scope = self._project.scope_at[call]
                if self._project.text(call.args[1], scope) is None:
                    for base in self._values(call.args[0]):
                        if self._is_module(base, function.module):
                            self._add(
                                "CWL110",
                                function,
                                call,
                                f"a computed name is looked up on {_show(base)}",
                            )
                            return
            if value == "builtins.globals[]" or value == "?globals()[]":
                self._add("CWL110", function, call, "a computed global is called")
                return

    def _is_module(self, value: str, near: Module) -> bool:
        if value.startswith("@"):
            found = self._project.functions.get(value)
            return found is not None and found.node is None
        return any(
            b.kind == "module" and value == b.text
            for bindings in near.scope.names.values()
            for b in bindings
        ) or value in ("builtins", "sys.modules[]")

    def _environment_call(self, function: Function, call: ast.Call) -> None:
        scope = self._project.scope_at[call]
        for value in self._values(call.func):
            root = value.split(".")[0]
            if root == "dotenv" or value in ("keyring.get_password", "getpass.getpass"):
                self._add("CWL108", function, call, f"{_show(value)} loads credentials")
                return
            if value in ("os.getenv", "os.getenvb") or re.fullmatch(
                r"os\.environb?\.(get|pop|setdefault|__getitem__)", value
            ):
                first = argument(call, "key", 0)
                name = self._project.text(first, scope) if first is not None else None
                self._secret(function, call, name)
                return

    def _environment_use(self, function: Function, node: ast.expr) -> None:
        if isinstance(node, ast.Subscript):
            if isinstance(node.ctx, ast.Load) and self._values(node.value) & {
                "os.environ",
                "os.environb",
            }:
                name = self._project.text(node.slice, self._project.scope_at[node])
                self._secret(function, node, name)
            return
        if not isinstance(node, (ast.Name, ast.Attribute)) or not isinstance(node.ctx, ast.Load):
            return
        if not self._values(node) & {"os.environ", "os.environb"}:
            return
        parent = self._parent(function, node)
        if isinstance(parent, ast.Attribute):
            if parent.attr in ("get", "pop", "setdefault", "__getitem__"):
                return
        elif isinstance(parent, (ast.Subscript, ast.Compare)):
            return
        elif isinstance(parent, ast.Assign) and parent.value is node:
            return  # an alias, followed by name
        self._add("CWL108", function, node, "the whole environment is read, secrets included")

    def _secret(self, function: Function, node: ast.AST, name: str | None) -> None:
        if name is None:
            self._add("CWL108", function, node, "an environment name that is not a fixed string")
        elif _SECRET.search(name):
            self._add("CWL108", function, node, f"{name} looks like a credential")

    def _class_rules(self, function: Function, node: ast.ClassDef) -> None:
        for base in node.bases:
            if not any(last(v) == "BaseSettings" for v in self._values(base)):
                continue
            for item in node.body:
                if (
                    isinstance(item, ast.AnnAssign)
                    and isinstance(item.target, ast.Name)
                    and _SECRET.search(item.target.id)
                ):
                    self._add(
                        "CWL108",
                        function,
                        item,
                        f"{item.target.id} is filled from the environment",
                    )

    # --- CWL112-115: going round the guard ---------------------------------

    def _direct_handler(self, function: Function, call: ast.Call) -> None:
        for target in self._roles.targets(call):
            if Role.HANDLER in self._roles.roles.get(target, set()) and target is not function:
                self._add("CWL112", function, call, f"{target.name} is a capability handler")
                return
        values = self._values(call.func)
        if any(last(v) == "handler" and "." in v and v[0] != "@" for v in values):
            self._add("CWL112", function, call, "a capability's handler is called directly")
            return
        if any(v.startswith(("causeway", "functools.partial", "dataclasses.")) for v in values):
            return  # declaring one, not calling it
        if any(v in self._project.functions or v in self._project.classes for v in values):
            return  # a project function that takes a handler is followed on its own
        for given in (*call.args, *(k.value for k in call.keywords)):
            if not isinstance(given, (ast.Name, ast.Attribute)):
                continue
            for value in self._values(given):
                handler = self._project.functions.get(value)
                named = last(value) == "handler" and "." in value and value[0] != "@"
                is_role = handler is not None and Role.HANDLER in self._roles.roles.get(
                    handler, set()
                )
                if named or is_role:
                    self._add("CWL112", function, call, "a handler is handed over to be called")
                    return

    def _forged(self, function: Function, call: ast.Call) -> None:
        for value in self._values(call.func):
            name = last(value)
            if is_causeway(value, *AUTHORITY_TYPES) and not value.endswith("()"):
                self._add("CWL113", function, call, f"{name} is constructed here")
                return
            if (
                name == "__new__"
                and call.args
                and any(is_causeway(v, *AUTHORITY_TYPES) for v in self._values(call.args[0]))
            ):
                self._add("CWL113", function, call, "an authority object is made by __new__")
                return
            if value in ("dataclasses.replace", "copy.replace") and call.args:
                for made in self._values(call.args[0]):
                    if made.endswith("()") and is_causeway(made, *AUTHORITY_TYPES):
                        self._add("CWL113", function, call, f"a {last(made)} is altered here")
                        return

    def _is_guarded(self, value: str) -> bool:
        if value.startswith("@"):
            cls = self._project.classes.get(value.removesuffix("()"))
            if cls is not None:
                return any(is_causeway(b, *_GUARDED_TYPES) for b in self._project.bases(cls))
        if value.startswith("causeway"):
            return value.endswith("()") and last(value) in (*_GUARDED_TYPES, *_GUARDED)
        words = last(value).lower().strip("_").split("_")
        return words[-1] in _GUARDED

    def _private(self, function: Function, node: ast.Attribute) -> None:
        guarded = [v for v in self._values(node.value) if self._is_guarded(v)]
        if not guarded:
            return
        what = last(guarded[0])
        hidden = node.attr.startswith("_") and node.attr not in ("__class__", "__name__", "__doc__")
        if hidden:
            self._add("CWL114", function, node, f"{node.attr} is private to the {what}")
        elif isinstance(node.ctx, (ast.Store, ast.Del)):
            self._add("CWL114", function, node, f"{what}.{node.attr} is replaced")
        elif node.attr in _STORE_WRITES:
            self._add("CWL114", function, node, f"{node.attr} may only be called by the guard")

    def _reflection(self, function: Function, call: ast.Call) -> None:
        """``getattr(guard, "_store")``, ``vars(guard)`` and ``setattr(guard, ...)``."""
        for value in self._values(call.func):
            by_name = ("builtins.getattr", "builtins.setattr", "builtins.delattr", "builtins.vars")
            if value in by_name or last(value) in ("__getattribute__", "__setattr__"):
                self._private_call(function, call, value)

    def _private_call(self, function: Function, call: ast.Call, value: str) -> None:
        if not call.args or not any(self._is_guarded(v) for v in self._values(call.args[0])):
            return
        name = (
            self._project.text(call.args[1], self._project.scope_at[call])
            if len(call.args) > 1
            else None
        )
        reads = value == "builtins.getattr"
        if reads and name is not None and not name.startswith("_") and name not in _STORE_WRITES:
            return
        self._add("CWL114", function, call, f"{last(value)} reaches into the guard or store")

    def _find_store_files(self) -> set[str]:
        """The paths given to ``SqliteStore``, as text or as the name that holds them."""
        found: set[str] = set()
        for function in self._project.functions.values():
            for call in self._roles.calls(function):
                if any(is_causeway(v, "SqliteStore") for v in self._values(call.func)):
                    given = argument(call, "path", 0)
                    if given is not None:
                        found |= self._path_keys(given)
        return found

    def _path_keys(self, expr: ast.expr) -> set[str]:
        keys: set[str] = set()
        for node in ast.walk(expr):
            if not isinstance(node, (ast.Constant, ast.Name, ast.Attribute)):
                continue
            scope = self._project.scope_at.get(node)
            text = self._project.text(node, scope) if scope is not None else None
            if text:
                for part in re.split(r"[/\\?:=]", text):
                    if "." in part.strip("."):
                        keys.add(part)
            elif scope is not None and isinstance(node, (ast.Name, ast.Attribute)):
                keys |= {v for v in self._project.resolve(node, scope) if v[0] in "?@" and "." in v}
        return keys

    def _store_opened(self, function: Function, call: ast.Call) -> None:
        values = self._values(call.func)
        opens = [
            v
            for v in values
            if v in ("builtins.open", "io.open", "os.open", "shutil.copy", "shutil.copyfile")
            or last(v) in ("connect", "create_engine", "create_async_engine", "create_pool")
        ]
        if not opens or not (call.args or call.keywords):
            return
        given = [*call.args[:1], *(k.value for k in call.keywords if k.arg in ("database", "url"))]
        for expr in given:
            keys = self._path_keys(expr)
            named = {
                n.id if isinstance(n, ast.Name) else n.attr
                for n in ast.walk(expr)
                if isinstance(n, (ast.Name, ast.Attribute))
            }
            by_name = last(opens[0]) != "open" and any(
                re.search(r"(^|_)(store|ledger|evidence)_?(path|db|file|url)$", n, re.IGNORECASE)
                for n in named
            )
            if keys & self._store_files or by_name:
                self._add("CWL115", function, call, "this opens the platform's own database")
                return

    # --- CWL116-117: refusals ----------------------------------------------

    def _submitting(self, function: Function) -> frozenset[str]:
        """How calling this function may submit an action. See ``_submit_kinds``."""
        if function not in self._submits:
            self._submits[function] = frozenset()
            self._submits[function] = frozenset().union(
                *(self._submit_kinds(call) for call in self._roles.calls(function))
            )
        return self._submits[function]

    def _is_submit(self, call: ast.Call) -> bool:
        return bool(self._submit_kinds(call))

    def _submit_kinds(self, call: ast.Call) -> frozenset[str]:
        """``guard`` for a call to the guard, ``run`` for one through ``run.act`` or
        ``dispatch``. The second kind may be repeated under the same key."""
        found: set[str] = set()
        for value in self._values(call.func):
            if last(value) in _SUBMITS and "." in value and value[0] != "@":
                owner = value.rsplit(".", 1)[0]
                word = last(owner).lower().strip("_")
                if not (word.endswith(("executor", "pool")) or owner.startswith("concurrent.")):
                    found.add("guard")
            if self._acts(value, call):
                found.add("run")
            if last(value) in ("to_thread", "submit", "run_in_executor"):
                for given in call.args:  # asyncio.to_thread(run.act, ...)
                    if isinstance(given, ast.Attribute) and any(
                        self._acts(inner, call) for inner in self._values(given)
                    ):
                        found.add("run")
        for target in self._roles.targets(call):
            found |= self._submitting(target)
        return frozenset(found)

    def _acts(self, value: str, call: ast.Call) -> bool:
        """Whether ``value`` is ``AgentRun.act`` or the adapters' ``dispatch``."""
        if is_causeway(value, "dispatch"):
            return not value.endswith("()")
        if last(value) != "act" or "." not in value or value.endswith("()"):
            return False
        if value in self._project.functions:
            return False  # the project's own method; what it calls is followed
        owner = last(value.rsplit(".", 1)[0])
        if owner in _RUN_MAKERS or owner.lower().split("_")[-1] == "run":
            return True
        # Of unknown origin, such as an ``agent`` parameter with no type. Nothing else
        # called ``act`` takes an idempotency key.
        return not value.startswith("causeway") and any(
            k.arg in {"key", "part"} for k in call.keywords
        )

    def _dispatches(self, call: ast.Call) -> bool:
        return any(is_causeway(v, "dispatch") for v in self._values(call.func))

    def _key_of(self, call: ast.Call) -> ast.expr | None:
        """The idempotency key given to ``run.act`` or ``dispatch``."""
        return (argument(call, "part", None)
                or argument(call, "key", 3 if self._dispatches(call) else None))

    def _asked(self, call: ast.Call) -> tuple[str, str]:
        """The capability and the key of a call, as written."""
        name, place = ("name", 1) if self._dispatches(call) else ("capability_id", 0)
        about, key = argument(call, name, place), self._key_of(call)
        return (ast.dump(about) if about else "", ast.dump(key) if key else "")

    def _is_new(self, expr: ast.AST) -> bool:
        """Whether ``expr`` holds a call that answers differently each time."""
        return any(
            (isinstance(n, ast.Attribute) and n.attr == "run_id")
            or (isinstance(n, ast.Call)
                and any(last(v) in _NEW_EACH_TIME for v in self._values(n.func)))
            for n in ast.walk(expr)
        )

    def _new_key(self, call: ast.Call, turns: set[str]) -> bool:
        """Whether running ``call`` again would ask under another key. ``turns`` are the
        names that change from one time to the next."""
        if any(k.arg is None for k in call.keywords):
            return True  # **options may hold any key
        targets = self._roles.targets(call)
        if targets:
            given = [*call.args, *(k.value for k in call.keywords)]
            return any(_names(g) & turns or self._is_new(g) for g in given) or any(
                self._new_key(inner, self._turns(target.nodes, set()))
                for target in targets
                for inner in self._roles.calls(target)
                if "run" in self._submit_kinds(inner) and target not in self._roles.targets(inner)
            )
        key = self._key_of(call)
        return key is not None and bool(_names(key) & turns or self._is_new(key))

    def _turns(self, nodes: Iterable[ast.AST], turns: set[str]) -> set[str]:
        """``turns`` with every name that is counted up or made anew in ``nodes``."""
        nodes = list(nodes)
        turns = turns | {n for i in nodes if isinstance(i, ast.AugAssign) for n in _names(i.target)}
        before = -1
        while len(turns) > before:
            before = len(turns)
            for item in nodes:
                if isinstance(item, (ast.Assign, ast.NamedExpr)) and (
                    _names(item.value) & turns or self._is_new(item.value)
                ):
                    targets = item.targets if isinstance(item, ast.Assign) else [item.target]
                    turns = turns.union(*(_names(t) for t in targets))
        return turns

    def _is_retry(self, call: ast.Call, up: ast.For | ast.AsyncFor | ast.While) -> bool:
        """Whether a loop round ``call`` asks for the same action under a new key.

        The same key again is safe: the guard answers it from the store. Other arguments
        make it another action, whatever the key.
        """
        turns = self._turns(ast.walk(up), set() if isinstance(up, ast.While) else _names(up.target))
        work = self._work(up)
        if self._roles.targets(call):
            if _names(call) & work:
                return False
        else:
            key = self._key_of(call)
            given = [call.func, *call.args, *(k.value for k in call.keywords)]
            if any(_names(g) & (turns | work) for g in given if g is not key):
                return False
        return self._new_key(call, turns)

    def _asks_again(self, again: ast.Call, tried: list[ast.Call]) -> bool:
        """Whether ``again``, in an except clause, repeats one of ``tried`` as a new action."""
        if "guard" in self._submit_kinds(again):
            return True
        for first in tried:
            if self._roles.targets(again) or self._roles.targets(first):
                same = ast.dump(again.func) == ast.dump(first.func)
                other = ast.dump(again) != ast.dump(first)
            else:
                (about, key), (about_again, key_again) = self._asked(first), self._asked(again)
                same, other = about == about_again, key != key_again
            if same and (other or self._new_key(again, set())):
                return True
        return False

    def _submits_in(self, function: Function, nodes: Sequence[ast.AST]) -> list[ast.Call]:
        own = set(map(id, function.nodes))
        return [
            n
            for top in nodes
            for n in ast.walk(top)
            if isinstance(n, ast.Call) and id(n) in own and self._is_submit(n)
        ]

    def _caught(self, handler: ast.ExceptHandler) -> set[str]:
        """Names of the exception types a clause catches. Bare except is Exception."""
        if handler.type is None:
            return {"BaseException"}
        parts = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
        found: set[str] = set()
        for part in parts:
            if isinstance(part, ast.Name):
                scope = self._project.scope_at[part]
                for binding in scope.find(part.id) or []:
                    if isinstance(binding.expr, ast.Tuple):  # ERRORS = (A, B)
                        for item in binding.expr.elts:
                            found |= {last(v) for v in self._values(item)}
            found |= {last(v) for v in self._values(part)}
        return found

    def _refusals(self, function: Function) -> None:
        for node in function.nodes:
            if isinstance(node, (ast.Try, ast.TryStar)):
                calls = self._submits_in(function, node.body)
                if calls:
                    self._refusal_clauses(function, node, calls)
            if isinstance(node, (ast.With, ast.AsyncWith)):
                self._suppressed(function, node)
            if isinstance(node, ast.Call):
                self._dispatched_again(function, node)
                part = argument(node, "part", None)
                if part and "run" in self._submit_kinds(node) and (
                    self._is_new(part) or _names(part) & {"call_id", "tool_call_id"}
                    or any(isinstance(n, ast.Attribute) and n.attr in {"call_id", "tool_call_id"}
                           for n in ast.walk(part))
                ):
                    self._add("CWL117", function, node,
                              "unstable part: read the proposal and use a stable named part")
        self._retry_decorator(function)

    def _refusal_clauses(
        self, function: Function, node: ast.Try | ast.TryStar, calls: list[ast.Call]
    ) -> None:
        settled: set[str] = set()
        for clause in node.handlers:
            caught = self._caught(clause)
            broad = bool(caught & _BROAD) and not ({"CausewayError"} | _BROAD) & settled
            broad = broad and not settled >= _REFUSALS
            if caught & _BROAD == {"CausewayError"} and clause.name is not None:
                # The base class of every refusal, kept, is as good as each of them kept.
                broad = broad and not handles(clause.body, clause.name)
            named = caught & _REFUSALS - settled
            unknown = ("OutcomeUnknown" in named) or (
                bool(caught & _BROAD) and not (settled & (_BROAD | {"OutcomeUnknown"}))
            )
            settled |= caught
            if not broad and not named and not unknown:
                continue
            shown = clause.type if clause.type is not None else clause
            what = ", ".join(sorted(named)) or "every error"
            ways = exits(clause.body)
            if broad and ways - {"raise"}:
                self._add("CWL116", function, clause, "this hides refusals and unknown outcomes")
            elif named and not broad:
                kept = clause.name is not None and handles(clause.body, clause.name)
                kept = kept or self._answered(function, node, clause, named, calls)
                if (ways - {"raise"}) and not kept:
                    self._add("CWL116", function, shown, f"{what} is caught and dropped")
            if unknown:
                again = [
                    c for c in self._submits_in(function, clause.body) if self._asks_again(c, calls)
                ]
                loop = self._repeats(function, node, calls) if ways & {"fall", "continue"} else None
                if again:
                    self._add("CWL117", function, again[0], "the action is submitted again here")
                elif loop is not None:
                    self._add(
                        "CWL117", function, clause, "the loop submits the same action once more"
                    )
        if node.finalbody and exits(node.finalbody) & {"return", "break", "continue"}:
            self._add("CWL116", function, node.finalbody[0], "leaving from finally drops the error")

    def _answered(
        self,
        function: Function,
        node: ast.Try | ast.TryStar,
        clause: ast.ExceptHandler,
        named: set[str],
        calls: list[ast.Call],
    ) -> bool:
        """Whether a refusal that is not kept by name is dealt with all the same."""
        if node.orelse and exits(node.orelse) == {"raise"}:
            return True  # the refusal was expected, and going through is the error
        if function.node is None and clause.name is not None:
            # A script that prints the refusal tells the person who runs it.
            shown = [n for top in clause.body for n in ast.walk(top) if isinstance(n, ast.Call)]
            if any(clause.name in _names(n) for n in shown):
                return True
        if any("guard" in self._submit_kinds(call) for call in calls):
            return False
        if named == {"ApprovalRequired"}:
            # The run remembers what it waits for. The same call again goes on with it.
            asked = [(ast.dump(c.func), self._asked(c)) for c in calls]
            return all(
                any(
                    (ast.dump(c.func), self._asked(c)) == one and id(c) not in map(id, calls)
                    for c in self._roles.calls(function)
                    if c.lineno > clause.lineno
                )
                for one in asked
            )
        # In a test, asking for a refusal is the point.
        return function.name.startswith("test_") and function.module.file.name.startswith("test_")

    def _repeats(
        self, function: Function, node: ast.AST, calls: list[ast.Call]
    ) -> ast.For | ast.AsyncFor | ast.While | None:
        """The loop that would run the same submit again, or ``None`` for a work list."""
        up = self._parent(function, node)
        while up is not None and not isinstance(up, (ast.For, ast.AsyncFor, ast.While)):
            if isinstance(up, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                return None
            up = self._parent(function, up)
        if not isinstance(up, (ast.For, ast.AsyncFor, ast.While)):
            return None
        fresh = self._work(up)
        for call in calls:
            if "guard" in self._submit_kinds(call):
                if not _names(call) & fresh:
                    return up
            elif self._is_retry(call, up):
                return up
        return None

    def _work(self, up: ast.For | ast.AsyncFor | ast.While) -> set[str]:
        """The names that hold the next piece of work each time round the loop."""
        fresh: set[str] = set()
        if not isinstance(up, ast.While) and not self._counts(up.iter):
            fresh |= _names(up.target)
        takes = {"pop", "popleft", "get", "get_nowait", "next"}
        changed = True
        while changed:
            before = len(fresh)
            for item in ast.walk(up):
                if isinstance(item, (ast.Assign, ast.NamedExpr)):
                    value = item.value
                    taken = isinstance(value, ast.Call) and any(
                        last(v) in takes for v in self._values(value.func)
                    )
                    if taken or _names(value) & fresh:
                        targets = item.targets if isinstance(item, ast.Assign) else [item.target]
                        for target in targets:
                            fresh |= _names(target)
            changed = len(fresh) > before
        return fresh

    def _dispatched_again(self, function: Function, call: ast.Call) -> None:
        """``dispatch`` answers and does not raise, so its retry loop needs no ``except``."""
        if not self._dispatches(call):
            return
        up = self._parent(function, call)
        while up is not None and not isinstance(up, (ast.For, ast.AsyncFor, ast.While)):
            if isinstance(up, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.Try)):
                return  # a try is looked at with its clauses
            up = self._parent(function, up)
        if up is None or not (isinstance(up, ast.While) or self._counts(up.iter)):
            return
        if self._is_retry(call, up):
            self._add("CWL117", function, call, "the loop sends the same call under a new key")

    def _counts(self, items: ast.expr) -> bool:
        """Whether a loop over ``items`` counts, and is not a list of work."""
        if isinstance(items, (ast.Tuple, ast.List)):
            return all(isinstance(e, ast.Constant) and _is_number(e.value) for e in items.elts)
        return isinstance(items, ast.Call) and bool(
            self._values(items.func) & {"builtins.range", "itertools.count"}
        )

    def _suppressed(self, function: Function, node: ast.With | ast.AsyncWith) -> None:
        for item in node.items:
            call = item.context_expr
            if not isinstance(call, ast.Call):
                continue
            if "contextlib.suppress" not in self._values(call.func):
                continue
            names = {last(v) for arg in call.args for v in self._values(arg)}
            if names & (_BROAD | _REFUSALS) and self._submits_in(function, node.body):
                self._add("CWL116", function, node, "suppress() drops the refusal")
            if function in self._roles.inside and self._touching(function, node.body):
                self._add("CWL118", function, node, "suppress() hides a failed call")

    def _retry_decorator(self, function: Function) -> None:
        kinds = self._submitting(function)
        if not kinds:
            return
        turns = self._turns(function.nodes, set())
        if "guard" not in kinds and not any(
            self._new_key(call, turns)
            for call in self._roles.calls(function)
            if self._is_submit(call)
        ):
            return  # the same key each time
        for expr in getattr(function.node, "decorator_list", []):
            target = expr.func if isinstance(expr, ast.Call) else expr
            if not any(
                v.split(".")[0] in ("tenacity", "backoff", "retry", "retrying", "stamina")
                or last(v) in ("retry", "retries", "with_retry", "on_exception")
                for v in self._values(target)
            ):
                continue
            errors = {
                last(v)
                for inner in ast.walk(expr)
                if isinstance(inner, (ast.Name, ast.Attribute))
                for v in self._values(inner)
                if last(v)[:1].isupper()
            }
            if not errors or errors & (_BROAD | {"OutcomeUnknown"}):
                self._add("CWL117", function, expr, "this decorator submits the action again")

    # --- CWL118-119: honest failures inside a handler ----------------------

    def _touching(self, function: Function, nodes: Sequence[ast.AST]) -> list[ast.Call]:
        own = set(map(id, function.nodes))
        return [
            n
            for top in nodes
            for n in ast.walk(top)
            if isinstance(n, ast.Call) and id(n) in own and self._roles.touches_outside(n)
        ]

    def _swallowed_errors(self, function: Function) -> None:
        roles = self._roles.roles.get(function, set())
        for node in function.nodes:
            if not isinstance(node, (ast.Try, ast.TryStar)):
                continue
            outside = bool(self._touching(function, node.body))
            for clause in node.handlers:
                broad = bool(self._caught(clause) & _BROAD)
                if self._turns_into_success(function, clause, roles, outside or broad):
                    self._add(
                        "CWL118", function, clause, "a failure here can be reported as success"
                    )
            if outside and exits(node.finalbody) & {"return", "break", "continue"}:
                self._add(
                    "CWL118", function, node.finalbody[0], "leaving from finally drops the error"
                )

    def _turns_into_success(
        self, function: Function, clause: ast.ExceptHandler, roles: set[Role], serious: bool
    ) -> bool:
        returns = [n for top in clause.body for n in wraps(top) if isinstance(n, ast.Return)]
        for item in returns:
            value = item.value
            says = value.value if isinstance(value, ast.Constant) else ...
            made = self._values(value) if value is not None else frozenset()
            if any(is_causeway(v, "CapabilityResult", "Fact") for v in made):
                return True
            if roles & {Role.VERIFIER} and says is not False:
                return True
            if roles & {Role.RECONCILER} and says is not None and value is not None:
                return True  # "could not ask" is None, never True or False
            if roles & {Role.HANDLER}:
                return True
            if not roles and serious and (value is None or says is None or says is True):
                return True
        if not serious or roles == {Role.PROVIDER}:
            return False
        return bool(exits(clause.body) & {"fall", "continue", "break"})

    def _unproven(self, function: Function) -> None:
        replies = self._reply_names(function)
        for node in function.nodes:
            if not isinstance(node, ast.Raise) or node.exc is None:
                continue
            made = self._values(node.exc)
            if not any(is_causeway(v, "NotExecuted") or v.startswith("?NotExec") for v in made):
                continue
            problem = self._why_unproven(function, node, replies)
            if problem:
                self._add("CWL119", function, node, problem)

    def _reply_names(self, function: Function) -> set[str]:
        """Names holding something another system answered."""
        names: set[str] = set()
        changed = True
        while changed:
            before = len(names)
            for node in function.nodes:
                if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
                    if node.value is None:
                        continue
                    if self._touching(function, [node.value]) or _names(node.value) & names:
                        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                        for target in targets:
                            names |= _names(target)
                if isinstance(node, (ast.With, ast.AsyncWith)):
                    for item in node.items:
                        if item.optional_vars and self._touching(function, [item.context_expr]):
                            names |= _names(item.optional_vars)
            changed = len(names) > before
        return names

    def _why_unproven(self, function: Function, node: ast.Raise, replies: set[str]) -> str | None:
        tests: list[tuple[ast.expr, bool]] = []
        child: ast.AST = node
        up = self._parent(function, node)
        excluded: set[int] = set()
        while up is not None and up is not function.node:
            if isinstance(up, ast.If):
                negated = child in up.orelse
                tests.append((up.test, negated))
                skipped = up.body if negated else up.orelse
                excluded |= {id(n) for top in skipped for n in ast.walk(top)}
            if isinstance(up, ast.ExceptHandler):
                attempt = self._parent(function, up)
                assert isinstance(attempt, (ast.Try, ast.TryStar))
                caught = self._caught(up)
                changes = any(
                    self._roles.may_change(c) for c in self._touching(function, attempt.body)
                )
                timed_out = any("Timeout" in c for c in caught - _NEVER_CONNECTED)
                if (changes or timed_out) and not caught <= _NEVER_CONNECTED:
                    known = replies | ({up.name} if up.name else set())
                    if not any(self._proves(function, t, n, known) for t, n in tests):
                        return "the call was made, and this error does not say it had no effect"
                excluded |= {id(n) for n in ast.walk(attempt)}
            child, up = up, self._parent(function, up)
        for call in self._roles.calls(function):
            if id(call) in excluded or call.lineno >= node.lineno:
                continue
            if (
                self._touching(function, [call])
                and self._roles.may_change(call)
                and not any(self._proves(function, t, n, replies) for t, n in tests)
            ):
                return f"the call on line {call.lineno} may already have taken effect"
        return None

    def _proves(self, function: Function, test: ast.expr, negated: bool, replies: set[str]) -> bool:
        """Whether ``test`` shows that the other system said it refused.

        Only a positive match counts, such as ``status == 409``. "Not OK" also covers a
        server that failed half way through.
        """
        if negated:
            return False
        if isinstance(test, ast.BoolOp):
            parts = [self._proves(function, v, False, replies) for v in test.values]
            return any(parts) if isinstance(test.op, ast.And) else all(parts)
        if isinstance(test, ast.UnaryOp):
            return False
        if not _names(test) & replies and not self._touching(function, [test]):
            return False
        if isinstance(test, ast.Compare):
            if any(isinstance(op, (ast.NotEq, ast.NotIn, ast.IsNot)) for op in test.ops):
                return False
            numbers = [
                n.value
                for n in ast.walk(test)
                if isinstance(n, ast.Constant) and isinstance(n.value, int)
            ]
            if any(isinstance(op, (ast.Eq, ast.In)) for op in test.ops):
                return all(n < 500 for n in numbers)
            upper = any(isinstance(op, (ast.Lt, ast.LtE)) for op in test.ops)
            status = any(100 <= n < 600 for n in numbers)
            return not status or (upper and max(numbers) <= 500)
        return True

    # --- CWL121: callbacks that do not look --------------------------------

    def _constant_answer(self, function: Function) -> None:
        """A verifier or reconciler with one answer for everything.

        "I cannot tell" is honest in a reconciler. "No" is what lets a payment go out
        twice, so there a call that nobody reads the answer of is no excuse.
        """
        roles = self._roles.roles.get(function, set()) & {Role.VERIFIER, Role.RECONCILER}
        if not roles or function.node is None:
            return
        answers = self._answers(function)
        if answers is None or len(answers) != 1:
            return
        (answer,) = answers
        sure = isinstance(answer, bool)
        if Role.VERIFIER not in roles and not sure:
            return
        never = Role.RECONCILER in roles and answer is False
        if any(isinstance(n, (ast.Raise, ast.Assert)) for n in function.nodes):
            return
        asks = any(
            isinstance(n, ast.Subscript) or (isinstance(n, ast.Call) and not self._is_log(n))
            for n in function.nodes
        )
        if asks and not never:
            return  # what it calls may raise, and then the answer is not this one
        what = "reconciler" if Role.RECONCILER in roles else "verifier"
        self._add("CWL121", function, function.node, f"this {what} always answers {answer!r}")

    def _answers(self, function: Function) -> set[object] | None:
        """Every constant ``function`` can return, or ``None`` if one is worked out."""
        if isinstance(function.node, ast.Lambda):
            return self._constants(function.node.body, function.scope)
        found: set[object] = set()
        for node in function.nodes:
            if isinstance(node, (ast.Yield, ast.YieldFrom)):
                return None
            if isinstance(node, ast.Return):
                said = self._constants(node.value, function.scope) if node.value else {None}
                if said is None:
                    return None
                found |= said
        body = getattr(function.node, "body", [])
        return found | {None} if "fall" in exits(body) else found

    def _constants(self, expr: ast.expr, scope: Scope, depth: int = 0) -> set[object] | None:
        parts: list[set[object] | None]
        match expr:
            case ast.Constant():
                return {expr.value}
            case ast.IfExp():
                parts = [self._constants(e, scope, depth) for e in (expr.body, expr.orelse)]
            case ast.UnaryOp(op=ast.Not()):
                said = self._constants(expr.operand, scope, depth)
                return None if said is None else {not value for value in said}
            case ast.Name() if depth < 4:
                bound = scope.find(expr.id) or []
                parts = [
                    self._constants(b.expr, b.scope, depth + 1)
                    if b.kind == "expr" and b.expr is not None and b.scope is not None
                    else None
                    for b in bound
                    if b.kind != "annotation"
                ]
            case _:
                return None
        known = [part for part in parts if part is not None]
        return set().union(*known) if parts and len(known) == len(parts) else None

    # --- CWL122 and CWL123: where text goes --------------------------------

    def _unsafe_text(self) -> None:
        """Follow local names and helper arguments. A stored value can escape this check."""
        text = self._text_arguments()
        for rule in ("CWL122", "CWL123"):
            names: dict[Function, set[str]] = {}
            seeds: dict[Function, set[ast.AST]] = {}
            todo = []
            for function in self._project.functions.values():
                sources = {
                    node for node in function.nodes
                    if self._text_source(node, rule, text[function])
                }
                if sources:
                    todo.append(function)
                names[function] = set()
                seeds[function] = sources
            while todo:
                function = todo.pop()
                local, found = names[function], seeds[function]
                before = -1
                while before != len(local):
                    before = len(local)
                    for node in function.nodes:
                        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
                            if node.value is None or not self._contains(node.value, local, found):
                                continue
                            targets = (node.targets if isinstance(node, ast.Assign)
                                       else [node.target])
                            local.update(t.id for t in targets if isinstance(t, ast.Name))
                for call in self._roles.calls(function):
                    for target in self._roles.targets(call):
                        for index, param in enumerate(target.params):
                            given = argument(call, param.arg, index)
                            if given is not None and self._contains(given, local, found):
                                self._pass_on(target, names, {param.arg}, todo)
            for function, local in names.items():
                if local or seeds[function]:
                    self._text_sinks(function, rule, local, seeds[function])

    def _text_arguments(self) -> dict[Function, set[str]]:
        """Use the text names of every handler that reaches this function.

        If we cannot place the function or read its argument list, use all known
        text names so that an uncertain match still gives a finding.
        """
        specs: dict[ast.Call, str | None] = {}
        for function in self._project.functions.values():
            for call in self._roles.calls(function):
                if not any(is_causeway(v, "ArgumentSpec") for v in self._values(call.func)):
                    continue
                specs[call] = None
                text = argument(call, "text", 9)
                if text is None or (isinstance(text, ast.Constant) and text.value is None):
                    continue
                key = argument(call, "name", 0)
                if key is not None:
                    specs[call] = self._project.text(key, function.scope)

        all_text = {name for name in specs.values() if name is not None}
        by_function: dict[Function, set[str]] = {}
        for call, handlers in self._roles.handlers.items():
            names = self._declared_text(call, specs, all_text)
            for handler in handlers:
                by_function.setdefault(handler, set()).update(names)
        return {f: by_function.get(f, all_text) for f in self._project.functions.values()}

    def _declared_text(
        self, call: ast.Call, specs: Mapping[ast.Call, str | None], unknown: set[str]
    ) -> set[str]:
        """Read a tuple of arguments, following local names to their declarations."""
        names: set[str] = set()
        pending = [argument(call, "arguments", 6)]
        seen: set[ast.expr] = set()
        while pending:
            expr = pending.pop()
            if expr is None or expr in seen:
                return unknown
            seen.add(expr)
            if isinstance(expr, ast.Call) and expr in specs:
                if name := specs[expr]:
                    names.add(name)
            elif isinstance(expr, (ast.Tuple, ast.List)):
                pending.extend(expr.elts)
            elif isinstance(expr, ast.Name):
                bindings = self._project.scope_at[expr].find(expr.id) or []
                values = [b.expr for b in bindings if b.kind != "annotation"]
                pending.extend(values or [None])
            else:
                return unknown
        return names

    def _text_source(self, node: ast.AST, rule: str, text: set[str]) -> bool:
        if rule == "CWL122":
            return isinstance(node, ast.Attribute) and node.attr == "text" and any(
                v.endswith((".complete().text", "ModelReply().text")) for v in self._values(node)
            )
        if not text:
            return False
        if isinstance(node, ast.Subscript):
            base, key = node.value, node.slice
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
              and node.func.attr == "get" and node.args):
            base, key = node.func.value, node.args[0]
        else:
            return False
        return any(v.endswith(".arguments") for v in self._values(base)) and (
            self._project.text(key, self._project.scope_at[node]) in text
        )

    def _contains(self, expr: ast.AST, names: set[str], sources: set[ast.AST]) -> bool:
        if expr in sources or (isinstance(expr, ast.Name) and expr.id in names):
            return True
        if isinstance(expr, ast.Compare) or (
            isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not)
        ):
            return False
        if isinstance(expr, ast.Call):
            if isinstance(expr.func, ast.Attribute) and expr.func.attr == "say":
                return False
            calls = self._values(expr.func)
            if calls and calls <= _MEASURES:
                return False
        return any(self._contains(child, names, sources) for child in ast.iter_child_nodes(expr))

    def _text_sinks(
        self, function: Function, rule: str, names: set[str], sources: set[ast.AST]
    ) -> None:
        for call in self._roles.calls(function):
            values = self._values(call.func)
            methods = {last(value) for value in values}
            given = [*call.args, *(kw.value for kw in call.keywords)]
            if rule == "CWL122":
                if not (
                    methods & {"print", "Response", "JSONResponse", "HttpResponse", "jsonify",
                               "PlainTextResponse", "HTMLResponse", "write", "send_text"}
                    or self._roles.touches_outside(call)
                ):
                    continue
                message = "this sends model text without run.say"
            else:
                if methods & {"execute", "executescript", "executemany", "query", "read_sql"}:
                    # A second argument of bound values is the safe way to do this.
                    given = call.args[:1] + [
                        k.value for k in call.keywords if k.arg in {"sql", "query", "statement"}
                    ]
                elif not any(
                    v in {"builtins.eval", "builtins.exec", "builtins.compile"}
                    or rule_for(v, self._project.outbound) == "CWL102"
                    for v in values
                ):
                    continue
                message = "this runs a text argument as code"
            if any(self._contains(value, names, sources) for value in given):
                self._add(rule, function, call, message)

    # --- CWL120: arguments in logs -----------------------------------------

    def _logged_arguments(self) -> None:
        objects: dict[Function, set[str]] = {}
        values: dict[Function, set[str]] = {}
        for function, roles in self._roles.roles.items():
            if function.name == "__init__":
                continue
            count = 2 if Role.HANDLER in roles else 1
            objects[function] = {p.arg for p in function.params[:count]}
        for function in self._roles.inside:
            for param in function.params:
                if param.annotation is not None:
                    outer = function.scope.parent or function.scope
                    hints = self._project.annotation(param.annotation, outer)
                    if any(is_causeway(v, "ActionIntent", "CredentialGrant") for v in hints):
                        objects.setdefault(function, set()).add(param.arg)
        todo = list(objects)
        while todo:
            function = todo.pop()
            whole, parts = objects.setdefault(function, set()), values.setdefault(function, set())
            self._spread(function, whole, parts)
            for inner in function.inner:
                local = set(inner.scope.names) | inner.scope.outward
                for node in inner.nodes:
                    if isinstance(node, ast.Nonlocal):
                        local.difference_update(node.names)
                for name, bindings in inner.scope.names.items():
                    for binding in bindings:
                        if binding.kind == "expr" and binding.scope is function.scope:
                            assert binding.expr is not None
                            if isinstance(binding.expr, ast.Name) and binding.expr.id in whole:
                                self._pass_on(inner, objects, {name}, todo)
                            elif self._carries(binding.expr, whole, parts):
                                self._pass_on(inner, values, {name}, todo)
                self._pass_on(inner, objects, whole - local, todo)
                self._pass_on(inner, values, parts - local, todo)
            for call in self._roles.calls(function):
                for target in self._roles.targets(call):
                    if target not in self._roles.inside:
                        continue
                    for index, param in enumerate(target.params):
                        given = argument(call, param.arg, index)
                        if given is None:
                            continue
                        if isinstance(given, ast.Name) and given.id in whole:
                            self._pass_on(target, objects, {param.arg}, todo)
                        elif self._carries(given, whole, parts):
                            self._pass_on(target, values, {param.arg}, todo)
        for function in sorted(set(objects) | set(values), key=lambda f: f.ref):
            whole, parts = objects.get(function, set()), values.get(function, set())
            for call in self._roles.calls(function):
                if self._is_log(call) and any(
                    self._carries(a, whole, parts)
                    for a in (*call.args, *(k.value for k in call.keywords))
                ):
                    self._add("CWL120", function, call, "this writes action arguments to a log")

    @staticmethod
    def _pass_on(
        target: Function, table: dict[Function, set[str]], names: set[str], todo: list[Function]
    ) -> None:
        have = table.setdefault(target, set())
        if not names <= have:
            have |= names
            todo.append(target)

    def _spread(self, function: Function, whole: set[str], parts: set[str]) -> None:
        changed = True
        while changed:
            before = len(whole) + len(parts)
            for node in function.nodes:
                if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
                    if node.value is None:
                        continue
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    names = {
                        n for t in targets if not isinstance(t, ast.Attribute) for n in _names(t)
                    }
                    if isinstance(node.value, ast.Name) and node.value.id in whole:
                        whole |= names
                    elif self._carries(node.value, whole, parts):
                        parts |= names
                if isinstance(node, (ast.For, ast.AsyncFor)) and self._carries(
                    node.iter, whole, parts
                ):
                    parts |= _names(node.target)
            changed = len(whole) + len(parts) > before

    def _carries(self, expr: ast.AST, whole: set[str], parts: set[str]) -> bool:
        """Whether the value of ``expr`` contains an argument of the action."""
        if isinstance(expr, ast.Name):
            return expr.id in whole or expr.id in parts
        if isinstance(expr, ast.Attribute):
            if isinstance(expr.value, ast.Name) and expr.value.id in whole:
                return expr.attr not in _SAFE_FIELDS
            return self._carries(expr.value, whole, parts)
        if isinstance(expr, ast.Compare):
            return False
        if isinstance(expr, ast.Call):
            on_value = isinstance(expr.func, ast.Attribute) and self._carries(
                expr.func.value, whole, parts
            )
            if on_value:
                return True
            if not any(last(v) in _COPIES for v in self._values(expr.func)):
                return False  # a reply or a count, not the argument itself
            return any(
                self._carries(a, whole, parts)
                for a in (*expr.args, *(k.value for k in expr.keywords))
            )
        return any(self._carries(child, whole, parts) for child in ast.iter_child_nodes(expr))

    def _is_log(self, call: ast.Call) -> bool:
        for value in self._values(call.func):
            if value in _LOG_SINKS or value.split(".")[0] in ("structlog", "loguru"):
                return True
            if last(value) in _LOG_METHODS:
                if value.startswith("logging."):
                    return True
                owner = last(value.rsplit(".", 1)[0]).lower().strip("_")
                if "." in value and owner.endswith(("log", "logger")):
                    return True
        return False


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _names(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _on_self(node: ast.Attribute) -> bool:
    return isinstance(node.value, ast.Name) and node.value.id in ("self", "cls")


def _show(value: str) -> str:
    """A resolved name as a reader would write it."""
    return re.sub(r"^\?|\(\)|\[\]", "", value)

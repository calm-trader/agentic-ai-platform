"""The source rules, CWL101 to CWL120."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path

from .catalogue import AUTHORITY_TYPES, DYNAMIC, finding, rule_for
from .flow import exits, handles, wraps
from .project import Function, Module, Project, Values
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

_SKIP_FOLDERS = frozenset(
    {"__pycache__", "node_modules", "site-packages", "venv", ".venv", "build", "dist"}
)
_OPAQUE_FILES = (".ipynb", ".pyx", ".so", ".pyd", ".dll", ".pyz")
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
    {"create_action", "move_action", "begin_action", "save_approval", "add_vote", "spend"}
)
_SUBMITS = frozenset({"submit", "resume", "invoke", "invoke_tool"})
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
_COPIES = frozenset(
    {"str", "repr", "dict", "list", "tuple", "set", "sorted", "format", "int", "float", "vars"}
    | {"dumps", "copy", "deepcopy", "asdict", "Decimal", "pformat", "getattr", "ascii", "bytes"}
    | {"values", "items", "encode", "join", "iter", "next", "zip", "map", "filter", "reversed"}
)


def lint_paths(
    paths: Iterable[str | Path], *, extra_outbound: dict[str, str] | None = None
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
        root = Path(path)
        files = find_python_files(root, found)
        if not files:
            found.append(finding("CWL001", str(path), 0, "no Python file was found here"))
        for file in files:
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
    found.extend(_Checker(project).run())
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


def find_python_files(root: Path, found: list[Finding]) -> list[Path]:
    """Python files below ``root``. Notes in ``found`` what it had to leave unread."""
    if root.is_file():
        return [root]
    files: list[Path] = []
    for item in sorted(root.rglob("*")):
        parts = item.relative_to(root).parts
        if any(p in _SKIP_FOLDERS or p.startswith(".") for p in parts[:-1]):
            continue
        if item.suffix in (".py", ".pyw") and item.is_file():
            files.append(item)
        elif item.suffix in _OPAQUE_FILES:
            found.append(finding("CWL004", item.as_posix(), 0, "this file was not checked"))
        elif item.is_symlink() and item.is_dir():
            found.append(finding("CWL004", item.as_posix(), 0, "this linked folder was not read"))
    return files


class _Checker:
    """Runs every source rule over a loaded project."""

    def __init__(self, project: Project) -> None:
        self._project = project
        self._roles = Roles(project)
        self._found: list[Finding] = []
        self._submits: dict[Function, bool] = {}
        self._store_files = self._find_store_files()

    def run(self) -> list[Finding]:
        for function in self._project.functions.values():
            inside = function in self._roles.inside
            self._everywhere(function)
            self._refusals(function)
            if inside:
                self._swallowed_errors(function)
                self._unproven(function)
            else:
                self._outside(function)
        self._logged_arguments()
        return self._found

    def _add(self, rule: str, function: Function, node: ast.AST, message: str) -> None:
        line = getattr(node, "lineno", 1)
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

    def _submitting(self, function: Function) -> bool:
        """Whether calling this function may submit an action."""
        if function not in self._submits:
            self._submits[function] = False
            self._submits[function] = any(
                self._is_submit(call) for call in self._roles.calls(function)
            )
        return self._submits[function]

    def _is_submit(self, call: ast.Call) -> bool:
        for value in self._values(call.func):
            if last(value) in _SUBMITS and "." in value and value[0] != "@":
                owner = value.rsplit(".", 1)[0]
                word = last(owner).lower().strip("_")
                if not (word.endswith(("executor", "pool")) or owner.startswith("concurrent.")):
                    return True
        return any(self._submitting(target) for target in self._roles.targets(call))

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
        self._retry_decorator(function)

    def _refusal_clauses(
        self, function: Function, node: ast.Try | ast.TryStar, calls: list[ast.Call]
    ) -> None:
        settled: set[str] = set()
        for clause in node.handlers:
            caught = self._caught(clause)
            broad = bool(caught & _BROAD) and not ({"CausewayError"} | _BROAD) & settled
            broad = broad and not settled >= _REFUSALS
            named = caught & _REFUSALS - settled
            unknown = ("OutcomeUnknown" in named) or (broad and "OutcomeUnknown" not in settled)
            settled |= caught
            if not broad and not named:
                continue
            shown = clause.type if clause.type is not None else clause
            what = ", ".join(sorted(named)) or "every error"
            ways = exits(clause.body)
            if broad and ways - {"raise"}:
                self._add("CWL116", function, clause, "this hides refusals and unknown outcomes")
            elif named and not broad:
                kept = clause.name is not None and handles(clause.body, clause.name)
                if (ways - {"raise"}) and not kept:
                    self._add("CWL116", function, shown, f"{what} is caught and dropped")
            if unknown:
                again = self._submits_in(function, clause.body)
                loop = self._repeats(function, node, calls) if ways & {"fall", "continue"} else None
                if again:
                    self._add("CWL117", function, again[0], "the action is submitted again here")
                elif loop is not None:
                    self._add(
                        "CWL117", function, clause, "the loop submits the same action once more"
                    )
        if node.finalbody and exits(node.finalbody) & {"return", "break", "continue"}:
            self._add("CWL116", function, node.finalbody[0], "leaving from finally drops the error")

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
        fresh: set[str] = set()
        if not isinstance(up, ast.While):
            counting = isinstance(up.iter, ast.Call) and bool(
                self._values(up.iter.func) & {"builtins.range", "itertools.count"}
            )
            if not counting:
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
        if all(_names(call) & fresh for call in calls):
            return None
        return up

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
        if not self._submitting(function):
            return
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
            for inner in function.inner:  # a closure sees the names around it
                self._pass_on(inner, objects, objects.get(function, set()), todo)
                self._pass_on(inner, values, values.get(function, set()), todo)
            whole, parts = objects.get(function, set()), values.setdefault(function, set())
            self._spread(function, whole, parts)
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


def _names(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _on_self(node: ast.Attribute) -> bool:
    return isinstance(node.value, ast.Name) and node.value.id in ("self", "cls")


def _show(value: str) -> str:
    """A resolved name as a reader would write it."""
    return re.sub(r"^\?|\(\)|\[\]", "", value)

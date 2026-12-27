"""Works out which code is inside a handler, and what that code can reach.

"Inside" means: named as ``handler``, ``verifier`` or ``reconciler`` in a
``Capability(...)`` call, or a method of a FactProvider class, or called by code that
is. When the reader cannot follow how a handler was named, the function is treated
as outside, so a failure here shows up as an extra finding.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Iterator
from enum import StrEnum

from .catalogue import rule_for
from .project import Class, Function, Project, Scope, Values

CALLBACKS = ("handler", "verifier", "reconciler")
_HANDLER_POSITION = 7
"""Where ``handler`` sits when ``Capability`` is called with positional arguments."""

_READ_VERBS = ("get", "head", "options", "list", "describe", "read", "select", "query", "fetch")
_QUIET = ("close", "aclose", "quit", "ping", "rollback", "disconnect", "settimeout", "__e")
"""Housekeeping on a connection, which leaves nothing behind in the other system."""
_SQL_WRITES = (
    *("INSERT ", "UPDATE ", "DELETE ", "MERGE ", "DROP ", "CREATE ", "ALTER ", "TRUNCATE "),
    *("CALL ", "EXEC ", "EXECUTE ", "GRANT ", "REPLACE "),
)
_CLIENT_MAKERS = frozenset(
    {"client", "resource", "connect", "create_engine", "create_async_engine", "session", "from_url"}
    | {"create_pool", "engine_from_config", "from_env", "from_service_account_json", "build"}
    | {"cursor", "begin", "collection", "bucket", "blob", "table", "transaction", "get_paginator"}
)
_SENDING = frozenset(
    {"post", "put", "patch", "delete", "send", "send_message", "request", "execute", "publish"}
    | {"executemany", "commit", "transfer", "submit_order", "upload", "sendmail", "insert_one"}
)


class Role(StrEnum):
    """What the platform calls this function as."""

    HANDLER = "handler"
    VERIFIER = "verifier"
    RECONCILER = "reconciler"
    PROVIDER = "fact provider"


def last(value: str) -> str:
    """The final name in a resolved value, without call brackets."""
    return value.replace("()", "").replace("[]", "").rsplit(".", 1)[-1].lstrip("?")


def is_causeway(value: str, *names: str) -> bool:
    """Whether ``value`` is one of these platform names, and not a lookalike."""
    return value.startswith("causeway") and last(value) in names


class Roles:
    """Roles and reachability over a whole project."""

    def __init__(self, project: Project) -> None:
        self.project = project
        self.roles: dict[Function, set[Role]] = {}
        self.handlers: dict[ast.Call, set[Function]] = {}
        self._calls: dict[Function, list[ast.Call]] = {}
        self._targets: dict[ast.Call, frozenset[Function]] = {}
        self._callers: dict[Function, list[tuple[ast.Call, Function]]] = {}
        for function in list(project.functions.values()):
            calls = [n for n in function.nodes if isinstance(n, ast.Call)]
            self._calls[function] = calls
            for call in calls:
                targets = self._find_targets(call)
                self._targets[call] = targets
                for target in targets:
                    self._callers.setdefault(target, []).append((call, function))
        self._find_roles()
        self.inside = self._reach(set(self.roles))
        self._add_constructors()
        self._outbound: dict[Function, dict[str, str]] = {}
        self._effects: dict[Function, bool] = {}

    # --- calls -------------------------------------------------------------

    def calls(self, function: Function) -> list[ast.Call]:
        """Calls in the function's own body."""
        return self._calls[function]

    def targets(self, call: ast.Call) -> frozenset[Function]:
        """The project functions a call may run."""
        return self._targets.get(call, frozenset())

    def values(self, node: ast.expr) -> Values:
        """Resolve a node in the scope it was read in."""
        scope = self.project.scope_at.get(node)
        return self.project.resolve(node, scope) if scope is not None else frozenset()

    def _find_targets(self, call: ast.Call) -> frozenset[Function]:
        return frozenset(f for value in self.values(call.func) for f in self.functions_of(value))

    def functions_of(self, value: str) -> Iterator[Function]:
        """The functions run by calling ``value``."""
        project = self.project
        if value in project.functions:
            if project.functions[value].node is not None:
                yield project.functions[value]
        elif value in project.classes:
            yield from self._method(project.classes[value], "__init__")
        elif value.endswith("()") and value[:-2] in project.classes:
            yield from self._method(project.classes[value[:-2]], "__call__")

    def _method(self, cls: Class, name: str) -> Iterator[Function]:
        for value in self.project.attribute(f"{cls.ref}()", name, cls.module):
            if value in self.project.functions:
                yield self.project.functions[value]

    # --- roles -------------------------------------------------------------

    def _find_roles(self) -> None:
        for function, calls in self._calls.items():
            for call in calls:
                if not any(is_causeway(v, "Capability") for v in self.values(call.func)):
                    continue
                for name in CALLBACKS:
                    expr = argument(call, name, _HANDLER_POSITION if name == "handler" else None)
                    if expr is not None:
                        callbacks = set(self._callbacks(expr, function.scope, set()))
                        for callback in callbacks:
                            self.roles.setdefault(callback, set()).add(Role(name))
                        if name == "handler":
                            self.handlers[call] = self._reach(callbacks)
        for cls in self.project.classes.values():
            if self._is_provider(cls):
                for name in ("fetch", "names", "__init__"):
                    if name in cls.methods:
                        self.roles.setdefault(cls.methods[name], set()).add(Role.PROVIDER)

    def _callbacks(
        self, expr: ast.expr, scope: Scope, seen: set[tuple[Function, str]]
    ) -> Iterator[Function]:
        for value in self.project.resolve(expr, self.project.scope_at.get(expr, scope)):
            yield from self.functions_of(value)
        if isinstance(expr, ast.Call):
            # ``handler=audited(release)`` or ``partial(release, client)``.
            for inner in (*expr.args, *(k.value for k in expr.keywords)):
                yield from self._callbacks(inner, scope, seen)
        if isinstance(expr, ast.Name):
            # ``def build(id, handler): return Capability(..., handler=handler)``.
            owner = scope.function
            names = [p.arg for p in owner.params] if owner is not None else []
            if owner is None or expr.id not in names or (owner, expr.id) in seen:
                return
            seen.add((owner, expr.id))
            for call, caller in self._callers.get(owner, []):
                given = argument(call, expr.id, names.index(expr.id))
                if given is not None:
                    yield from self._callbacks(given, caller.scope, seen)

    def _is_provider(self, cls: Class) -> bool:
        if any(is_causeway(base, "FactProvider") for base in self.project.bases(cls)):
            return True
        # FactProvider is a Protocol, so most providers never name it. Two methods of
        # the right name are not enough: the signature must use the platform's types.
        fetch = cls.methods.get("fetch")
        has_names = "names" in cls.methods or "names" in cls.fields
        if fetch is None or not has_names or not fetch.params:
            return False
        hint = fetch.params[0].annotation
        if hint is None:
            return False
        outer = cls.scope
        return any(is_causeway(v, "FactRequest") for v in self.project.annotation(hint, outer))

    # --- reachability ------------------------------------------------------

    def _edges(self, function: Function, *, nested: bool) -> set[Function]:
        found = set(function.inner) if nested else set()
        for call in self._calls[function]:
            found |= self._targets[call]
            if self._only_declares(call, function):
                continue  # naming a handler is not running it
            for inner in (*call.args, *(k.value for k in call.keywords)):
                for value in self.values(inner):  # map(send, rows), pool.submit(send)
                    if value in self.project.functions:
                        found.add(self.project.functions[value])
        found.discard(function)
        return {f for f in found if f.node is not None}

    def _only_declares(self, call: ast.Call, function: Function) -> bool:
        node: ast.AST | None = call
        while isinstance(node, (ast.expr, ast.keyword)):
            if isinstance(node, ast.Call):
                values = self.values(node.func)
                if any(v.startswith(("causeway", "functools.partial")) for v in values):
                    return True
            node = function.module.parents.get(node)
        return False

    def _decorators(self, function: Function) -> set[Function]:
        found: set[Function] = set()
        for expr in getattr(function.node, "decorator_list", []):
            target = expr.func if isinstance(expr, ast.Call) else expr
            for value in self.values(target):
                maker = self.project.functions.get(value)
                if maker is not None and maker.node is not None:
                    found.update(maker.inner)  # only the wrapper runs with the handler
        return found

    def _reach(self, start: set[Function], *, nested: bool = True) -> set[Function]:
        seen: set[Function] = set()
        todo = list(start)
        while todo:
            function = todo.pop()
            if function in seen:
                continue
            seen.add(function)
            todo.extend(self._edges(function, nested=nested) | self._decorators(function))
        return seen

    def _add_constructors(self) -> None:
        """The constructor of a client class whose methods a handler uses counts too."""
        for cls in self.project.classes.values():
            init = cls.methods.get("__init__")
            if (
                init is not None
                and init not in self.inside
                and any(m in self.inside for m in cls.methods.values())
            ):
                self.inside |= self._reach({init})

    # --- effects -----------------------------------------------------------

    def outbound_calls(self, function: Function) -> Iterator[tuple[ast.Call, str, str]]:
        """``(call, rule, name)`` for each call into a listed library."""
        for call in self._calls[function]:
            for value in sorted(self.values(call.func)):
                rule = rule_for(value, self.project.outbound)
                if rule is not None and not is_harmless(value):
                    yield call, rule, value
                    break

    def reaches(self, function: Function) -> dict[str, str]:
        """Rule to library name for outbound use anywhere below ``function``.

        Building a client is not counted: an app may construct an adapter and hand
        it to its handlers. Using one is.
        """
        if function not in self._outbound:
            found: dict[str, str] = {}
            for below in sorted(self._reach({function}, nested=False), key=lambda f: f.ref):
                for _, rule, name in self.outbound_calls(below):
                    if not makes_client(name):
                        found.setdefault(rule, name)
            self._outbound[function] = found
        return self._outbound[function]

    def touches_outside(self, call: ast.Call) -> bool:
        """Whether a call inside a handler talks to another system."""
        values = self.values(call.func)
        for value in values:
            if (
                rule_for(value, self.project.outbound)
                and not is_harmless(value)
                and not makes_client(value)
            ):
                return True
            if self._sends_blind(value):
                return True
        return any(self.reaches(f) or self._sends(f) for f in self.targets(call))

    def _sends(self, function: Function) -> bool:
        if function not in self._effects:
            self._effects[function] = False
            self._effects[function] = any(
                self.touches_outside(call)
                for below in self._reach({function}, nested=False)
                for call in self._calls[below]
            )
        return self._effects[function]

    def may_change(self, call: ast.Call) -> bool:
        """Like ``touches_outside``, but a plain read leaves nothing behind."""
        if self._changes(call):
            return True
        below = self._reach(set(self.targets(call)), nested=False)
        return any(self._changes(c) for f in below for c in self._calls[f])

    def changes(self, functions: Iterable[Function]) -> tuple[Function, ast.Call, str] | None:
        """The first call at or below ``functions`` that may change another system."""
        for function in sorted(self._reach(set(functions)), key=lambda f: f.ref):
            for call in self._calls[function]:
                if name := self._changes(call):
                    return function, call, name
        return None

    def _changes(self, call: ast.Call) -> str:
        """The outside name this one call may change something through, or nothing."""
        for value in sorted(self.values(call.func)):
            listed = rule_for(value, self.project.outbound) is not None
            if listed and (is_harmless(value) or makes_client(value)):
                continue
            if (listed or self._sends_blind(value)) and self._writes(value, call):
                return value
        # ``pool.submit(requests.post, url)`` runs it as surely as a call does.
        for given in (*call.args, *(k.value for k in call.keywords)):
            if not isinstance(given, (ast.Name, ast.Attribute)):
                continue
            for value in sorted(self.values(given)):
                if (
                    rule_for(value, self.project.outbound) is not None
                    and "." in value
                    and not value.endswith("()")
                    and not is_harmless(value)
                    and not makes_client(value)
                    and not last(value).isupper()
                    and not last(value).startswith((*_READ_VERBS, *_QUIET))
                ):
                    return value
        return ""

    @staticmethod
    def _sends_blind(value: str) -> bool:
        """A client passed in without a type: judge by the verb."""
        return value.startswith("?") and "." in value and last(value) in _SENDING

    def _writes(self, value: str, call: ast.Call) -> bool:
        first = call.args[0] if call.args else None
        text = None
        if first is not None:
            text = self.project.text(first, self.project.scope_at[call])
        said = (text or "").strip().upper()
        if last(value).startswith((*_READ_VERBS, *_QUIET)):
            return said.startswith(_SQL_WRITES)  # ``client.query("DELETE ...")``
        if said in ("GET", "HEAD", "OPTIONS"):
            return False  # ``requests.request("GET", url)``
        return not (said.startswith("SELECT") and ";" not in said.rstrip("; \n"))


def argument(call: ast.Call, name: str, position: int | None) -> ast.expr | None:
    """An argument by keyword, or by position when nothing is unpacked before it."""
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    if position is None or position >= len(call.args):
        return None
    if any(isinstance(a, ast.Starred) for a in call.args[: position + 1]):
        return None
    return call.args[position]


def makes_client(value: str) -> bool:
    """Whether this call only builds a client object."""
    name = last(value)
    return name in _CLIENT_MAKERS or name[:1].isupper()


_PLAIN_TYPES = frozenset(
    {"Response", "Request", "Row", "Timeout", "Limits", "URL", "Headers", "CompletedProcess"}
    | {"ClientTimeout", "PreparedRequest", "Retry", "HTTPStatus", "codes"}
)
_PLAIN_CALLS = frozenset(
    {"socket.gethostname", "subprocess.list2cmdline", "sqlite3.register_adapter"}
)


def is_harmless(value: str) -> bool:
    """Data types, errors and constants of a listed library, which reach nothing."""
    if value in _PLAIN_CALLS:
        return True
    calls = value.split("()")
    if any(not makes_client(".".join(calls[: n + 1])) for n in range(len(calls) - 1)) and calls[-1]:
        return True  # ``requests.post().json``: the reply, not the client
    for part in value.replace("()", "").replace("[]", "").split(".")[1:]:
        if part in _PLAIN_TYPES or part.endswith(("Error", "Exception", "Timeout", "Expired")):
            return True
    return False

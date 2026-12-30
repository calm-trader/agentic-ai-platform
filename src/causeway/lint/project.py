"""Reads source files and answers "what does this name refer to?".

Nothing is imported or run. Every file is parsed, every scope gets a table of what
its names were bound to, and ``Project.resolve`` follows those bindings across files.

A resolved value is a string:

* ``requests.Session().post`` - an outside name; ``()`` means "the result of calling";
* ``@3.release`` - function ``release`` in the project's third file;
* ``@3.Client()`` - an instance of a class in that file;
* ``?guard.submit`` - a name whose origin the reader could not find.

One name may have several values, because the reader ignores the order of
assignments. It reports when it cannot keep them all.
"""

from __future__ import annotations

import ast
import builtins
import keyword
import unicodedata
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .catalogue import DYNAMIC, OUTBOUND, OUTBOUND_RULES, PLATFORM_NAMES, SHADOWABLE, rule_for

FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda
Values = frozenset[str]
NOTHING: Values = frozenset()
_BUILTINS = frozenset(dir(builtins))
_MAX_DEPTH = 60
_MAX_ROUNDS = 8
_MAX_VALUES = 24


@dataclass(eq=False)
class Module:
    """One parsed file."""

    index: int
    path: str
    file: Path
    source: str
    tree: ast.Module
    package: tuple[str, ...]
    """Dotted path from its import root, used for relative imports."""
    is_package: bool
    scope: Scope = field(init=False)
    parents: dict[ast.AST, ast.AST] = field(default_factory=dict)
    stars: list[str] = field(default_factory=list)

    @property
    def ref(self) -> str:
        return f"@{self.index}"


@dataclass(eq=False)
class Function:
    """A function, method or lambda, or the top level of a file."""

    ref: str
    name: str
    module: Module
    scope: Scope
    node: FunctionNode | None
    owner: Class | None = None
    outer: Function | None = None
    nodes: list[ast.AST] = field(default_factory=list)
    """Everything in its own body, without the bodies of nested functions."""
    inner: list[Function] = field(default_factory=list)

    @property
    def params(self) -> list[ast.arg]:
        """Positional and keyword parameters, without ``self`` or ``cls``."""
        if self.node is None:
            return []
        args = self.node.args
        found = [*args.posonlyargs, *args.args]
        if self.owner is not None and self.kind != "static":
            found = found[1:]
        return [*found, *args.kwonlyargs]

    @property
    def kind(self) -> str:
        """``static``, ``class`` or ``plain``."""
        if isinstance(self.node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names = {n.id for n in self.node.decorator_list if isinstance(n, ast.Name)}
            if "staticmethod" in names:
                return "static"
            if "classmethod" in names:
                return "class"
        return "plain"


@dataclass(eq=False)
class Class:
    """A class defined in the project."""

    ref: str
    name: str
    module: Module
    node: ast.ClassDef
    scope: Scope
    methods: dict[str, Function] = field(default_factory=dict)
    fields: dict[str, list[tuple[ast.expr, Scope, bool]]] = field(default_factory=dict)
    """Attribute name to (expression, scope, is_annotation)."""


@dataclass(frozen=True, slots=True)
class Binding:
    """One way a name got its value."""

    kind: str
    """expr, annotation, module, member, ref, self, cls, param or opaque."""
    expr: ast.expr | None = None
    scope: Scope | None = None
    text: str = ""
    extra: str = ""


@dataclass(eq=False)
class Scope:
    """A table of names, and where to look next."""

    module: Module
    parent: Scope | None
    is_class: bool = False
    function: Function | None = None
    names: dict[str, list[Binding]] = field(default_factory=dict)
    outward: set[str] = field(default_factory=set)
    """Names declared ``global`` or ``nonlocal``."""

    def bind(self, name: str, binding: Binding) -> None:
        target: Scope = self
        if name in self.outward:
            target = self.module.scope
        target.names.setdefault(name, []).append(binding)

    def find(self, name: str) -> list[Binding] | None:
        """The bindings of ``name``, by Python's scoping rules."""
        scope: Scope | None = self
        first = True
        while scope is not None:
            if (first or not scope.is_class) and name in scope.names:
                return scope.names[name]
            first = False
            scope = scope.parent
        return None


def imported_from(module: Module, node: ast.ImportFrom) -> str:
    """The absolute name in ``from X import``, with the dots worked out."""
    if not node.level:
        return node.module or ""
    package = list(module.package)
    drop = node.level - (1 if module.is_package else 0)
    package = package[: len(package) - drop] if drop else package
    return ".".join([*package, *([node.module] if node.module else [])])


def _import_name(name: str) -> bool:
    return (
        isinstance(name, str) and unicodedata.normalize("NFKC", name) == name
        and all(part.isidentifier() and not keyword.iskeyword(part) for part in name.split("."))
    )


class Project:
    """All the files of one run."""

    def __init__(self, extra_outbound: Mapping[str, str] | None = None) -> None:
        clients = {} if extra_outbound is None else dict(extra_outbound)
        for name, rule in clients.items():
            if not _import_name(name):
                raise ValueError(
                    f"extra_outbound[{name!r}]: invalid prefix: use a dotted Python import name"
                )
            if rule not in OUTBOUND_RULES:
                raise ValueError(
                    f"extra_outbound[{name!r}] is {rule!r}, not one of {', '.join(OUTBOUND_RULES)}"
                )
        self.incomplete: set[str] = set()
        self.modules: list[Module] = []
        self.functions: dict[str, Function] = {}
        self.classes: dict[str, Class] = {}
        self.scope_at: dict[ast.AST, Scope] = {}
        self.outbound = {**OUTBOUND, **clients}
        self._names: dict[str, list[Module]] = {}
        self._cache: dict[tuple[ast.expr, Scope], Values] = {}
        self._active: set[tuple[object, object]] = set()
        self._cut = False
        self._depth = 0
        self._round: dict[tuple[ast.expr, Scope], Values] = {}
        self._last: dict[tuple[ast.expr, Scope], Values] = {}

    # --- loading -----------------------------------------------------------

    def add(self, path: str, file: Path, source: str) -> Module:
        """Parse one file. Raises ``SyntaxError`` or ``ValueError`` when it cannot."""
        tree = ast.parse(source, filename=path)
        file = file.resolve()
        parts = [] if file.stem == "__init__" else [file.stem]
        folder = file.parent
        dotted = list(parts)
        while (folder / "__init__.py").exists():
            dotted.insert(0, folder.name)
            folder = folder.parent
        module = Module(
            index=len(self.modules),
            path=path,
            file=file,
            source=source,
            tree=tree,
            package=tuple(dotted),
            is_package=file.stem == "__init__",
        )
        self.modules.append(module)
        # The folders above the import root may be namespace packages, so
        # ``capabilities.claims.tools`` and ``claims.tools`` both find the file.
        name = list(dotted)
        self._names.setdefault(".".join(name), []).append(module)
        for _ in range(4):
            if not folder.name:
                break
            name.insert(0, folder.name)
            folder = folder.parent
            self._names.setdefault(".".join(name), []).append(module)
        module.scope = Scope(module, None)
        top = Function(module.ref, "<module>", module, module.scope, None)
        module.scope.function = top
        self.functions[top.ref] = top
        for parent in ast.walk(tree):
            for child in ast.iter_child_nodes(parent):
                module.parents[child] = parent
        _Reader(self, module, top).read(tree)
        return module

    # --- names -------------------------------------------------------------

    def find_module(self, dotted: str, near: Module) -> list[Module]:
        """The project files an absolute import could mean."""
        root = dotted.split(".", 1)[0]
        if root == "causeway":
            return []
        found = self._names.get(dotted, [])
        beside = [m for m in found if m.file.parent == near.file.parent]
        return beside or found

    def imported(self, dotted: str, near: Module) -> Values:
        """What ``import dotted`` gives."""
        local = frozenset(m.ref for m in self.find_module(dotted, near))
        root = dotted.split(".", 1)[0]
        if local and (not self._listed(dotted) or root in SHADOWABLE):
            return local
        return local | {dotted}

    def attribute(self, value: str, name: str, near: Module) -> Values:
        """What ``value.name`` refers to."""
        if name == "__call__" and value.removesuffix("()") not in self.classes:
            return frozenset({value})
        if value.startswith("@"):
            if value in self.functions and self.functions[value].node is None:
                return self._module_member(self.functions[value].module, name)
            if value.endswith("()") and value[:-2] in self.classes:
                return self._member(self.classes[value[:-2]], name, instance=True)
            if value in self.classes:
                return self._member(self.classes[value], name, instance=False)
            if value in self.functions and name in ("__wrapped__", "func"):
                return frozenset({value})
            return frozenset({f"{value}.{name}"})
        if value.endswith(".__dict__") and name in ("get", "pop"):
            return frozenset({f"{value}.{name}"})
        joined = f"{value}.{name}"
        if "?" not in value and "(" not in value:
            return self.imported(joined, near)
        return frozenset({joined})

    def _module_member(self, module: Module, name: str) -> Values:
        bindings = module.scope.names.get(name)
        if bindings:
            return self._bindings(bindings, name)
        if module.is_package:
            below = self.find_module(".".join((*module.package, name)), module)
            if below:
                return frozenset(m.ref for m in below)
        return self._from_stars(module, name) or frozenset({f"{module.ref}.{name}"})

    def _from_stars(self, module: Module, name: str) -> Values:
        found: set[str] = set()
        for source in module.stars:
            for value in self.imported(source, module):
                if value.startswith("@"):
                    other = self.functions[value].module
                    if other is not module and self._enter((other, name)):
                        try:
                            if name in other.scope.names or other.stars:
                                got = self._module_member(other, name)
                                found |= {v for v in got if v != f"{other.ref}.{name}"}
                        finally:
                            self._active.discard((other, name))
                else:
                    joined = f"{value}.{name}"
                    ours = value.startswith("causeway")
                    if name in PLATFORM_NAMES if ours else self._listed(joined):
                        found.add(joined)
        ours_only = frozenset(v for v in found if v.startswith("causeway"))
        return ours_only or frozenset(found)

    def _listed(self, name: str) -> bool:
        return bool(rule_for(name, self.outbound) or rule_for(name, DYNAMIC))

    def _member(self, cls: Class, name: str, *, instance: bool) -> Values:
        if name in cls.methods:
            method = cls.methods[name]
            decorators = getattr(method.node, "decorator_list", [])
            if any(
                isinstance(d, ast.Name) and d.id in ("property", "cached_property")
                for d in decorators
            ):
                return self.call(method.ref, cls.module) or frozenset({f"{method.ref}()"})
            return frozenset({method.ref})
        found: set[str] = set()
        for expr, scope, annotated in cls.fields.get(name, []):
            found |= self.annotation(expr, scope) if annotated else self.resolve(expr, scope)
        if found:
            return frozenset(found)
        bases = self.bases(cls)
        listed = frozenset(f"{b}().{name}" for b in bases if self._listed(b))
        if listed:  # ``class Client(requests.Session)``
            return listed
        for base in bases:
            if base in self.classes and base != cls.ref and self._enter((base, name)):
                try:
                    got = self._member(self.classes[base], name, instance=instance)
                finally:
                    self._active.discard((base, name))
                if not all(v.startswith(base) and v.endswith(f".{name}") for v in got):
                    return got
                if any(v in self.functions for v in got):
                    return got
        return frozenset({f"{cls.ref}{'()' if instance else ''}.{name}"})

    def bases(self, cls: Class) -> Values:
        """The resolved base classes."""
        outer = cls.scope.parent or cls.module.scope
        found: set[str] = set()
        for base in cls.node.bases:
            target = base.value if isinstance(base, ast.Subscript) else base
            found |= self.resolve(target, outer)
        return frozenset(found)

    def call(self, value: str, near: Module) -> Values:
        """What calling ``value`` gives."""
        if value in self.classes:
            return frozenset({f"{value}()"})
        function = self.functions.get(value)
        if function is not None and function.node is not None:
            if not self._enter((value, "()")):
                return NOTHING
            try:
                found: set[str] = set()
                if isinstance(function.node, ast.Lambda):
                    found |= self.resolve(function.node.body, function.scope)
                else:
                    for node in function.nodes:
                        if isinstance(node, ast.Return) and node.value is not None:
                            found |= self.resolve(node.value, function.scope)
                    if not found and function.node.returns is not None:
                        outer = function.scope.parent or function.module.scope
                        found |= self.annotation(function.node.returns, outer)
            finally:
                self._active.discard((value, "()"))
            return frozenset(found) or frozenset({f"{value}()"})
        if len(value) > 160:
            self.incomplete.add("call chain too long")
            return NOTHING
        return frozenset({f"{value}()"})

    def _enter(self, key: tuple[object, object]) -> bool:
        if key in self._active or len(self._active) > _MAX_DEPTH:
            if key not in self._active:
                self.incomplete.add("resolution depth exceeded")
            self._cut = True
            return False
        self._active.add(key)
        return True

    # --- expressions -------------------------------------------------------

    def resolve(self, expr: ast.expr, scope: Scope) -> Values:
        """Everything ``expr`` could refer to. Empty when it is plain data.

        ``x = x.strip()`` defines a name by itself. Such loops are solved by repeating:
        each round starts from what the last one found, until nothing changes. One
        recursive walk instead takes exponential time on ordinary code.
        """
        key = (expr, scope)
        if key in self._cache:
            return self._cache[key]
        if self._depth:
            return self._resolve_in_round(key)
        self._last = {}
        for _ in range(_MAX_ROUNDS):
            self._round, self._cut = {}, False
            self._resolve_in_round(key)
            settled = not self._cut or self._round == self._last
            self._last = self._round
            if settled:
                break
        else:
            self.incomplete.add("resolution did not settle")
        self._cache.update(self._last)
        return self._last[key]

    def _resolve_in_round(self, key: tuple[ast.expr, Scope]) -> Values:
        if key in self._round:
            return self._round[key]
        if not self._enter(key):
            return self._last.get(key, NOTHING)
        self._depth += 1
        try:
            found = self._resolve(*key)
        finally:
            self._depth -= 1
            self._active.discard(key)
        if len(found) > _MAX_VALUES:
            self.incomplete.add("too many possible values")
            found = frozenset(sorted(found, key=lambda v: (not self._matters(v), v))[:_MAX_VALUES])
        self._round[key] = found
        return found

    def _matters(self, value: str) -> bool:
        return self._listed(value) or value.startswith(("causeway", "@"))

    def _resolve(self, expr: ast.expr, scope: Scope) -> Values:
        near = scope.module
        match expr:
            case ast.Name():
                bindings = scope.find(expr.id)
                if bindings is not None:
                    return self._bindings(bindings, expr.id)
                starred = NOTHING if expr.id in _BUILTINS else self._from_stars(near, expr.id)
                if starred:
                    return starred
                if expr.id == "__builtins__":
                    return frozenset({"builtins"})
                return frozenset({f"{'builtins.' if expr.id in _BUILTINS else '?'}{expr.id}"})
            case ast.Attribute():
                return self._attributes(expr.value, expr.attr, scope)
            case ast.Call():
                return self._called(expr, scope)
            case ast.Subscript():
                key = self.text(expr.slice, scope)
                found: set[str] = set()
                for value in self.resolve(expr.value, scope):
                    if key is not None and value == "sys.modules":
                        found |= self.imported(key, near)
                    elif key is not None and value == "?globals()":
                        found |= self._module_member(near, key)
                    elif key is not None and value.endswith(".__dict__"):
                        found |= self.attribute(value.removesuffix(".__dict__"), key, near)
                    elif key is not None and value == "builtins":
                        found.add(f"builtins.{key}")
                    else:
                        found.add(f"{value}[]")
                return frozenset(found)
            case ast.IfExp():
                return self.resolve(expr.body, scope) | self.resolve(expr.orelse, scope)
            case ast.BoolOp():
                return frozenset().union(*(self.resolve(v, scope) for v in expr.values))
            case ast.NamedExpr() | ast.Await() | ast.Starred():
                return self.resolve(expr.value, scope)
            case ast.Lambda():
                ref = _lambda_ref(near, expr)
                return frozenset({ref}) if ref in self.functions else NOTHING
        return NOTHING

    def _attributes(self, base: ast.expr, name: str, scope: Scope) -> Values:
        values = self.resolve(base, scope) or frozenset({"?"})
        return frozenset().union(*(self.attribute(v, name, scope.module) for v in values))

    def _called(self, expr: ast.Call, scope: Scope) -> Values:
        near = scope.module
        found: set[str] = set()
        args = expr.args
        for value in self.resolve(expr.func, scope):
            match value:
                case "builtins.getattr" if len(args) >= 2:
                    name = self.text(args[1], scope)
                    found |= self._attributes(args[0], name if name else "<computed>", scope)
                case "builtins.vars" if args:
                    found |= self._attributes(args[0], "__dict__", scope)
                case "builtins.globals":
                    found.add("?globals()")
                case "builtins.super" if scope.function and scope.function.owner:
                    for base in self.bases(scope.function.owner):
                        found |= self.call(base, near)
                case (
                    "importlib.import_module"
                    | "builtins.__import__"
                    | "importlib.__import__"
                    | "importlib.reload"
                ) if args:
                    name = self.text(args[0], scope)
                    if value == "importlib.reload":
                        found |= self.resolve(args[0], scope)
                    elif name:
                        whole = "import_module" in value or len(args) + len(expr.keywords) > 1
                        found |= self.imported(name if whole else name.split(".")[0], near)
                case "functools.partial" | "functools.partialmethod" if args:
                    found |= self.resolve(args[0], scope)
                case "functools.wraps" | "functools.update_wrapper":
                    pass
                case "operator.attrgetter" | "operator.methodcaller":
                    pass
                case _:
                    called = self.call(value, near)
                    if value in self.functions and any(v.startswith("?") for v in called):
                        # ``def identity(f): return f`` gives back its argument.
                        for argument in args:
                            called |= {
                                v
                                for v in self.resolve(argument, scope)
                                if v in self.functions or rule_for(v, self.outbound)
                            }
                    found |= called
        return frozenset(found)

    def _bindings(self, bindings: Iterable[Binding], name: str) -> Values:
        found: set[str] = set()
        for item in bindings:
            if item.kind == "module":
                assert item.scope is not None
                found |= self.imported(item.text, item.scope.module)
            elif item.kind == "member":
                assert item.scope is not None
                near = item.scope.module
                for value in self.imported(item.text, near):
                    if self._enter((value, item.extra)):
                        try:
                            found |= self.attribute(value, item.extra, near)
                        finally:
                            self._active.discard((value, item.extra))
            elif item.kind == "ref":
                found.add(item.text)
            elif item.kind == "annotation":
                assert item.expr is not None and item.scope is not None
                found |= self.annotation(item.expr, item.scope)
            elif item.kind == "expr":
                assert item.expr is not None and item.scope is not None
                found |= self.resolve(item.expr, item.scope)
            else:
                found.add(f"?{name}")
        return frozenset(found)

    def annotation(self, expr: ast.expr, scope: Scope) -> Values:
        """An instance of whatever type ``expr`` names."""
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            try:
                inner = ast.parse(expr.value, mode="eval").body
            except SyntaxError:
                return NOTHING
            return self.annotation(inner, scope)
        if isinstance(expr, ast.BinOp):
            return self.annotation(expr.left, scope) | self.annotation(expr.right, scope)
        if isinstance(expr, ast.Subscript):
            outer = self.resolve(expr.value, scope)
            if any(v.rsplit(".", 1)[-1] in ("Optional", "Union", "Annotated") for v in outer):
                parts = expr.slice.elts if isinstance(expr.slice, ast.Tuple) else [expr.slice]
                return frozenset().union(*(self.annotation(p, scope) for p in parts))
            return NOTHING
        if isinstance(expr, (ast.Name, ast.Attribute)):
            return frozenset(f"{v}()" for v in self.resolve(expr, scope) if v[0] != "?")
        return NOTHING

    def text(self, expr: ast.expr, scope: Scope, depth: int = 0) -> str | None:
        """The string ``expr`` always is, or ``None`` when that is not certain."""
        if depth > 8:
            return None
        match expr:
            case ast.Constant(value=str() as value):
                return value
            case ast.BinOp(op=ast.Add()):
                left = self.text(expr.left, scope, depth + 1)
                right = self.text(expr.right, scope, depth + 1)
                return left + right if left is not None and right is not None else None
            case ast.JoinedStr():
                parts = [
                    self.text(p.value if isinstance(p, ast.FormattedValue) else p, scope, depth + 1)
                    for p in expr.values
                ]
                return "".join(p for p in parts if p) if None not in parts else None
            case ast.Name():
                return self._constant(scope.find(expr.id), depth)
            case ast.Attribute():
                for value in self.resolve(expr.value, scope):
                    if value.startswith("@") and "." not in value:
                        names = self.functions[value].module.scope.names
                        return self._constant(names.get(expr.attr), depth)
        return None

    def _constant(self, bindings: list[Binding] | None, depth: int) -> str | None:
        """The text of a name bound exactly once, here or in another file."""
        found = [b for b in bindings or [] if b.kind != "annotation"]
        if len(found) != 1 or found[0].scope is None:
            return None
        only = found[0]
        assert only.scope is not None
        if only.kind == "expr" and only.expr is not None:
            return self.text(only.expr, only.scope, depth + 1)
        if only.kind == "member" and depth < 8:
            modules = self.find_module(only.text, only.scope.module)
            if len(modules) == 1:
                return self._constant(modules[0].scope.names.get(only.extra), depth + 1)
        return None


def _lambda_ref(module: Module, node: ast.Lambda) -> str:
    return f"{module.ref}.<lambda:{node.lineno}:{node.col_offset}>"


class _Reader:
    """One pass over a file: records scopes, bindings and who owns each node."""

    def __init__(self, project: Project, module: Module, top: Function) -> None:
        self._project = project
        self._module = module
        self._function = top
        self._scope = module.scope
        self._class: Class | None = None
        self._prefix = module.ref

    def read(self, tree: ast.Module) -> None:
        for statement in tree.body:
            self._visit(statement)

    def _visit(self, node: ast.AST) -> None:
        self._function.nodes.append(node)
        self._project.scope_at[node] = self._scope
        match node:
            case ast.FunctionDef() | ast.AsyncFunctionDef():
                for expr in (*node.decorator_list, *_defaults(node.args)):
                    self._visit(expr)
                self._enter_function(node, f"{self._prefix}.{node.name}", node.name)
                return
            case ast.Lambda():
                for expr in _defaults(node.args):
                    self._visit(expr)
                self._enter_function(node, _lambda_ref(self._module, node), "<lambda>")
                return
            case ast.ClassDef():
                self._enter_class(node)
                return
            case ast.Import():
                for alias in node.names:
                    text = alias.name if alias.asname else alias.name.split(".")[0]
                    name = alias.asname or text
                    self._scope.bind(name, Binding("module", scope=self._scope, text=text))
            case ast.ImportFrom():
                self._import_from(node)
            case ast.Global() | ast.Nonlocal():
                if isinstance(node, ast.Global):
                    self._scope.outward.update(node.names)
            case ast.Assign():
                for target in node.targets:
                    self._assign(target, node.value)
            case ast.AnnAssign():
                self._annotated(node)
            case ast.NamedExpr():
                self._assign(node.target, node.value)
            case ast.With() | ast.AsyncWith():
                for item in node.items:
                    if item.optional_vars is not None:
                        self._assign(item.optional_vars, item.context_expr)
            case ast.For() | ast.AsyncFor():
                # ``for send in (requests.post,)``: each element is a possible value.
                if isinstance(node.iter, (ast.Tuple, ast.List)) and node.iter.elts:
                    for element in node.iter.elts:
                        self._assign(node.target, element)
                else:
                    self._assign(node.target, None)
            case ast.ExceptHandler():
                if node.name:
                    self._scope.bind(node.name, Binding("opaque"))
        for child in ast.iter_child_nodes(node):
            if isinstance(node, ast.AnnAssign) and child is node.annotation:
                continue
            self._visit(child)

    def _import_from(self, node: ast.ImportFrom) -> None:
        name = imported_from(self._module, node)
        for alias in node.names:
            if alias.name == "*":
                self._module.stars.append(name)
                continue
            self._scope.bind(
                alias.asname or alias.name,
                Binding("member", scope=self._scope, text=name, extra=alias.name),
            )

    def _annotated(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self._assign(node.target, node.value)
        if isinstance(node.target, ast.Name):
            binding = Binding("annotation", node.annotation, self._scope)
            self._scope.bind(node.target.id, binding)
            if self._scope.is_class and self._class is not None:
                self._field(node.target.id, node.annotation, annotated=True)
        elif _is_self(node.target) and self._function.owner is not None:
            assert isinstance(node.target, ast.Attribute)
            self._class = self._function.owner
            self._field(node.target.attr, node.annotation, annotated=True)

    def _assign(self, target: ast.expr, value: ast.expr | None) -> None:
        match target:
            case ast.Name():
                binding = (
                    Binding("opaque") if value is None else Binding("expr", value, self._scope)
                )
                self._scope.bind(target.id, binding)
                if self._scope.is_class and self._class is not None and value is not None:
                    self._field(target.id, value, annotated=False)
            case ast.Attribute() if _is_self(target) and self._function.owner is not None:
                if value is not None:
                    self._class = self._function.owner
                    self._field(target.attr, value, annotated=False)
            case ast.Starred():
                self._assign(target.value, None)
            case ast.Tuple() | ast.List():
                pairs: Iterator[ast.expr | None]
                if isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(target.elts):
                    pairs = iter(value.elts)
                else:
                    pairs = iter([None] * len(target.elts))
                for part in target.elts:
                    self._assign(part, next(pairs))

    def _field(self, name: str, expr: ast.expr, *, annotated: bool) -> None:
        assert self._class is not None
        self._class.fields.setdefault(name, []).append((expr, self._scope, annotated))

    def _enter_function(self, node: FunctionNode, ref: str, name: str) -> None:
        if ref in self._project.functions:  # redefinition: keep both bodies
            ref = f"{ref}#{node.lineno}"
        owner = self._class if self._scope.is_class else None
        scope = Scope(self._module, self._scope)
        function = Function(ref, name, self._module, scope, node, owner, self._function)
        scope.function = function
        self._function.inner.append(function)
        self._project.functions[ref] = function
        if name != "<lambda>":
            self._scope.bind(name, Binding("ref", text=ref))
            if owner is not None:
                owner.methods[name] = function
        self._parameters(function, node.args)
        saved = (self._function, self._scope, self._class, self._prefix)
        self._function, self._scope = function, scope
        self._prefix = f"{ref}.<locals>"
        self._class = None
        for statement in [node.body] if isinstance(node, ast.Lambda) else node.body:
            self._visit(statement)
        self._function, self._scope, self._class, self._prefix = saved

    def _parameters(self, function: Function, args: ast.arguments) -> None:
        scope, outer = function.scope, self._scope
        ordered = [*args.posonlyargs, *args.args]
        if function.owner is not None and function.kind != "static" and ordered:
            me = function.owner.ref if function.kind == "class" else f"{function.owner.ref}()"
            scope.bind(ordered[0].arg, Binding("ref", text=me))
            ordered = ordered[1:]
        for arg in [*ordered, *args.kwonlyargs, *filter(None, (args.vararg, args.kwarg))]:
            scope.bind(arg.arg, Binding("param"))
            if arg.annotation is not None:
                scope.bind(arg.arg, Binding("annotation", arg.annotation, outer))
        positional = [*args.posonlyargs, *args.args]
        for arg, default in zip(reversed(positional), reversed(args.defaults), strict=False):
            scope.bind(arg.arg, Binding("expr", default, outer))
        for arg, given in zip(args.kwonlyargs, args.kw_defaults, strict=True):
            if given is not None:
                scope.bind(arg.arg, Binding("expr", given, outer))

    def _enter_class(self, node: ast.ClassDef) -> None:
        for expr in (*node.decorator_list, *node.bases, *(k.value for k in node.keywords)):
            self._visit(expr)
        ref = f"{self._prefix}.{node.name}"
        if ref in self._project.classes:
            ref = f"{ref}#{node.lineno}"
        scope = Scope(self._module, self._scope, is_class=True, function=self._function)
        found = Class(ref, node.name, self._module, node, scope)
        self._project.classes[ref] = found
        self._scope.bind(node.name, Binding("ref", text=ref))
        saved = (self._scope, self._class, self._prefix)
        self._scope, self._class, self._prefix = scope, found, ref
        for statement in node.body:
            self._class = found
            self._visit(statement)
        self._scope, self._class, self._prefix = saved


def _defaults(args: ast.arguments) -> list[ast.expr]:
    return [*args.defaults, *(d for d in args.kw_defaults if d is not None)]


def _is_self(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id in ("self", "cls")
    )

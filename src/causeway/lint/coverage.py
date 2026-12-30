"""What a run did not read, and which callbacks an app really uses.

A clean report about half an app is worse than no report. So code of the app that this
run left out is an error, not a silence. Everything here looks at files and at objects
that are already loaded. It imports nothing.
"""

from __future__ import annotations

import ast
import functools
import inspect
import os
from collections.abc import Iterator
from pathlib import Path
from types import CodeType
from typing import TYPE_CHECKING, Any

from .catalogue import finding
from .project import Function, Module, Project, imported_from
from .report import Finding

if TYPE_CHECKING:  # pragma: no cover
    from ..registry.capability import Capability
    from ..sdk.app import AppSpec

_SKIP_FOLDERS = frozenset({"__pycache__", "node_modules", "site-packages", "venv", "build", "dist"})
_SOURCE = (".py", ".pyw")
_OPAQUE_FILES = (".ipynb", ".pyx", ".so", ".pyd", ".dll", ".pyz", ".pyc")
_PLATFORM = Path(__file__).resolve().parents[1]


def find_python_files(root: Path, found: list[Finding]) -> list[Path]:
    """Python files below ``root``. Notes in ``found`` what it had to leave unread.

    A folder named ``build`` or ``venv`` is usually not the app's own code. With an
    ``__init__.py`` it is a package like any other, so it is read.
    """
    files: list[Path] = []

    def consider(file: Path, *, named: bool = False) -> None:
        suffix = file.suffix.lower()
        if suffix in _SOURCE and file.is_file():
            files.append(file)
        elif named or file.name.lower().endswith(_OPAQUE_FILES):
            found.append(finding("CWL004", file.as_posix(), 0, "this file was not checked"))

    if root.is_file():
        consider(root, named=True)
        return files

    def unreadable(error: OSError) -> None:
        path = str(error.filename or root)
        found.append(finding("CWL001", path, 0, "cannot read folder: grant access and retry"))

    for place, folders, names in os.walk(root, onerror=unreadable):
        here = Path(place)
        for name in sorted(folders):
            folder = here / name
            shown = folder.as_posix()
            if folder.is_symlink():
                found.append(finding("CWL004", shown, 0, "this linked folder was not read"))
            elif name.startswith(".") or (
                name in _SKIP_FOLDERS and not (folder / "__init__.py").exists()
            ):
                count = sum(
                    file.lower().endswith(_SOURCE + _OPAQUE_FILES)
                    for path, _, below in os.walk(folder, onerror=unreadable) for file in below
                    if not (file.endswith(".pyc") and Path(path).name == "__pycache__")
                )
                if count:
                    message = f"this folder was not read: {count} code files"
                    found.append(finding("CWL004", shown, 0, message))
            else:
                continue
            folders.remove(name)
        for name in names:
            consider(here / name)
    if not files:
        found.append(finding("CWL001", str(root), 0, "no Python file was found here"))
    return sorted(files)


# -- the functions behind a callback -------------------------------------------


def codes(callback: Any) -> list[CodeType]:
    """The code of a callback and of the functions wrapped inside it.

    Follows partials, decorators, bound methods and callable objects, because the name a
    team gives ``handler=`` is often a wrapper and the effect is one step further in.
    """
    found: list[CodeType] = []
    seen: set[int] = set()
    todo = [callback]
    while todo:
        item = todo.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        if isinstance(item, functools.partial):
            todo += [item.func, *item.args, *item.keywords.values()]
            continue
        item = getattr(item, "__func__", item)
        code = getattr(item, "__code__", None)
        if isinstance(code, CodeType):
            found.append(code)
            todo.append(getattr(item, "__wrapped__", None))
            for cell in getattr(item, "__closure__", None) or ():
                try:
                    held = cell.cell_contents
                except ValueError:  # not filled in yet
                    continue
                if _runs(held):
                    todo.append(held)
        elif callable(item) and not isinstance(item, type):
            called = inspect.getattr_static(type(item), "__call__", None)
            if getattr(called, "__code__", None) is not None:
                todo.append(called)
                todo += [v for v in getattr(item, "__dict__", {}).values() if _runs(v)]
    return found


def _runs(value: Any) -> bool:
    return isinstance(value, functools.partial) or hasattr(
        getattr(value, "__func__", value), "__code__"
    )


def _callbacks(spec: AppSpec) -> Iterator[tuple[Capability | None, str, list[CodeType]]]:
    for capability in spec.capabilities:
        for role in ("handler", "verifier", "reconciler", "preview"):
            callback = getattr(capability, role)
            if callback is not None:
                yield capability, f"{capability.id}: its {role}", codes(callback)
        for number, validator in enumerate(capability.semantic_validators, start=1):
            yield capability, f"{capability.id}: its validator {number}", codes(validator)
    for words in spec.statements:
        if words.deliver is not None:
            yield None, f"say.{words.id}: its delivery", codes(words.deliver)
            reconcile = getattr(words.deliver, "reconcile", None)
            if reconcile is not None:
                yield None, f"say.{words.id}: its reconciler", codes(reconcile)
    for provider in spec.fact_providers:
        yield None, f"fact provider {type(provider).__name__}", codes(provider.fetch)
    for workflow in spec.workflows:
        for step in workflow.steps:
            yield None, f"workflow {workflow.id}: its step {step.id}", codes(step.handler)


# -- app code that was not read ------------------------------------------------


def incomplete(project: Project) -> Iterator[Finding]:
    for reason in sorted(project.incomplete):
        yield finding("CWL001", "project", 0, f"analysis incomplete: {reason}: simplify the code")


def unread(
    spec: AppSpec, project: Project, places: Any, entry: Path | None = None
) -> Iterator[Finding]:
    """CWL005: parts of the app this run never looked at."""
    read = {module.file for module in project.modules}
    for capability, what, found in _callbacks(spec):
        files = {Path(code.co_filename).resolve() for code in found}
        path, line = places.of(capability) if capability else (f"app:{spec.name}", 0)
        for file in sorted(f for f in files - read if not f.is_relative_to(_PLATFORM)):
            yield finding("CWL005", path, line, f"{what} is in {_short(file)}, which was not read")
        if not files:
            yield finding("CWL005", path, line, f"{what} has no Python source to read")
    if entry is not None and entry.resolve() not in read:
        yield finding("CWL005", f"app:{spec.name}", 0, f"{_short(entry)} was not read")
    told: set[Path] = set()
    for module in project.modules:
        for line, file, own in _imported(module):
            if file in read or file in told:
                continue
            told.add(file)
            if own:
                message = f"{_short(file)} is part of this app and was not read"
                yield finding("CWL005", module.path, line, message)
            else:
                message = f"{_short(file)} is imported from beside this app and was not read"
                yield finding("CWL004", module.path, line, message)


def _imported(module: Module) -> Iterator[tuple[int, Path, bool]]:
    """``(line, file, same top-level package)`` for each import found on disk nearby."""
    top = module.package[0] if module.package else ""
    # A file on its own, in no package, has a one-part name and its folder is the root.
    depth = len(module.package) - (0 if module.is_package else 1)
    root = module.file.parent
    for _ in range(depth):
        root = root.parent
    wanted = [(1, ".".join(module.package))]  # importing a.b.c also runs a and a.b
    for node in ast.walk(module.tree):
        if isinstance(node, ast.Import):
            wanted += [(node.lineno, alias.name) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            name = imported_from(module, node)
            wanted += [(node.lineno, f"{name}.{alias.name}") for alias in node.names]
    for line, dotted in wanted:
        parts = [part for part in dotted.split(".") if part and part != "*"]
        if not parts or parts[0] == "causeway":
            continue
        # Without an __init__.py the folder itself is the package, so look above it too.
        above = [f.parent for f in (root, *list(root.parents)[:3]) if f.name == parts[0]]
        own = parts[0] == top or bool(above) or not depth
        for start in (root, *above):
            place = start
            for part in parts:
                place = place / part
                for file in _files(place):
                    yield line, file.resolve(), own


def _files(place: Path) -> list[Path]:
    """The file behind one dotted name, whatever kind Python would load."""
    package = place / "__init__.py"
    if package.is_file():
        return [package] if _does_something(package) else []
    if not place.parent.is_dir():
        return []
    kinds = (*_SOURCE, ".pyc", ".so", ".pyd")
    return [
        file
        for file in sorted(place.parent.glob(f"{place.name}.*"))
        if file.suffix in kinds and file.name.split(".")[0] == place.name
    ]


def _does_something(package: Path) -> bool:
    """Whether an ``__init__.py`` holds more than its docstring."""
    try:
        body = ast.parse(package.read_bytes()).body
    except (OSError, SyntaxError, ValueError):
        return True
    return any(
        not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)) for node in body
    )


def _short(file: Path) -> str:
    here = Path.cwd()
    file = file.resolve()
    return (file.relative_to(here) if file.is_relative_to(here) else file).as_posix()


# -- reads that change something -----------------------------------------------


def functions_behind(capability: Capability, project: Project) -> list[Function]:
    """The project's functions that run when this capability's handler does."""
    wanted = {
        (Path(code.co_filename).resolve(), code.co_name, code.co_firstlineno)
        for code in codes(capability.handler)  # none for R5
    }
    found = []
    for function in project.functions.values():
        node = function.node
        if node is None:
            continue
        lines = {node.lineno, *(d.lineno for d in getattr(node, "decorator_list", []))}
        name = getattr(node, "name", "<lambda>")
        if any((function.module.file, name, line) in wanted for line in lines):
            found.append(function)
    return found

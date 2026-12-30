"""The build an approval belongs to."""

from __future__ import annotations

import ast
import csv
import hashlib
import inspect
import json
import os
import platform
import secrets
import sys
import sysconfig
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, fields, is_dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from functools import lru_cache, partial
from importlib.machinery import PathFinder
from importlib.metadata import distributions
from importlib.util import resolve_name
from pathlib import Path
from types import BuiltinFunctionType, FunctionType, MethodType
from typing import TYPE_CHECKING, Any, NoReturn
from zoneinfo import ZoneInfo

from ..canonical import PLAIN_TYPES, canonical_json, digest
from ..contracts.identity import Principal
from ..contracts.labels import LabelScheme
from ..contracts.purpose import PurposeRegistry
from ..errors import ConfigurationError
from .capability import _Destinations, _Inside

if TYPE_CHECKING:
    from ..sdk.app import AppSpec
    from .capability import CapabilityRegistry


@dataclass(frozen=True, slots=True)
class CodeDigest:
    """Declarations, source files and installed versions, with their combined digest."""

    declarations: str
    files: Mapping[str, str]
    packages: Mapping[str, str]
    python: str
    all: str


# An interactive callback has no file to compare in the next process.
_PROCESS = secrets.token_hex(32)


def _after_fork() -> None:
    global _PROCESS
    _PROCESS = secrets.token_hex(32)


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)


def code_digest(
    spec: AppSpec, registry: CapabilityRegistry, *, environment: str = "production",
) -> CodeDigest:
    """Identify the build whose actions a reviewer may approve."""
    sources = _Sources(environment)
    declarations = sources.declarations(spec, registry)
    installed: dict[Path, set[str]] = {}
    packages = _packages(installed)
    return _combine(declarations, sources.files(installed), packages)


def _packages(installed: dict[Path, set[str]] | None = None) -> dict[str, str]:
    packages = {}
    for dist in distributions():
        packages[dist.name] = dist.version
        if installed is None:
            continue
        direct = dist.read_text("direct_url.json")
        if direct and json.loads(direct).get("dir_info", {}).get("editable"):
            continue
        record = dist.read_text("RECORD")
        if record:
            base = Path(str(dist.locate_file("")))
            installed.setdefault(base, set()).update(_record(record))
    return packages


@lru_cache(maxsize=512)
def _record(record: str) -> frozenset[str]:
    return frozenset(row[0] for row in csv.reader(record.splitlines()) if row)


def _combine(
    declarations: str, files: Mapping[str, str], packages: Mapping[str, str],
) -> CodeDigest:
    python = platform.python_version()
    return CodeDigest(
        declarations, files, packages, python, digest([declarations, files, packages, python])
    )


class _Sources:
    """Collect source roots while turning every callback into its stable name."""

    def __init__(self, environment: str) -> None:
        self.environment = environment
        self.roots: dict[str, Path] = {}
        self.prompts: tuple[Path, ...] = ()
        self.classes: dict[str, Path] = {}
        self.active: set[int] = set()
        self.local = secrets.token_hex(32)

    def declarations(self, spec: AppSpec, registry: CapabilityRegistry) -> str:
        self.prompts = spec.prompts
        for index, root in enumerate(spec.code_roots):
            self.roots[f"root-{index}"] = root
        return digest({
            "format": 2,
            "app": self.words(spec),
            "registry": self.words(sorted(registry.all(), key=lambda cap: cap.id)),
        })

    def words(self, value: Any) -> Any:
        if type(value) in PLAIN_TYPES:
            return value
        if isinstance(value, LabelScheme):
            return self.words((value.all(), value.detectors))
        if isinstance(value, PurposeRegistry):
            return self.words(value.all())
        if isinstance(value, _Inside):
            return "INSIDE"
        if isinstance(value, _Destinations):
            return self.words(value.classes)
        if callable(value):
            if id(value) in self.active:
                raise ConfigurationError("app: recursive callback: use a named module function")
            self.active.add(id(value))
            try:
                if isinstance(value, partial):
                    return {
                        "partial": self.words(value.func),
                        "bound": self._bound((value.args, tuple(value.keywords.items()))),
                    }
                return self._callback(value)
            finally:
                self.active.remove(id(value))
        if is_dataclass(value):
            result = {}
            for field in fields(value):
                # A sample signs in again on each build. Its identity and roles still count.
                if isinstance(value, Principal) and field.name in {"authenticated_at", "proof"}:
                    continue
                item = getattr(value, field.name)
                if field.name in {"code_roots", "prompts"}:
                    continue  # the paths are local, only their contents matter
                if field.name == "fact_providers":
                    result[field.name] = [
                        self.words({
                            "fetch": provider.fetch, "names": provider.names,
                            "general": getattr(provider, "general", None),
                            "covers_amount": getattr(provider, "covers_amount", None),
                        })
                        for provider in item
                    ]
                else:
                    result[field.name] = self.words(item)
            return result
        if isinstance(value, Mapping):
            return {str(key): self.words(item) for key, item in value.items()}
        if isinstance(value, (set, frozenset)):
            return sorted(map(self.words, value), key=canonical_json)
        if isinstance(value, (list, tuple)):
            return [self.words(item) for item in value]
        if isinstance(value, date):
            return value.isoformat()
        if isinstance(value, timedelta):
            return [value.days, value.seconds, value.microseconds]
        return value

    def _bound(self, value: Any) -> Any:
        """Keep the type even when two values have the same JSON spelling."""
        kind = type(value)
        name = f"{kind.__module__}.{kind.__qualname__}"
        if isinstance(value, datetime):
            zone = value.tzinfo
            if isinstance(zone, ZoneInfo):
                setting: Any = ["zone", zone.key]
            elif isinstance(zone, timezone):
                setting = ["fixed", zone.tzname(None)]
            else:
                setting = self._bound(zone)
            return [name, datetime.isoformat(value), value.fold, setting]
        if kind is int:
            return [name, hex(value)]
        if kind in PLAIN_TYPES or kind in (float, Decimal, date, timedelta):
            return [name, self.words(value)]
        if isinstance(value, Enum):
            return [name, value.name]
        if kind is tuple:
            return [name, [self._bound(item) for item in value]]
        if kind is frozenset:
            return [name, sorted(map(self._bound, value), key=canonical_json)]
        if inspect.isfunction(value) or inspect.ismethod(value) or isinstance(value, partial):
            return self.words(value)
        if inspect.isclass(value):
            kind = value
            name = f"{kind.__module__}.{kind.__qualname__}"
        source = getattr(inspect.getmodule(kind), "__file__", None)
        if source and source.endswith(".py"):
            self.classes[kind.__module__.replace(".", "/") + ".py"] = Path(source)
        return ["object", name]

    def _callback(self, callback: Any) -> Any:
        target: Any
        # A client may proxy arbitrary attributes, including Python's method metadata.
        if isinstance(callback, (FunctionType, MethodType, BuiltinFunctionType, type)):
            target = callback
        else:
            target = type(callback).__call__
        module = inspect.getmodule(target)
        source = getattr(module, "__file__", None)
        module_name = getattr(target, "__module__", None)
        name = f"{module_name}.{target.__qualname__}"
        # A notebook cell may name a real module while its own code has no file.
        code = getattr(target, "__code__", None)
        if (
            not source or not Path(source).is_file() or Path(source).suffix != ".py"
            or code is None or not Path(code.co_filename).is_file()
        ):
            if self.environment == "sandbox":
                owner = getattr(callback, "__self__", None)
                builtin = inspect.isbuiltin(callback) and inspect.ismodule(owner)
                token = _PROCESS if builtin else self.local
                return f"{name}@{token}"
            raise ConfigurationError(
                f"callback {name}: its code cannot be read, so no approval can be bound to it: "
                "define it in a Python source file"
            )
        folder = Path(source).resolve().parent
        package = getattr(module, "__package__", "") or ""
        if package:
            for _ in package.split(".")[1:]:
                folder = folder.parent
        prefix = package.split(".")[0]
        if prefix in self.roots and self.roots[prefix] != folder:
            prefix = target.__module__.replace(".", "/")
        self.roots[prefix] = folder
        # Only lambdas sharing a line need the optional debug columns.
        line, column = code.co_firstlineno, None
        if code.co_name == "<lambda>" and line in _shared_lambdas(Path(code.co_filename)):
            column = next((pos[2] for pos in code.co_positions() if pos[2]), None)
            if column is None:
                raise ConfigurationError("callback: no source column: use a named function")
        definition = (line, column)
        closure = []
        for cell in target.__closure__ or ():
            try:
                value = cell.cell_contents
            except ValueError:
                if self.environment != "sandbox":
                    raise ConfigurationError(
                        "callback: unset binding: bind the value before building"
                    ) from None
                value = cell
            closure.append(self._bound(value))
        owner = None if inspect.isfunction(callback) else callback
        if inspect.ismethod(callback) or inspect.isbuiltin(callback):
            owner = callback.__self__
        return {
            "callback": name,
            "receiver": self._bound(owner),
            "definition": definition,
            "closure": closure,
            "defaults": self._bound(target.__defaults__),
            "keywords": self._bound(tuple((target.__kwdefaults__ or {}).items())),
        }

    def files(self, installed: dict[Path, set[str]] | None = None) -> dict[str, str]:
        if installed is None:
            installed = {}
            _packages(installed)
        scan = _Imports(installed)
        for prefix, root in self.roots.items():
            if not isinstance(root, Path) or not root.is_dir():
                raise ConfigurationError(
                    "app: a code root is missing: give code_roots a folder of Python files"
                )
            for here, _, names in os.walk(root, onerror=_unreadable):
                for name in names:
                    if name.endswith(".py"):
                        path = Path(here) / name
                        key = (Path(prefix) / path.relative_to(root)).as_posix()
                        scan.pending[key] = path
        scan.pending.update(self.classes)
        files = scan.files()
        for index, prompt in enumerate(self.prompts):
            if not prompt.is_file():
                raise ConfigurationError(
                    f"app: missing prompt {prompt}: list readable files in prompts"
                )
            try:
                source = prompt.read_bytes()
            except OSError as exc:
                _unreadable(exc)
            files[f"prompt-{index}/{prompt.name}"] = _file_digest(source)
        return files


def _shared_lambdas(path: Path) -> frozenset[int]:
    try:
        return _ambiguous_lines(path.read_bytes())
    except (OSError, SyntaxError, ValueError, RecursionError) as exc:
        raise ConfigurationError("callback: cannot read lambdas: use a named function") from exc


@lru_cache(maxsize=128)
def _ambiguous_lines(source: bytes) -> frozenset[int]:
    counts = Counter(n.lineno for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Lambda))
    return frozenset(line for line, count in counts.items() if count > 1)


def _file_digest(source: bytes) -> str:
    return "sha256:" + hashlib.sha256(source).hexdigest()


# Only cache the syntax of identical bytes. A new build reads the files and
# resolves their imports again, even when the process already loaded them.
@lru_cache(maxsize=1024)
def _imports(source: bytes) -> tuple[str, ...]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = "." * node.level + (node.module or "")
            names.add(base)
            # In "from paylib import client", client may itself be a module.
            prefix = base + "." if node.module else base
            names.update(prefix + alias.name for alias in node.names if alias.name != "*")
    return tuple(sorted(names))


def _package_at(folder: Path) -> str:
    folder = folder.absolute()
    for entry in sys.path:
        base = Path(entry).absolute()
        if folder.is_relative_to(base):
            parts = folder.relative_to(base).parts
            if parts and all(part.isidentifier() for part in parts):
                return ".".join(parts)
    return ""


class _Imports:
    """Follow source imports without executing a package or consulting sys.modules."""

    def __init__(self, installed: dict[Path, set[str]]) -> None:
        self.installed = {str(root) + os.sep: files for root, files in installed.items()}
        self.stdlib = Path(sysconfig.get_path("stdlib"))
        self.pending: dict[str, Path] = {}
        self.seen: dict[str, list[str]] = {}
        self.hashes: dict[str, str] = {}

    def files(self) -> dict[str, str]:
        while self.pending:
            key, path = self.pending.popitem()
            try:
                source = path.read_bytes()
                names = _imports(source)
            except OSError as exc:
                _unreadable(exc)
            except (SyntaxError, ValueError, RecursionError) as exc:
                raise ConfigurationError(
                    f"{key}: cannot read imports: fix the Python source"
                ) from exc
            self.hashes[key] = _file_digest(source)
            package = key.rpartition("/")[0].replace("/", ".")
            if key.startswith("root-") and any(name.startswith(".") for name in names):
                # A code root may start inside the package that owns a relative import.
                package = _package_at(path.parent)
            for name in names:
                try:
                    module = resolve_name(name, package)
                except ImportError:
                    # A relative import outside this root has no package here.
                    continue
                self._find(module)
        return dict(sorted(self.hashes.items()))

    def _find(self, name: str) -> list[str]:
        if name in self.seen:
            return self.seen[name]
        parent, _, leaf = name.rpartition(".")
        search = self._find(parent) if parent else None
        self.seen[name] = []
        if search == []:
            return []
        # Look up one component at a time. find_spec on a dotted name
        # would import its parents, including their top-level code.
        spec = PathFinder.find_spec(leaf, search)
        if spec is None and not parent:
            for finder in sys.meta_path:
                if getattr(finder, "__module__", "").startswith("__editable__"):
                    spec = finder.find_spec(name, None)
                    if spec is not None:
                        break
        if spec is None:
            return []  # optional import, or an attribute of the parent
        if (
            spec.origin and name in sys.stdlib_module_names
            and Path(spec.origin).is_relative_to(self.stdlib)
        ):
            return []
        # An installed parent can still have a local child.
        self.seen[name] = list(spec.submodule_search_locations or ())
        if spec.origin and spec.origin.endswith(".py") and not self._installed(spec.origin):
            key = name.replace(".", "/") + (
                "/__init__.py" if spec.submodule_search_locations is not None else ".py"
            )
            if key not in self.hashes:
                self.pending.setdefault(key, Path(spec.origin))
        return self.seen[name]

    def _installed(self, path: str) -> bool:
        return any(
            path.startswith(root) and path[len(root):].replace(os.sep, "/") in files
            for root, files in self.installed.items()
        )


def _unreadable(error: OSError) -> NoReturn:
    raise ConfigurationError(
        "app: its code cannot be read, so no approval can be bound to it: "
        "give the process read access to the source files"
    ) from error

"""Turning ``--app module:name`` into something the commands can use.

This imports the module and calls the function, if it is one. That runs the application's code with
everything the person at the terminal may do, so ``--app`` belongs on code you would run
anyway. ``causeway lint PATH`` without ``--app`` reads files and runs nothing.
"""

from __future__ import annotations

import importlib
import inspect
import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

from .. import __version__
from ..adapters.session import refuse_if_others_can_change
from ..authority.signer import HmacSigner
from ..contracts.identity import WorkloadIdentity
from ..contracts.store import Store
from ..sdk.app import AppSpec
from ..sdk.platform import Platform
from ..stores import SqliteStore

HELP = (
    "module:name of your AppSpec or Platform, or of a function that returns one. "
    "This imports and runs that code"
)


_OPENED: list[Callable[[], None]] = []


def close_stores() -> None:
    """Close what a command opened: ``--store``, or the platform a factory made for it.

    A platform that the module holds as a value is the module's own to close.
    """
    while _OPENED:
        _OPENED.pop()()


class CannotRun(Exception):
    """The command could not do its work. Exit code 2, never confused with a finding."""


@dataclass(frozen=True, slots=True)
class Outcome:
    """What a command found, for a person and for a pipeline."""

    code: int
    text: str
    data: Any


@dataclass(frozen=True, slots=True)
class Target:
    """The application a command is about."""

    spec: AppSpec
    folder: Path
    """Where the module lives. What ``lint`` and ``gate`` read unless told otherwise."""
    built: Platform | None = None
    file: Path | None = None
    """The module itself, which ``lint`` must have read."""

    def platform(self, store: str | None = None, key_file: str | None = None) -> Platform:
        """The team's own platform, or a sandbox one around its spec."""
        if self.built is not None:
            if store is not None or key_file is not None:
                raise CannotRun(
                    "this app brings its own platform; leave out --store and --key-file"
                )
            return self.built
        opened: SqliteStore | None = None
        if store is not None:
            opened = SqliteStore(Path(store))
            _OPENED.append(opened.close)
        return Platform.build(
            self.spec, store=opened, signer=read_key(Path(key_file)) if key_file else None
        )


def read_key(file: Path) -> HmacSigner:
    """A sandbox signer from a file with at least 32 random characters."""
    try:
        mode, secret = file.stat().st_mode, file.read_bytes().strip()
    except OSError as exc:
        raise CannotRun(f"{file} cannot be read: {exc.strerror}") from exc
    if os.name == "posix" and mode & 0o077:
        raise CannotRun(f"{file} holds a key and others can open it: chmod 600 {file}")
    refuse_if_others_can_change(file, file.stat())
    return HmacSigner({"file": secret}, "file")


def _named(option: str, example: str, reference: str) -> tuple[ModuleType, Any]:
    """Import the module and find what ``module:name`` names in it."""
    module_name, colon, attribute = reference.partition(":")
    if not (module_name and colon and attribute):
        raise CannotRun(f"{option} needs module:name, such as {example}, not {reference!r}")
    here = Path.cwd()
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))
    try:
        module = importlib.import_module(module_name)
    except (Exception, SystemExit) as exc:
        raise CannotRun(f"{reference} did not load: {type(exc).__name__}: {exc}") from exc
    if not hasattr(module, attribute):
        raise CannotRun(f"{module_name} has nothing called {attribute!r}")
    return module, getattr(module, attribute)


def load_opener(reference: str) -> Callable[[str], Store]:
    """The function behind ``--open-store``. It is called later, once per test database."""
    _, opener = _named("--open-store", "my_app.stores:open_test_store", reference)
    if not callable(opener):
        raise CannotRun(
            f"{reference} is a {type(opener).__name__}. Name a function that takes a name and "
            "opens the store of that name"
        )
    try:
        inspect.signature(opener).bind("cw_name")
    except TypeError as exc:
        raise CannotRun(f"{reference} has to take one argument, a name: {exc}") from exc
    except ValueError:
        pass  # some built-ins have no signature
    found: Callable[[str], Store] = opener
    return found


def load_app(reference: str, *, close_factory: bool = True) -> Target:
    """Import the module, and call what it names unless that is the app already."""
    here = Path.cwd()
    module, made = _named("--app", "my_app.app:build", reference)
    if not isinstance(made, (AppSpec, Platform)):
        made = _made_by(reference, made)
        if close_factory and isinstance(made, Platform):
            _OPENED.append(made.close)
    file = getattr(module, "__file__", None)
    own = Path(file) if file else None
    folder = Path(file).parent if file else here
    # Shown in every finding, so keep it short when it can be.
    folder = folder.relative_to(here) if folder.is_relative_to(here) else folder
    if isinstance(made, Platform):
        return Target(made.spec, folder, made, own)
    if isinstance(made, AppSpec):
        return Target(made, folder, file=own)
    raise CannotRun(f"{reference} returned a {type(made).__name__}, not an AppSpec or a Platform")


def _made_by(reference: str, factory: Any) -> Any:
    if not callable(factory):
        raise CannotRun(
            f"{reference} is a {type(factory).__name__}. Name an AppSpec, a Platform, or a "
            "function that returns one"
        )
    try:
        inspect.signature(factory).bind()
    except TypeError as exc:
        raise CannotRun(f"{reference} cannot be called with no arguments: {exc}") from exc
    except ValueError:
        pass  # some built-ins have no signature
    try:
        return factory()
    except (Exception, SystemExit) as exc:
        raise CannotRun(f"{reference} did not load: {type(exc).__name__}: {exc}") from exc


def cli_workload(*, attested: bool = False) -> WorkloadIdentity:
    """The command line as a workload. Not attested unless an operator says so."""
    return WorkloadIdentity("causeway-cli", __version__, "cli", attested=attested)


def table(rows: Sequence[tuple[str, ...]]) -> str:
    """Columns as wide as they need to be. The first row is the heading."""
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    lines = [
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip()
        for row in rows
    ]
    return "\n".join([lines[0], "-" * min(sum(widths) + 2 * len(widths) - 2, 110), *lines[1:]])

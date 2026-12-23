"""Turning ``--app module:factory`` into something the commands can use.

This imports the module and calls the function. That runs the application's code with
everything the person at the terminal may do, so ``--app`` belongs on code you would run
anyway. ``causeway lint PATH`` without ``--app`` reads files and runs nothing.
"""

from __future__ import annotations

import importlib
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import __version__
from ..authority.signer import HmacSigner
from ..contracts.identity import WorkloadIdentity
from ..sdk.app import AppSpec
from ..sdk.platform import Platform
from ..stores import SqliteStore

HELP = (
    "module:factory that returns your AppSpec, or a Platform you built yourself. "
    "This imports and runs that code"
)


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

    def platform(self, store: str | None = None, key_file: str | None = None) -> Platform:
        """The team's own platform, or a sandbox one around its spec."""
        if self.built is not None:
            if store is not None or key_file is not None:
                raise CannotRun(
                    "this app brings its own platform; leave out --store and --key-file"
                )
            return self.built
        return Platform.build(
            self.spec,
            store=SqliteStore(Path(store)) if store else None,
            signer=read_key(Path(key_file)) if key_file else None,
        )


def read_key(file: Path) -> HmacSigner:
    """A sandbox signer from a file with at least 32 random characters."""
    try:
        mode, secret = file.stat().st_mode, file.read_bytes().strip()
    except OSError as exc:
        raise CannotRun(f"{file} cannot be read: {exc.strerror}") from exc
    if os.name == "posix" and mode & 0o077:
        raise CannotRun(f"{file} holds a key and others can open it: chmod 600 {file}")
    return HmacSigner({"file": secret}, "file")


def load_app(reference: str) -> Target:
    """Import the module and call the factory."""
    module_name, colon, attribute = reference.partition(":")
    if not (module_name and colon and attribute):
        raise CannotRun(f"--app needs module:factory, such as my_app.app:build, not {reference!r}")
    here = Path.cwd()
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))
    try:
        module = importlib.import_module(module_name)
        made = getattr(module, attribute)()
    except (Exception, SystemExit) as exc:
        raise CannotRun(f"{reference} did not load: {type(exc).__name__}: {exc}") from exc
    file = getattr(module, "__file__", None)
    folder = Path(file).parent if file else here
    # Shown in every finding, so keep it short when it can be.
    folder = folder.relative_to(here) if folder.is_relative_to(here) else folder
    if isinstance(made, Platform):
        return Target(made.spec, folder, made)
    if isinstance(made, AppSpec):
        return Target(made, folder)
    raise CannotRun(f"{reference} returned a {type(made).__name__}, not an AppSpec or a Platform")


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

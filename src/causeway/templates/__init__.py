"""Starter apps, one per profile. ``causeway init`` copies one and puts your name in it.

They are ordinary packages, so the test suite, the type checker, the linter and the
conformance suite all run on exactly the files that people are given.
"""

from __future__ import annotations

import keyword
import re
import sys
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path

from ..errors import ConfigurationError

_FILES = (
    "README.md",
    "__init__.py",
    "app.py",
    "capabilities.py",
    "facts.py",
    "intake.toml",
    "policy.json",
    "policy_cases.json",
    "session.json",
    "test_app.py",
)


def available_templates() -> tuple[str, ...]:
    """The profiles that have a starter app."""
    root = resources.files(__name__)
    return tuple(sorted(i.name for i in root.iterdir() if i.joinpath("policy.json").is_file()))


def write_template(profile: str, name: str, parent: Path) -> tuple[Path, ...]:
    """Write the starter app for ``profile`` into ``parent/name``. Overwrites nothing."""
    if profile not in available_templates():
        raise ConfigurationError(f"no starter app for {profile!r}")
    if re.fullmatch(r"[a-z][a-z0-9_]{0,39}", name) is None or keyword.iskeyword(name):
        raise ConfigurationError(
            f"{name!r} must be a plain Python package name, such as claims_desk"
        )
    if name in sys.stdlib_module_names or name == "causeway":
        raise ConfigurationError(f"{name!r} would hide a module that Python already has")
    source: Traversable = resources.files(__name__).joinpath(profile)
    folder = parent / name
    try:
        folder.mkdir(parents=True)
    except FileExistsError:
        raise ConfigurationError(f"{folder} already exists, and nothing was changed") from None
    written = []
    for file in _FILES:
        text = source.joinpath(file).read_text(encoding="utf-8")
        text = text.replace("starter_app", name).replace("starter-app", name.replace("_", "-"))
        (folder / file).write_text(text, encoding="utf-8")
        written.append(folder / file)
    return tuple(written)

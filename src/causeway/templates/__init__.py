"""Starter apps, one per profile. ``causeway init`` copies one and puts your name in it.

They are ordinary packages, so the test suite, the type checker, the linter and the
conformance suite all run on exactly the files that people are given.
"""

from __future__ import annotations

import keyword
import re
import sys
from datetime import UTC, date, datetime, timedelta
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
    "production.py",
    "session.json",
    "test_app.py",
)

_REVIEW_BY, _AGREED_BY = "date(2027, 12, 1)", "review_by = 2027-12-01"
"""The date in the app, and the same date on its intake page. They must stay the same."""

_APPROVED_UNTIL = "datetime.now(UTC).date() + timedelta(days=90)"
"""The end of the invented approval in the government starter's ``facts.py``. The built-in
demo has to work on any day. A copy gets a fixed day."""
_APPROVED_FOR = timedelta(days=90)
_ITS_IMPORT = "from datetime import UTC, date, datetime, timedelta\n"


def _as_source(day: date) -> str:
    return f"date({day.year}, {day.month}, {day.day})"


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
    today = datetime.now(UTC).date()
    review_by = today + timedelta(days=365)
    written = []
    for file in _FILES:
        root = resources.files(__name__) if file == "production.py" else source
        text = root.joinpath(file).read_text(encoding="utf-8")
        text = text.replace("starter_app", name).replace("starter-app", name.replace("_", "-"))
        # The first review is due a year from the day the app is made.
        text = text.replace(_REVIEW_BY, _as_source(review_by))
        text = text.replace(_AGREED_BY, f"review_by = {review_by.isoformat()}")
        # An invented approval must not outlive the first look at the app by much.
        if _APPROVED_UNTIL in text:
            text = text.replace(_APPROVED_UNTIL, _as_source(today + _APPROVED_FOR))
            text = text.replace(_ITS_IMPORT, "from datetime import date\n")
        (folder / file).write_text(text, encoding="utf-8")
        written.append(folder / file)
    # It says who the server acts for, so ``serve-mcp`` refuses it when others can change it.
    # On many systems a new file and its folder can be written by the whole group.
    folder.chmod(folder.stat().st_mode & ~0o022)
    (folder / "session.json").chmod(0o600)
    return tuple(written)

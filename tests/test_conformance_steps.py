"""Each guard step and each check earns its place.

Runs the whole suite once for every broken guard.
"""

from __future__ import annotations

import pytest

import conform_mutants as mutants
from causeway.conformance import APP_CHECK, CHECKS
from causeway.conformance._wiring import _missing_steps
from causeway.conformance.catalogue import WIRING_CHECK


@pytest.fixture(scope="module")
def rows() -> dict[str, mutants.Row]:
    return mutants.study_all((*mutants.STEPS, *mutants.SUBTLE))


def test_no_step_can_be_removed_unnoticed(rows: dict[str, mutants.Row]) -> None:
    unnoticed = [s for s in mutants.STEPS if rows[s].completes and not rows[s].failed]
    assert unnoticed == []
    for step in mutants.STEPS:
        shorter = mutants.without_step(step)
        assert list(_missing_steps(shorter)) == [f"its guard does not run {step}"]


def test_every_smaller_mistake_fails_a_named_check(rows: dict[str, mutants.Row]) -> None:
    """These guards still do ordinary work, so only an attack can tell them apart."""
    # The store takes the reply of a list item only for a started action. So a late start
    # already fails the one sample that is a list.
    noticed = {"The start is stored after the handler ran": "4 of 5 still work"}
    for name in mutants.SUBTLE:
        assert rows[name].ordinary == noticed.get(name, "still work"), name
        assert set(rows[name].failed) - {APP_CHECK}, name


def test_every_check_has_been_seen_to_fail(rows: dict[str, mutants.Row]) -> None:
    """A check that no broken guard fails might be checking nothing."""
    seen = {c for row in rows.values() for c in row.failed}
    # The wiring check has its own tests, because every guard here is a different one.
    assert set(CHECKS) - seen == {WIRING_CHECK}


def test_the_table_is_current(rows: dict[str, mutants.Row]) -> None:
    written = mutants.TABLE.read_text(encoding="utf-8")
    assert written == mutants.render(rows), "run: PYTHONPATH=src python tests/conform_mutants.py"

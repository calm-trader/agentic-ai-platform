"""The suite on applications it was not written for, and on what their profiles claim."""

from __future__ import annotations

import importlib
import time

import pytest

from causeway.conformance import CHECKS, ConformanceReport, run_conformance
from causeway.profiles.controls import Coverage
from causeway.sdk.app import AppSpec

APPS = (
    "apps.patient_access.app",
    "apps.client_service.app",
    "apps.benefits_casework.app",
    "apps.sparring_partner.app",
    "causeway.templates.general.app",
    "causeway.templates.healthcare.app",
    "causeway.templates.financial.app",
    "causeway.templates.government.app",
)


@pytest.fixture(scope="module", params=APPS)
def tested(request: pytest.FixtureRequest) -> tuple[AppSpec, ConformanceReport, float]:
    spec: AppSpec = importlib.import_module(request.param).build()
    # Processor time. The same run took 19 to 28 seconds on one shared cloud machine, so the
    # limit only catches a run that has become twice as slow.
    started = time.process_time()
    report = run_conformance(spec)
    return spec, report, time.process_time() - started


def test_every_control_holds_in_time(tested: tuple[AppSpec, ConformanceReport, float]) -> None:
    _, report, seconds = tested
    assert report.ok, report.verdict.problems
    assert report.counts()["pass"] >= 45
    assert seconds < 40


def test_what_a_profile_calls_enforced_is_proven(
    tested: tuple[AppSpec, ConformanceReport, float],
) -> None:
    """An industry application proves all of it. A starter has one capability, so a claim
    about, say, conflicting steps may have nothing to apply to yet. It still may not fail."""
    spec, report, _ = tested
    proven = {"pass", "not_applicable"} if spec.name == "starter-app" else {"pass"}
    unproven = {
        (control.id, check): report.status_of(check)
        for control in spec.profile.controls
        if control.coverage is Coverage.ENFORCED
        for check in control.checks
        if check.startswith("CW-") and report.status_of(check) not in proven
    }
    assert unproven == {}


def test_every_check_a_profile_names_exists(
    tested: tuple[AppSpec, ConformanceReport, float],
) -> None:
    named = {c for control in tested[0].profile.controls for c in control.checks}
    assert {c for c in named if c.startswith("CW-")} <= set(CHECKS)

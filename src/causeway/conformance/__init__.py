"""The conformance suite: attack an application and say which controls hold.

The kit may read public action properties and events to judge a store independently.

    from causeway.conformance import run_conformance

    report = run_conformance(build())
    print(report.as_text())

It needs one ordinary example per capability, in ``AppSpec.samples``. No real system is
touched: handlers and fact sources are replaced by stand-ins. What it shows is that the
application's rules, labels, bindings and limits, together with this version of the
platform, refuse these attacks. It says nothing about the handlers themselves, about the
truth of what a system of record answers, or about the quality of a judgment model.

``run_store_contract`` does the same to a ``Store`` you wrote yourself. Give the function
it takes to ``run_conformance`` as ``store=`` to have both in one report.
"""

from .catalogue import APP_CHECK, CHECKS, THEMES, Check
from .report import CheckResult, ConformanceReport
from .runner import run_conformance
from .stores import STORE_CHECKS, OpenStore, StoreReport, run_store_contract

__all__ = [
    "APP_CHECK",
    "CHECKS",
    "STORE_CHECKS",
    "THEMES",
    "Check",
    "CheckResult",
    "ConformanceReport",
    "OpenStore",
    "StoreReport",
    "run_conformance",
    "run_store_contract",
]

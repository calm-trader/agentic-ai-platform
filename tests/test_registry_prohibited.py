"""An action that never runs has nothing to run."""

from __future__ import annotations

from dataclasses import replace

import pytest
from tests.lint_cases.declared import CLEAN

from causeway.contracts.risk import RiskTier
from causeway.errors import ConfigurationError


def test_only_a_prohibited_action_has_no_handler() -> None:
    reader, refunder = CLEAN().capabilities
    r5 = RiskTier.R5_PROHIBITED
    assert replace(refunder, risk_tier=r5, handler=None).handler is None
    with pytest.raises(ConfigurationError, match="R5 never runs, so it takes no handler"):
        replace(refunder, risk_tier=r5)
    for item in (reader, refunder):
        with pytest.raises(ConfigurationError, match="a handler is missing"):
            replace(item, handler=None)


def test_prohibited_read() -> None:
    from causeway.contracts.risk import Touches
    from causeway.sdk import Platform
    from causeway.templates.general.app import build

    spec = build()
    reader, pay = spec.capabilities
    banned = replace(reader, risk_tier=RiskTier.R5_PROHIBITED, handler=None)
    Platform.build(replace(spec, capabilities=(banned, pay)))
    assert banned.touches == {Touches.NOTHING} and banned.handler is None

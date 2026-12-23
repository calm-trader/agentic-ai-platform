"""A cumulative limit has to be able to limit something."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from causeway.contracts.limits import Limit, LimitScope
from causeway.errors import ConfigurationError


@pytest.mark.parametrize(
    "values",
    [
        {"window": timedelta(0), "max_count": 1},
        {"window": -timedelta(days=1), "max_count": 1},
        {"max_count": 0},
        {"max_count": -1},
        {"max_amount": Decimal("0")},
        {"max_amount": Decimal("-5")},
        {"max_amount": Decimal("NaN")},
        {"max_amount": Decimal("10"), "max_count": 0},
    ],
)
def test_a_limit_that_limits_nothing_is_refused(values: dict[str, Any]) -> None:
    with pytest.raises(ConfigurationError):
        Limit(**{"scope": LimitScope.PRINCIPAL, "window": timedelta(days=1), **values})

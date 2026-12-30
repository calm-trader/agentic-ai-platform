"""Bounded amounts and synchronous callbacks at the shared reader."""

from decimal import Decimal
from functools import partial

import pytest

from causeway import strict
from causeway.errors import ConfigurationError


def test_plain():
    assert strict.amount("1e3", "fee") == 1000
    assert strict.amount(Decimal("0.005"), "fee") == Decimal("0.005")
    assert strict.sync(partial(int, "7"), "hook")() == 7


@pytest.mark.parametrize("bad", ["1_0", " 1", "12\n", "١٢", "\uff11\uff12"])
def test_bad_amount(bad):
    with pytest.raises(ConfigurationError, match=r"fee:.*ASCII"):
        strict.amount(bad, "fee")


@pytest.mark.parametrize("bad", ["1E+999999", Decimal("1e-65"), "0e999999"])
def test_large_amount(bad):
    with pytest.raises(ConfigurationError, match=r"fee:.*range"):
        strict.amount(bad, "fee")


async def stream():
    yield 1


class Reader:
    async def __call__(self):
        yield 1


@pytest.mark.parametrize("fn", [stream, partial(stream), Reader(), partial(Reader())])
def test_async_stream(fn):
    with pytest.raises(ConfigurationError, match=r"hook:.*synchronous"):
        strict.sync(fn, "hook")


def test_hidden_stream():
    with pytest.raises(ConfigurationError, match=r"hook:.*return a value"):
        strict.sync(lambda: stream(), "hook")()

"""A worker, a Python declaration and a document must all mean the same thing."""

import os
import subprocess
import sys
from dataclasses import replace
from decimal import Decimal, localcontext

import pytest

from causeway.errors import ConfigurationError, ValidationFailed
from causeway.policy import PackKind, PolicyPack, Rule, RuleEffect, load_pack
from causeway.profiles import load_profile
from causeway.registry import ArgumentSpec, ArgumentType, ModelCard, ModelCatalog, ModelKind
from test_code_digest import _signature, handler

FEE = ArgumentSpec("fee", ArgumentType.DECIMAL, "Fee")
LIMIT = "amount out of range: use at most 64 places on either side of the point"


def threshold(value):
    return Rule("fee", RuleEffect.REQUIRE, amount_over=value, retention_class="record")


def document(value):
    return {"name": "fees", "version": "1", "kind": "guardrail", "rules": [
        {"id": "fee", "effect": "require", "amount_over": value, "retention_class": "record"}
    ]}


@pytest.mark.parametrize("value", ["9" * 64 + "." + "1" * 64, "1e63", "1e-64", "0", "0e64"])
def test_round_trip(value):
    with localcontext() as ctx:
        ctx.prec = 3
        amount = Decimal(value)
        rule = threshold(amount)
        pack = PolicyPack("fees", "1", PackKind.GUARDRAIL, (rule,))
        assert load_pack(pack.to_document()).rules == load_pack(document(value)).rules == (rule,)
        assert FEE.normalise(value) == amount


@pytest.mark.parametrize("value", ["1e64", "9" * 65, "1e-65"])
def test_document_limit(value):
    with pytest.raises(ConfigurationError, match=LIMIT):
        load_pack(document(value))
    with pytest.raises(ValidationFailed, match=LIMIT):
        FEE.normalise(value)


@pytest.mark.parametrize("value", ["1e64", "1e-65", "9" * 123])
def test_python_limit(value):
    with pytest.raises(ConfigurationError, match=LIMIT):
        threshold(Decimal(value))


def test_python_type():
    with pytest.raises(ConfigurationError, match="wrong type"):
        threshold("12.50")
    for number in ("NaN", "Infinity", "-1"):
        with pytest.raises(ConfigurationError, match="finite amount of zero or more"):
            threshold(Decimal(number))


class Proxy:
    def __getattr__(self, name):
        return Proxy()

    def __call__(self, *args):
        return handler(*args)


class Descriptor(Proxy):
    def __get__(self, *args):
        return self


@pytest.mark.parametrize("kind", [Proxy, Descriptor])
def test_proxy(kind):
    try:
        assert _signature(kind()) == _signature(kind())
        assert _signature(kind()) != _signature(handler)
    except (AttributeError, TypeError) as exc:
        pytest.fail(f"the builder asked a client for its source path: {exc}")


def one_callback():
    return lambda *_: 1


def test_workers():
    command = """
from test_rules_boundaries import _signature, handler, one_callback, Proxy
from causeway.errors import ConfigurationError
for callback in (handler, one_callback(), Proxy(), Proxy().__call__):
    try:
        print(_signature(callback))
    except ConfigurationError as exc:
        print(exc)
"""
    env = os.environ | {"PYTHONPATH": os.pathsep.join(sys.path)}
    normal, reduced = [
        subprocess.check_output([sys.executable, *flags, "-c", command], text=True, env=env)
        for flags in ([], ["-X", "no_debug_ranges"])
    ]
    assert normal == reduced
    assert all(line.startswith("sha256:") for line in reduced.splitlines())


def test_ambiguous():
    command = """
from test_rules_boundaries import _signature
from causeway.errors import ConfigurationError
from test_rules_boundaries import pair
one, two = pair()
try:
    print(_signature(one))
except ConfigurationError as exc:
    print(exc)
"""
    result = subprocess.check_output(
        [sys.executable, "-X", "no_debug_ranges", "-c", command],
        text=True, env=os.environ | {"PYTHONPATH": os.pathsep.join(sys.path)},
    )
    assert result.strip() == "callback: no source column: use a named function"


def pair():
    return (lambda *_: 1), (lambda *_: 2)


PRIMARY = ModelCard("writer", "1", "office", kind=ModelKind.SYSTEM_TWO,
                    serves=frozenset({"writer"}), residency="local", fallbacks=("spare",))
SPARE = replace(PRIMARY, id="spare", fallbacks=(), serves=frozenset({"spare"}))


def test_live():
    labels = load_profile("general").labels
    ModelCatalog([PRIMARY, SPARE]).check(labels)
    ModelCatalog([replace(PRIMARY, fallbacks=()), replace(SPARE, retired=True)]).check(labels)
    ModelCatalog([replace(PRIMARY, retired=True), replace(SPARE, retired=True)]).check(labels)
    assert SPARE.meets_bar_of(PRIMARY)


def test_retired():
    retired = replace(SPARE, retired=True)
    assert not retired.meets_bar_of(PRIMARY)
    with pytest.raises(ConfigurationError, match="retired fallback: remove or replace the link"):
        ModelCatalog([retired, PRIMARY]).check(load_profile("general").labels)


@pytest.mark.parametrize(("a", "b"), [
    ("unspecified", "unspecified"), ("local", "other"), (" Unspecified ", " Unspecified ")
])
def test_region(a, b):
    cards = [replace(PRIMARY, residency=a), replace(SPARE, residency=b)]
    with pytest.raises(ConfigurationError, match="set the same explicit residency on both cards"):
        ModelCatalog(cards).check(load_profile("general").labels)

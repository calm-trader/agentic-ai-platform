"""The starter apps supply their own declarations."""

import pytest


@pytest.fixture(scope="module", autouse=True)
def declared_examples() -> None:
    """Build the examples used by test_adapters_tools without patching their declarations."""
    from causeway.templates.general.app import build
    from causeway.templates.healthcare.app import build as build_clinic

    for example in (build, build_clinic):
        assert example().capabilities

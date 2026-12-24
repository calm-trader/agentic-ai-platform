"""A sample's subject comes from the argument its capability binds, when it is left out."""

from __future__ import annotations

from dataclasses import replace

from causeway.templates.general.app import build


def test_the_subject_is_the_bound_argument_unless_the_sample_says_otherwise() -> None:
    spec = build()
    bare = tuple(replace(s, subject=None) for s in spec.samples)
    assert [s.subject for s in replace(spec, samples=bare).samples] == ["CUS-1001"] * 2
    named = (replace(bare[0], subject="CUS-9"), replace(bare[1], arguments={}))
    assert [s.subject for s in replace(spec, samples=named).samples] == ["CUS-9", None]
    assert replace(spec, capabilities=(), samples=bare).samples == bare

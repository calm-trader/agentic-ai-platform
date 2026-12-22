# ruff: noqa
"""A folder another system collects from."""

from pathlib import Path


def step(text):
    Path("/mnt/outbox/letter.txt").write_text(text)

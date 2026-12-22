# ruff: noqa
"""A function taken out of a table that was filled in a file not read."""

from elsewhere import TABLE


def step(url):
    TABLE["send"](url)

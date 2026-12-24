# ruff: noqa
"""A client that arrives without a type."""


def step(client, url):
    client.post(url)

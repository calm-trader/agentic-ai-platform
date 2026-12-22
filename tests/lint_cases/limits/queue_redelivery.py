# ruff: noqa
"""The queue delivers the message again when this raises."""


def on_message(guard, delegation, message):
    guard.submit(capability_id="x", arguments=message, delegation=delegation)

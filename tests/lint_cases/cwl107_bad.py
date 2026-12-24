# ruff: noqa
import anthropic


def next_step(state: dict) -> dict:
    anthropic.Anthropic().messages.create(model="m", max_tokens=9, messages=[])  # expect: CWL107
    return state

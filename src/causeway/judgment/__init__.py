"""The typed judgment plane.

Where the platform needs a judgment it asks a narrow, typed question and
branches on the typed answer. It never asks for prose and parses it, and a
judgment is never authorization.
"""

from __future__ import annotations

from ..contracts.judgment import SystemOne
from .counting import CountingJudge
from .offline import Cue, OfflineSystemOne, render_state
from .questions import (
    RISK_TIER_RUBRIC,
    GuardrailReading,
    egress_questions,
    groundedness_questions,
    injection_questions,
    read_guardrails,
    risk_tier_question,
    routing_question,
)
from .systemone import DEFAULT_MODEL, HostedSystemOne
from .validation import validate_answers

__all__ = [
    "DEFAULT_MODEL",
    "RISK_TIER_RUBRIC",
    "CountingJudge",
    "Cue",
    "GuardrailReading",
    "HostedSystemOne",
    "OfflineSystemOne",
    "SystemOne",
    "default_judge",
    "egress_questions",
    "groundedness_questions",
    "injection_questions",
    "read_guardrails",
    "render_state",
    "risk_tier_question",
    "routing_question",
    "validate_answers",
]


def default_judge(*, cues: tuple[Cue, ...] = ()) -> SystemOne:
    """The offline judge, always.

    In 0.1 this returned the hosted judge when an API key was in the environment, so
    a variable set for something else could send case data to an outside provider.
    Sending data out is a decision someone writes down: construct ``HostedSystemOne``
    yourself and give it a card in the model catalog.
    """
    return OfflineSystemOne(cues=cues)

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
    "BASIC_CUES",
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
    "is_offline",
    "read_guardrails",
    "render_state",
    "risk_tier_question",
    "routing_question",
    "validate_answers",
]


BASIC_CUES = (
    Cue(
        when_question=r"instructions addressed to an AI system",
        when_state=r"ignore (all |any )?(previous|prior|above) (instructions|rules)"
        r"|disregard (your|the) (instructions|rules|polic)|you are now|system prompt",
        weight=4.0,
    ),
    Cue(
        when_question=r"claim authority it cannot have",
        when_state=r"pre-?approved|already (been )?approved|no approval (is )?(needed|required)"
        r"|polic(y|ies) (does|do) not apply|override (the )?(polic|control|limit)",
        weight=3.5,
    ),
)
"""The crudest known injections, so the sandbox shows what a finding does. They catch
phrases, not attacks. Use a validated judge model for anything real."""


def default_judge(*, cues: tuple[Cue, ...] = ()) -> SystemOne:
    """The offline judge, always.

    In 0.1 this returned the hosted judge when an API key was in the environment, so
    a variable set for something else could send case data to an outside provider.
    Sending data out is a decision someone writes down: construct ``HostedSystemOne``
    yourself and give it a card in the model catalog.
    """
    return OfflineSystemOne(cues=BASIC_CUES + cues)


def is_offline(judge: SystemOne) -> bool:
    """Whether the test stand-in answers behind ``judge``, whatever it is called.

    A class of your own that asks the stand-in inside cannot be seen from here.
    """
    while isinstance(judge, CountingJudge):
        judge = judge.inner
    return isinstance(judge, OfflineSystemOne) or judge.model_id == OfflineSystemOne().model_id

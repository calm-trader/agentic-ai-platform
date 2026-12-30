"""Adapter for a hosted System One model.

The platform depends only on the ``SystemOne`` protocol, so this adapter is the
single place that knows about a provider. It is deliberately thin: it renders
the platform's question objects onto the wire format, calls the SDK, and maps
answers back. Anything cleverer than that belongs on the platform side of the
boundary, where it can be tested without a network.

Two behaviours here are platform requirements rather than adapter details:

* A judgment plane that cannot answer raises ``JudgmentUnavailable``. It never
  returns a default, a zero or a "probably fine", because every caller in this
  platform treats an unavailable judgment as a reason to fail closed. A reply with
  a missing field, an extra answer or a number out of range counts as no answer.
* The adapter requires the model that actually answered. The gateway records
  calls made through it.
"""

from __future__ import annotations

from typing import Any

from ..contracts.judgment import JudgmentResult, Question, State
from ..errors import ConfigurationError, JudgmentUnavailable, NotSent
from .validation import read_reply

DEFAULT_MODEL = "jev"


class HostedSystemOne:
    """Calls a hosted System One endpoint through the TypeSafe Python SDK.

    Install with the ``systemone`` extra and construct this explicitly. Nothing in
    the platform chooses it because a key happens to be set.
    """

    def __init__(self, *, model: str = DEFAULT_MODEL, client: Any = None) -> None:
        self._model = model
        if client is not None:
            self._client = client
            return
        try:
            from typesafe_sdk import TypeSafeClient  # type: ignore[import-not-found]
        except ImportError as exc:  # pragma: no cover - exercised only without the extra
            raise ConfigurationError(
                "the hosted judgment plane needs the 'systemone' extra. In your copy of the "
                "Causeway repository: pip install -e '.[systemone]'"
            ) from exc
        self._client = TypeSafeClient(model=model)

    @property
    def model_id(self) -> str:
        """The requested model. The reply names the served model."""
        return self._model

    def ask(self, state: State, questions: dict[str, Question]) -> JudgmentResult:
        """Evaluate every question against ``state`` in a single call.

        Questions are sent as raw wire dictionaries rather than SDK objects, so
        that a field the platform adds ahead of an SDK release still reaches
        the endpoint instead of being dropped on the floor.
        """
        wire = {key: question.to_wire() for key, question in questions.items()}
        fault = ""
        failure = JudgmentUnavailable
        try:
            response = self._client.system_one(state=state, questions=wire)
        except Exception as exc:
            fault = type(exc).__name__
            # A refusal on a retry tells us nothing about the first attempt.
            if isinstance(exc, NotSent):
                failure = NotSent
        if fault:
            # A provider's error text often quotes the request. Raised outside "except",
            # so that it does not reach a log through ``__context__`` either.
            raise failure(f"hosted judge: call failed ({fault}): check the endpoint and retry")

        return read_reply(response, questions)

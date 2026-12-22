"""What retrieval and memory both ask of a run's envelope."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from ..contracts.delegation import Delegation, SignedDelegation
from ..contracts.identity import DataClass
from ..errors import DelegationExpired

EnvelopeCheck = Callable[[SignedDelegation], None]
"""Verifies a signature and audience, raising if either is wrong. Pass one wherever an
envelope can arrive from another process; inside one process the platform minted it."""


def open_envelope(
    delegation: SignedDelegation, check: EnvelopeCheck | None, now: datetime
) -> Delegation:
    """The envelope's body, once it is authentic and in date."""
    if check is not None:
        check(delegation)
    if not delegation.body.is_live(now=now):
        raise DelegationExpired("the run's authority is outside its validity window")
    return delegation.body


def class_within(body: Delegation, data_class: DataClass, *, default: DataClass) -> bool:
    """Whether the envelope reaches ``data_class``; ``default`` caps one that is silent."""
    allowed = body.constraints.data_classes
    if allowed is not None:
        return data_class.value in allowed
    return data_class.rank <= default.rank

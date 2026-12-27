"""What retrieval and memory both ask of a run's envelope."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from ..contracts.delegation import Delegation, SignedDelegation
from ..contracts.identity import DataClass
from ..contracts.store import Store
from ..errors import DelegationExpired

EnvelopeCheck = Callable[[SignedDelegation], None]
"""Verifies a signature and audience, raising if either is wrong. Pass one wherever an
envelope can arrive from another process; inside one process the platform minted it."""


def _read_mark(run_id: str) -> str:
    # Parent and child share a run id. Like the model budget, this must also
    # reach a worker that takes over the run or approves its pending note.
    return f"{run_id}/subject-read"


def mark_subject_read(store: Store, run_id: str) -> None:
    """Only the presence of the key matters. Keep no subject or text here."""
    store.swap_run(_read_mark(run_id), {}, was=None)


def read_subject(store: Store, run_id: str) -> bool:
    return store.load_run(_read_mark(run_id)) is not None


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

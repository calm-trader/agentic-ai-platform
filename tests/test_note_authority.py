"""Working notes can follow historical reads, including refusals."""

from typing import Any

import pytest

from causeway.contracts.evidence import EventDomain
from causeway.contracts.store import EventDraft
from causeway.errors import ContractViolation
from guard_kit import CLERK, Desk


def test_refused_source(store: Any) -> None:
    run = Desk(store).run()
    run.remember("task", "First")
    store.append(EventDraft(
        EventDomain.MEMORY, "memory.read", run.run_id, run.tenant, CLERK.id,
        {"scope": "case", "public_code": "not_permitted"},
    ))
    assert run.remember("task", "Next").sources == ()
    assert run.recall("task").value == "Next"
    assert run.remember("time", "Morning").sources == ("note from memory",)


@pytest.mark.parametrize("payload", [
    {}, {"returned_count": True}, {"returned_count": False}, {"returned_count": 1.0},
    {"public_code": "unknown"}, {"public_code": "not_permitted", "returned_count": 1},
])
def test_unreadable_count(store: Any, payload: dict[str, Any]) -> None:
    run = Desk(store).run()
    store.append(EventDraft(
        EventDomain.MEMORY, "memory.read", run.run_id, run.tenant, CLERK.id, payload
    ))
    with pytest.raises(ContractViolation, match=r"memory\.read: invalid count: check the record"):
        run.remember("task", "Next")

"""Only the platform may record a platform refusal."""

from causeway.sdk import AgentRun


def test_no_public_reject() -> None:
    assert not hasattr(AgentRun, "reject")

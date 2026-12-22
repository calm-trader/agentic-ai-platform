# ruff: noqa
import dataclasses

from causeway.contracts import PolicyDecision, SignedDelegation, Vote
from causeway.contracts import action, delegation, store


def forge(body, decision: PolicyDecision):
    SignedDelegation(body=body, signature="", key_id="", algorithm="none")  # expect: CWL113
    PolicyDecision(decision_id="d")  # expect: CWL113
    Vote(approval_id="a")  # expect: CWL113
    delegation.Delegation(delegation_id="d")  # expect: CWL113
    store.ActionRecord(intent=None)  # expect: CWL113
    action.ExecutionReceipt(action_id="a")  # expect: CWL113
    return dataclasses.replace(decision, effect="allow")  # expect: CWL113

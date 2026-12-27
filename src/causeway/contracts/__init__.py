"""Canonical platform contracts.

Teams are free to choose an approved orchestration implementation; they are not
free to invent new trust contracts. This package holds the stable seams: the
types that cross the proposal/execution boundary, and the protocols that every
platform service implements.

Everything here is data or a ``Protocol``. Nothing in this package performs
I/O, calls a model, or executes a side effect, which is what lets a team read
the whole trust model in one sitting.
"""

from .action import ActionIntent, CredentialGrant, ExecutionReceipt, ResultClass
from .delegation import BreakGlass, Constraints, Delegation, SignedDelegation
from .evidence import EventDomain, EvidenceEvent
from .facts import Fact, FactCondition, FactProvider, FactRequest
from .human import ApprovalItem, ApprovalRequirement, DecisionOutcome, EvidencePacket, Vote
from .identity import (
    AuthStrength,
    DataClass,
    Principal,
    PrincipalKind,
    SignInVerifier,
    WorkloadIdentity,
)
from .judgment import (
    Answer,
    Choice,
    ChoiceAnswer,
    JudgmentResult,
    Noul,
    NoulAnswer,
    Question,
    Score,
    ScoreAnswer,
    State,
    SystemOne,
    Usage,
)
from .labels import DataLabel, Fallback, LabelScheme
from .limits import Limit, LimitCheck, LimitScope
from .policy import DecisionTier, Effect, Obligation, PolicyDecision, PublicCode
from .purpose import Purpose, PurposeRegistry
from .risk import FLOOR, RiskTier, Touches
from .store import ActionRecord, ActionStatus, ChainHead, EventDraft, Store

__all__ = [
    "FLOOR",
    "ActionIntent",
    "ActionRecord",
    "ActionStatus",
    "Answer",
    "ApprovalItem",
    "ApprovalRequirement",
    "AuthStrength",
    "BreakGlass",
    "ChainHead",
    "Choice",
    "ChoiceAnswer",
    "Constraints",
    "CredentialGrant",
    "DataClass",
    "DataLabel",
    "DecisionOutcome",
    "DecisionTier",
    "Delegation",
    "Effect",
    "EventDomain",
    "EventDraft",
    "EvidenceEvent",
    "EvidencePacket",
    "ExecutionReceipt",
    "Fact",
    "FactCondition",
    "FactProvider",
    "FactRequest",
    "Fallback",
    "JudgmentResult",
    "LabelScheme",
    "Limit",
    "LimitCheck",
    "LimitScope",
    "Noul",
    "NoulAnswer",
    "Obligation",
    "PolicyDecision",
    "Principal",
    "PrincipalKind",
    "PublicCode",
    "Purpose",
    "PurposeRegistry",
    "Question",
    "ResultClass",
    "RiskTier",
    "Score",
    "ScoreAnswer",
    "SignInVerifier",
    "SignedDelegation",
    "State",
    "Store",
    "SystemOne",
    "Touches",
    "Usage",
    "Vote",
    "WorkloadIdentity",
]

"""Shared builders for the data protection tests.

``FakeStore`` is a stand-in for the real store, which is built separately. It keeps the
drafts it is given and the two pieces of state the gateway reads: run labels and
switches. It is not the thing under test here. It does refuse an open payload field
that holds prose or a mapping, because the real one does.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from causeway.canonical import canonical_json
from causeway.contracts.delegation import Constraints, Delegation, SignedDelegation
from causeway.contracts.identity import DataClass, Principal, PrincipalKind, WorkloadIdentity
from causeway.contracts.labels import DataLabel, Fallback, LabelScheme
from causeway.contracts.purpose import Purpose, PurposeRegistry
from causeway.contracts.risk import Touches
from causeway.contracts.store import EventDraft
from causeway.protect.vault import TokenVault
from causeway.registry.capability import (
    OPEN,
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
    OutputSpec,
    Text,
)

NOW = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)

LABELS = LabelScheme(
    [
        DataLabel("ssn", "Social security number", DataClass.REGULATED),
        DataLabel("phi", "Health information", DataClass.REGULATED),
        DataLabel("mrn", "Medical record number", DataClass.RESTRICTED),
        DataLabel("salary", "Pay", DataClass.RESTRICTED),
        DataLabel("notes", "Therapy notes", DataClass.REGULATED, fallback=Fallback.WITHHOLD),
        DataLabel("cvv", "Card verification code", DataClass.REGULATED, storable=False),
    ]
)

PURPOSES = PurposeRegistry(
    [
        Purpose("treatment", "Treatment"),
        Purpose("referral", "Referral", parent="treatment"),
        Purpose("payment", "Payment"),
    ]
)


class Tags:
    """A keyed tagger, as the platform signer provides."""

    def __init__(self, key: bytes = b"test-key") -> None:
        self._key = key

    def tag(self, context: str, value: str) -> str:
        return hmac.new(self._key, f"{context}\0{value}".encode(), hashlib.sha256).hexdigest()


@dataclass
class FakeStore:
    """Records drafts. See the module docstring for what it is not."""

    drafts: list[EventDraft] = field(default_factory=list)
    run_labels: dict[str, frozenset[str]] = field(default_factory=dict)
    run_classes: dict[str, DataClass] = field(default_factory=dict)
    runs: dict[str, Mapping[str, Any]] = field(default_factory=dict)
    off: set[str] = field(default_factory=set)
    broken: bool = False

    def append(self, event: EventDraft) -> SimpleNamespace:
        if self.broken:
            raise RuntimeError("the store is down")
        for key, value in event.payload.items():
            assert not isinstance(value, Mapping), key
            assert not (isinstance(value, str) and " " in value), key
        self.drafts.append(event)
        return SimpleNamespace(sequence=len(self.drafts))

    def add_run_labels(self, run_id: str, labels: frozenset[str]) -> frozenset[str]:
        self.run_labels[run_id] = self.run_labels.get(run_id, frozenset()) | labels
        return self.run_labels[run_id]

    def raise_run_class(
        self, run_id: str, data_class: DataClass = DataClass.PUBLIC
    ) -> DataClass:
        held = self.run_classes.get(run_id, DataClass.PUBLIC)
        self.run_classes[run_id] = max(held, data_class, key=lambda item: item.rank)
        return self.run_classes[run_id]

    def marks_since(
        self, tenant: str, principal_id: str, subject: str | None, since: datetime
    ) -> tuple[frozenset[str], DataClass]:
        # This stand-in has no other runs. Cross-run tests use both real stores.
        return frozenset(), DataClass.PUBLIC

    def switched_off(self, scopes: Sequence[str]) -> str | None:
        return next((scope for scope in scopes if scope in self.off), None)

    def load_run(self, run_id: str) -> Mapping[str, Any] | None:
        return self.runs.get(run_id)

    def swap_run(
        self,
        run_id: str,
        state: Mapping[str, Any],
        *,
        was: Mapping[str, Any] | None,
        event: EventDraft | None = None,
    ) -> bool:
        if self.runs.get(run_id) != was:
            return False
        if event is not None:
            self.append(event)
        self.runs[run_id] = state
        return True

    def types(self) -> list[str]:
        return [draft.event_type for draft in self.drafts]

    def open_text(self) -> str:
        return "".join(canonical_json(draft.payload) for draft in self.drafts)

    def all_text(self) -> str:
        return self.open_text() + "".join(
            canonical_json(draft.protected or {}) for draft in self.drafts
        )


def vault(run_id: str = "run_1", **options: Any) -> TokenVault:
    return TokenVault(Tags(), run_id, LABELS, **options)


def principal(name: str = "dana", tenant: str = "north", *entitlements: str) -> Principal:
    return Principal(
        id=name,
        kind=PrincipalKind.HUMAN,
        tenant=tenant,
        entitlements=frozenset(entitlements),
    )


def envelope(
    who: Principal | None = None,
    *,
    run_id: str = "run_1",
    purpose: str = "treatment",
    subject: str | None = None,
    constraints: Constraints | None = None,
    issued_at: datetime = NOW,
) -> SignedDelegation:
    person = who or principal()
    body = Delegation(
        delegation_id=f"dlg_{run_id}",
        principal=person,
        workload=WorkloadIdentity("agent", "1", "test"),
        tenant=person.tenant,
        domain="care",
        run_id=run_id,
        capabilities=frozenset({"release_record"}),
        purpose=purpose,
        constraints=constraints or Constraints(),
        audience="tool-gateway",
        nonce="n",
        issued_at=issued_at,
        expires_at=issued_at + timedelta(minutes=10),
        policy_context_hash="p",
        subject=subject,
    )
    return SignedDelegation(body, "sig", "k1", "test")


def capability(**changes: Any) -> Capability:
    """A disclosure of a record to an outside party."""
    settings: dict[str, Any] = {
        "id": "release_record",
        "version": "1",
        "owner": "records",
        "domain": "care",
        "summary": "Release a record",
        "touches": Touches.NOTHING,
        "arguments": (
            ArgumentSpec(
                "patient",
                ArgumentType.STRING,
                "Record number",
                pattern=r"MRN-\d+",
                accepts_labels=frozenset({"mrn"}),
            ),
            ArgumentSpec(
                "message",
                ArgumentType.STRING,
                "Cover note",
                text=Text.SEARCH_WORDS, max_length=500,
                required=False,
                accepts_labels=frozenset({"phi"}),
            ),
            ArgumentSpec("comment", ArgumentType.STRING, "Internal comment", required=False,
                         text=Text.SEARCH_WORDS, max_length=500),
            ArgumentSpec("pay", ArgumentType.DECIMAL, "Pay", required=False),
            ArgumentSpec(
                "recipient",
                ArgumentType.ENUM,
                "Who receives it",
                choices=("clinic", "lab"),
            ),
        ),
        "bindings": ArgumentBindings(destination="recipient"),
        "destinations": frozenset({"clinic", "lab"}),
        "outputs": (
            OutputSpec("status", OPEN), OutputSpec("record", "phi"), OutputSpec("mrn", "mrn"),
        ),
        "handler": lambda intent, grant: CapabilityResult(),
    }
    return Capability(**{**settings, **changes})


__all__ = [
    "LABELS",
    "NOW",
    "PURPOSES",
    "Decimal",
    "FakeStore",
    "Tags",
    "capability",
    "envelope",
    "principal",
    "vault",
]


class PersonalNotes:
    """A test directory confirms the preference belongs to the signed-in person."""

    names = frozenset({"notes.owner"})

    def fetch(self, request: Any) -> Any:
        from causeway.gateway.facts import answer

        return answer(request, holds=request.resource == request.principal_id,
                      source="directory", ref="owner")


def with_notes(spec: Any) -> Any:
    from dataclasses import replace

    from causeway.contracts.facts import FactCondition
    from causeway.policy.pack import PackKind, PolicyPack, Rule, RuleEffect

    grant = Rule("keep", RuleEffect.ALLOW, capabilities=frozenset({"memory.keep"}),
                 facts=(FactCondition("notes.owner"),))
    notes = PolicyPack("notes", "1", PackKind.DOMAIN, (grant,), frozenset({"memory"}))
    roles = spec.roles.union(*(c.approval.authority for c in spec.capabilities if c.approval))
    return replace(spec, roles=roles | {"platform-approver"},
                   domain_packs=(*spec.domain_packs, notes),
                   fact_providers=(*spec.fact_providers, PersonalNotes()))


def allow_notes(desk: Any) -> None:
    from causeway.sdk import Platform

    desk.platform = Platform.build(
        with_notes(desk.platform.spec), clock=lambda: desk.now, store=desk.store,
        signer=desk.platform.signer, judge=desk.judge,
    )

"""The desk as it runs for real: ``claims_desk.production:desk``.

The key service and the judge model of this fictional insurer are not reachable from this
folder, so two small objects stand for them. Starting asks neither of them anything.
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any

from causeway.authority.signer import HmacSigner
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.identity import Principal
from causeway.errors import CredentialUnavailable
from causeway.registry.capability import Capability
from causeway.registry.models import ModelCard, ModelCatalog, ModelKind, Validation
from causeway.sdk.platform import PRODUCTION, Platform
from causeway.stores import SqliteStore

from .app import build
from .office import Office

ROOT = Path(__file__).resolve().parents[1]
JUDGE = ModelCard(
    id="desk-judge", kind=ModelKind.SYSTEM_ONE,
    version="3",
    provider="example-mutual",
    serves=frozenset({"desk-judge-v3"}),
    validation=Validation(
        "synthetic-review-3", 500, "Model Review Lead", date(2026, 12, 1), date(2027, 12, 1)
    ),
    max_call_tokens=20_000,
)


class DeskBroker:
    """The insurer's credential service is unavailable in the eval."""

    sandbox = False

    def mint(
        self, *, intent: ActionIntent, capability: Capability, fields: frozenset[str] | None,
        audience: str, now: datetime,
    ) -> CredentialGrant:
        raise CredentialUnavailable("the credential service is offline")


class DeskSignIn:
    """Never accept a made-up token in place of the site's sign-in."""

    def verify(self, token: str, *, now: datetime) -> Principal:
        raise ConnectionError("the identity provider is offline")


class DeskJudge:
    """The judge model behind the insurer's own gateway."""

    model_id = JUDGE.id

    def ask(self, state: Any, questions: Any) -> Any:
        """Not from here."""
        raise ConnectionError("the judge model answers only inside the insurer's network")


def key_service() -> HmacSigner:
    """Stands for the insurer's key service, which gives the same key at every start."""
    return HmacSigner({"desk-live": b"stands-for-a-key-from-a-service!"}, "desk-live")


def desk() -> Platform:
    """The real desk."""
    return Platform.build(
        build(Office.load(ROOT / "office.json")),
        environment=PRODUCTION,
        can_read_packet=lambda reader, queue, tenant: False,
        store=SqliteStore(ROOT / "production.db"),
        signer=key_service(),
        credentials=DeskBroker(),
        sign_in=DeskSignIn(),
        release=ROOT / "release.json",
        judge=DeskJudge(),
        judge_model_id=JUDGE.id,
        catalog=ModelCatalog([JUDGE]),
    )

"""The desk as it runs for real: ``claims_desk.production:desk``.

The key service and the judge model of this fictional insurer are not reachable from this
folder, so two small objects stand for them. Starting asks neither of them anything.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from causeway.authority.signer import HmacSigner
from causeway.registry.models import ModelCard, ModelCatalog, ModelStatus
from causeway.sdk.platform import PRODUCTION, Platform
from causeway.stores import SqliteStore

from .app import build
from .office import Office

ROOT = Path(__file__).resolve().parents[1]
JUDGE = ModelCard(
    id="desk-judge", version="3", provider="Example Mutual", status=ModelStatus.VALIDATED
)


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
        store=SqliteStore(ROOT / "production.db"),
        signer=key_service(),
        judge=DeskJudge(),
        judge_model_id=JUDGE.id,
        catalog=ModelCatalog([JUDGE]),
    )

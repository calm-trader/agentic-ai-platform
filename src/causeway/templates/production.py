"""Supply the site's services and the gate proof for this build."""

from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from causeway.authority.signer import Signer
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.identity import Principal, SignInVerifier
from causeway.contracts.judgment import SystemOne
from causeway.contracts.store import Store
from causeway.registry.capability import Capability
from causeway.registry.models import ModelCatalog
from causeway.sdk.app import AppSpec
from causeway.sdk.platform import PRODUCTION, Platform


class Broker(ABC):
    """Implement mint against the site's credential service."""

    sandbox = False

    @abstractmethod
    def mint(
        self, *, intent: ActionIntent, capability: Capability, fields: frozenset[str] | None,
        audience: str, now: datetime,
    ) -> CredentialGrant:
        """Request just this action, resource and audience for at most 15 minutes."""


def production(
    spec: AppSpec, *, store: Store, signer: Signer, credentials: Broker,
    sign_in: SignInVerifier, judge: SystemOne, judge_model_id: str,
    catalog: ModelCatalog, release: Path, can_read_packet: Callable[[Principal, str, str], bool],
) -> Platform:
    """Use platform.sign_in(token) for the caller and for each reviewer."""
    return Platform.build(
        spec, environment=PRODUCTION, store=store, signer=signer, credentials=credentials,
        sign_in=sign_in, judge=judge, judge_model_id=judge_model_id, catalog=catalog,
        release=release, can_read_packet=can_read_packet,
    )

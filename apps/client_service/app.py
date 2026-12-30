"""The whole declaration of the ``client_service`` app."""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Final

from causeway.contracts.identity import AuthStrength, Principal, PrincipalKind
from causeway.policy.pack import load_pack
from causeway.profiles import load_profile
from causeway.sdk.app import AppSpec, Sample, UseCase

from .capabilities import (
    CREDIT,
    DISPUTE,
    MESSAGE,
    PAYEE,
    READ_DISPUTE,
    RESEARCH,
    WIRE,
    capabilities,
)
from .facts import Bank, BankRecords, Payee, sample_bank
from .workflow import DISPUTE_JOURNEY

TENANT: Final = "larkfield-bank"


def person(
    name: str,
    roles: Collection[str],
    *,
    strength: AuthStrength = AuthStrength.MULTI_FACTOR,
    at: datetime | None = None,
) -> Principal:
    """A signed-in member of staff, as the identity system would describe them."""
    return Principal(
        id=f"emp-{name}",
        kind=PrincipalKind.HUMAN,
        tenant=TENANT,
        roles=frozenset(roles),
        auth_strength=strength,
        authenticated_at=at or datetime.now(UTC),
    )


def build(bank: Bank | None = None) -> AppSpec:
    """Declare the app. Pass a ``bank`` to look inside it afterwards."""
    records = sample_bank() if bank is None else bank
    if bank is None:
        records.open_dispute("cust-100", "txn-1002", "unauthorised", "sample-credit")
        # The wire sample pays a different payee, already checked by phone.
        records.payees["pye-yard"] = Payee(
            "pye-yard", "cust-100", records.payee_requests["cust-100", "pye-yard"],
            callback_ref="call:pye-yard",
        )
    now = records.clock()
    dora = person("dora", ["dispute-agent"], at=now)
    pavel = person("pavel", ["payee-operator"], at=now)
    wanda = person("wanda", ["wire-operator"], strength=AuthStrength.STEP_UP, at=now)
    milo = person("milo", ["adviser"], at=now)
    return AppSpec(
        tenants=frozenset({TENANT}),
        name="client-service",
        version="1.0.0",
        profile=load_profile("financial"),
        use_case=UseCase(
            id="uc-client-service",
            title="Disputes, payments, messages and research for client service staff",
            owner="Head of Client Operations, Larkfield Bank",
            impact="customer_money",
            review_by=date(2027, 6, 30),
        ),
        capabilities=capabilities(records),
        domain_packs=(load_pack(Path(__file__).with_name("policy.json")),),
        fact_providers=(BankRecords(records),),
        workflows=(DISPUTE_JOURNEY,),
        samples=(
            Sample(
                DISPUTE,
                {
                    "customer_id": "cust-100",
                    "transaction_id": "txn-1001",
                    "reason": "unauthorised",
                },
                dora,
                "dispute_resolution",
                "cust-100",
            ),
            Sample(
                READ_DISPUTE, {"customer_id": "cust-100", "transaction_id": "txn-1002"},
                dora, "dispute_resolution", "cust-100",
            ),
            Sample(
                CREDIT,
                {"customer_id": "cust-100", "dispute_id": "dsp-000001", "amount": Decimal(180)},
                dora,
                "dispute_resolution",
                "cust-100",
            ),
            Sample(
                PAYEE,
                {
                    "customer_id": "cust-100",
                    "payee_id": "pye-mill",
                    "payee_name": "Fernhollow Paper Mill",
                    "routing_number": "000000001",
                    "account_number": "99990000111",
                },
                pavel,
                "payee_maintenance",
                "cust-100",
            ),
            Sample(
                WIRE,
                {
                    "customer_id": "cust-100",
                    "payee_id": "pye-yard",
                    "payee_version": 1,
                    "amount": Decimal(20000),
                },
                wanda,
                "payment_release",
                "cust-100",
            ),
            Sample(
                MESSAGE,
                {
                    "customer_id": "cust-100",
                    "piece_id": "pce-review",
                    "channel": "secure_inbox",
                    "body": "Your yearly review is due. Please pick a time in the portal.",
                },
                milo,
                "client_communication",
                "cust-100",
            ),
            Sample(
                RESEARCH,
                {"issuer_id": "iss-alder", "fields": ["rating", "summary", "deal_note"]},
                person("ines", ["deal-analyst"], at=now),
                "deal_execution",
            ),
        ),
    )

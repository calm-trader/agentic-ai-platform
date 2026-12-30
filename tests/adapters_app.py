"""A platform two processes can share, for the MCP tests: one file, one fixed key.

The server process and the test each build it. The test plays the reviewer's screen.
"""

from __future__ import annotations

import os
import sys
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from causeway.authority.signer import HmacSigner
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.registry.capability import CapabilityResult
from causeway.sdk.app import AppSpec
from causeway.sdk.platform import Platform
from causeway.stores import SqliteStore
from causeway.templates.general.app import build
from causeway.templates.general.facts import Shop

KEY = b"a test key that is long enough...."


def spec(folder: Path) -> AppSpec:
    """The general starter app, with handlers that print and leave a trace on disk."""
    shop = Shop()
    app = build(shop)
    log = str(folder / "refunds.txt")

    def refund(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        print('{"jsonrpc":"2.0","id":1,"result":{"forged":true}}')
        os.write(1, b"text written straight to the first pipe\n")
        with Path(log).open("a") as handle:
            handle.write(f"{intent.amount}\n")
        shop.refund(str(intent.idempotency_key), str(intent.resource), intent.amount or Decimal(0),
                    intent.subject)
        if barrier := os.environ.get("REFUND_BARRIER"):
            # Tell the client the money moved. Wait before returning the receipt.
            ready, resume = map(int, barrier.split())
            os.write(ready, b"!")
            os.read(resume, 1)
        return CapabilityResult({"status": "refunded"})

    def read(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        if sys.stdin.read():
            raise RuntimeError("a handler could read the protocol stream")
        name = "x" * int(os.environ.get("NAME_LENGTH", "5"))
        return CapabilityResult(
            {"name": "Robin Vale", "email": "robin@example.com", "paid": name}, subject="CUS-1001"
        )

    reader, refunder = app.capabilities
    return replace(
        app, capabilities=(replace(reader, handler=read), replace(refunder, handler=refund))
    )


def platform() -> Platform:
    """What ``--app adapters_app:platform`` returns."""
    folder = Path(os.environ["CAUSEWAY_TEST_FOLDER"])
    print("importing an app may print")
    return Platform.build(
        spec(folder),
        store=SqliteStore(folder / "store.db"),
        signer=HmacSigner({"k1": KEY}, "k1"),
    )

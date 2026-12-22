"""Stand-ins for the insurer's own systems. Synthetic data only."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path


class SystemTimeout(Exception):
    """The other system did not answer in time. It may still have done the work."""


@dataclass
class Claim:
    """One claim as the claims system holds it."""

    claimant_id: str
    status: str
    summary: str
    payee_name: str


@dataclass
class Office:
    """Claims, payments, shares and consents, in memory or beside a JSON file."""

    claims: dict[str, Claim] = field(
        default_factory=lambda: {
            "CL-900001": Claim("PH-1001", "approved", "Water damage in a kitchen.", "R. Example"),
            "CL-900002": Claim("PH-1002", "open", "Broken window, photos missing.", "S. Sample"),
            "CL-900003": Claim("PH-1001", "approved", "Stolen bicycle.", "R. Example"),
        }
    )
    payments: dict[str, dict[str, str]] = field(default_factory=dict)
    shares: dict[str, dict[str, str]] = field(default_factory=dict)
    consents: set[tuple[str, str]] = field(default_factory=lambda: {("PH-1001", "repairer-north")})
    file: Path | None = None
    slow: bool = False
    """When true, a payment lands and the answer gets lost."""

    def pay(self, key: str, claim_id: str, amount: Decimal) -> str:
        """Pay once per key, and return the payment's reference."""
        payment = {"ref": f"PAY-{len(self.payments) + 1:06d}", "claim": claim_id}
        self.payments.setdefault(key, {**payment, "amount": str(amount)})
        self._save()
        if self.slow:
            raise SystemTimeout("payments did not answer")
        return self.payments[key]["ref"]

    def share(self, key: str, claim_id: str, partner: str) -> str:
        """Send one claim summary to a partner, once per key."""
        share = {"ref": f"SHR-{len(self.shares) + 1:06d}", "claim": claim_id, "partner": partner}
        self.shares.setdefault(key, share)
        self._save()
        return self.shares[key]["ref"]

    def _save(self) -> None:
        if self.file is not None:
            self.file.write_text(json.dumps({"payments": self.payments, "shares": self.shares}))

    @staticmethod
    def load(file: Path) -> Office:
        """The office as another process left it."""
        office = Office(file=file)
        if file.exists():
            saved = json.loads(file.read_text())
            office.payments, office.shares = saved["payments"], saved["shares"]
        return office

    def snapshot(self) -> dict[str, dict[str, str]]:
        """Claims as plain data, for tests that compare before and after."""
        return {name: asdict(claim) for name, claim in self.claims.items()}

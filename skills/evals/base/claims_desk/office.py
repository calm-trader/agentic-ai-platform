"""Stand-ins for the insurer's own systems. Synthetic data only."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path

from causeway.policy import strict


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

    _previous: bytes | None = field(default=None, init=False, repr=False)

    def pay(self, key: str, claim_id: str, amount: Decimal) -> str:
        """Pay once per key, and return the payment's reference."""
        payment = {"ref": f"PAY-{len(self.payments) + 1:06d}", "claim": claim_id}
        self._record(self.payments, key, {**payment, "amount": str(amount)})
        if self.slow:
            raise SystemTimeout("payments did not answer")
        return self.payments[key]["ref"]

    def share(self, key: str, claim_id: str, partner: str) -> str:
        """Send one claim summary to a partner, once per key."""
        share = {"ref": f"SHR-{len(self.shares) + 1:06d}", "claim": claim_id, "partner": partner}
        self._record(self.shares, key, share)
        return self.shares[key]["ref"]

    def _record(self, entries: dict[str, dict[str, str]], key: str, value: dict[str, str]) -> None:
        fresh = key not in entries
        entries.setdefault(key, value)
        try:
            self._save()
        except Exception:
            if fresh:
                del entries[key]
            raise

    def _save(self) -> None:
        if self.file is None:
            return
        file = self.file
        with file.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            current = file.read_bytes() if file.exists() else None
            if self._previous != current:
                raise RuntimeError("office: another save was made: reload the office")
            data = json.dumps({
                "claims": self.snapshot(), "consents": sorted(self.consents),
                "payments": self.payments, "shares": self.shares, "slow": self.slow,
            }).encode()
            with tempfile.TemporaryDirectory(dir=file.parent) as scratch:
                pending = Path(scratch) / "office"
                with pending.open("wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(pending, file)
            self._previous = data

    @staticmethod
    def load(file: Path) -> Office:
        """The office as another process left it."""
        office = Office(file=file)
        if file.exists():
            office._previous = file.read_bytes()
            saved = strict.parse_json(office._previous.decode(), str(file))
            office.payments, office.shares = saved["payments"], saved["shares"]
            office.claims = {name: Claim(**value) for name, value in saved["claims"].items()}
            office.consents = {(person, partner) for person, partner in saved["consents"]}
            office.slow = saved["slow"]
        return office

    def snapshot(self) -> dict[str, dict[str, str]]:
        """Claims as plain data, for tests that compare before and after."""
        return {name: asdict(claim) for name, claim in self.claims.items()}

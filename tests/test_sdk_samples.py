"""A sample's subject comes from the argument its capability binds, when it is left out."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from causeway.templates.general.app import build


def test_the_subject_is_the_bound_argument_unless_the_sample_says_otherwise() -> None:
    spec = build()
    bare = tuple(replace(s, subject=None) for s in spec.samples)
    assert [s.subject for s in replace(spec, samples=bare).samples] == [
        "CUS-1001", "CUS-1001", "CUS-1002", "CUS-1002",
    ]
    named = (replace(bare[0], subject="CUS-9"), replace(bare[1], arguments={}))
    assert [s.subject for s in replace(spec, samples=named).samples] == ["CUS-9", None]
    assert replace(spec, capabilities=(), samples=bare).samples == bare


def test_a_recall_request_is_no_undo(tmp_path: Path) -> None:
    import re
    import runpy
    from decimal import Decimal

    guides = Path(__file__).resolve().parents[1] / "docs" / "guides"
    guide = (guides / "a-threshold-an-undo-and-a-never.md").read_text()
    blocks = re.findall(r"```python (?:file|add) invoices.py\n(.*?)```", guide, re.S)
    script = tmp_path / "invoices.py"
    script.write_text("\n\n".join(blocks))
    app = runpy.run_path(str(script))
    payment, request = app["pay_invoice"], app["recall_payment"]
    assert payment.irreversible and payment.compensation_capability is None
    assert request.irreversible and request.asks_a_person
    ledger = app["ledger"]
    ledger.pay("payment", "INV-100", "SUP-10", Decimal(120))
    ledger.recall("request", "INV-100", "SUP-10")
    invoice = ledger.invoices["INV-100"]
    assert invoice.open == 0 and invoice.recalled == {"request"}

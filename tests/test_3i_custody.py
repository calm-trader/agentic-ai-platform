"""An officer can read the terms. A missing promise stops disposal."""
from dataclasses import replace
from datetime import timedelta

import pytest

from causeway.contracts.identity import AuthStrength
from causeway.errors import ContractViolation, EvidenceChainBroken
from guard_kit import AUDITOR, LEND


def test_access(desk):
    run = desk.run()
    receipt = run.act("lend_tool", LEND, key="loan")
    run.end()
    see = desk.platform.custody
    (answer,) = see(action_id=receipt.action_id, reader=AUDITOR)
    assert answer.state == "kept"
    assert "M-1001" not in answer.words()
    assert answer in run.report(reader=AUDITOR).custody
    ref = next(e.subject_ref for e in desk.store.events(run_id=run.run_id) if e.subject_ref)
    assert answer in see(reader=AUDITOR, subject_ref=ref)
    for reader in (replace(AUDITOR, tenant="elsewhere"),
                   replace(AUDITOR, auth_strength=AuthStrength.UNAUTHENTICATED)):
        with pytest.raises(ContractViolation):
            see(run_id=run.run_id, reader=reader)
    with pytest.raises(ContractViolation, match="name one run"):
        see(reader=AUDITOR)


@pytest.mark.parametrize("setting", ["minimum:action:%", "minimum:detail:%",
                                     "minimum:run:%", "longest_limit_window_us",
                                     "schedule:%", "plan:%", "retention_days"])
def test_promises(desk, setting):
    run = desk.run()
    run.act("lend_tool", LEND, key="loan")
    run.end()
    store = desk.store
    store.verify()
    with store._transaction() as db:
        assert db.execute("DELETE FROM settings WHERE name LIKE ?", (setting,)).rowcount
    head = store.head()
    with pytest.raises(EvidenceChainBroken):
        store.verify()
    with pytest.raises(EvidenceChainBroken):
        store.dispose(before=desk.now - timedelta(days=4000), authority="records",
                      retention_class=desk.platform.spec.profile.default_retention)
    assert store.head() == head


def test_cli(desk, monkeypatch, capsys):
    import json
    from types import SimpleNamespace

    from causeway.cli import check, main

    run = desk.run()
    receipt = run.act("lend_tool", LEND, key="loan")
    run.end()
    p = desk.platform
    monkeypatch.setattr(check, "load_app", lambda app: SimpleNamespace(built=p))
    monkeypatch.setattr(type(p), "sign_in", lambda self, token: {"ticket": AUDITOR}[token])
    monkeypatch.setattr("builtins.input", lambda: "ticket")
    assert main(["evidence", "custody", "--app", "desk:build", "--action", receipt.action_id,
                 "--json"]) == 0
    text = capsys.readouterr().out
    (answer,) = json.loads(text)
    assert answer["state"] == "kept" and answer["reference"] == receipt.action_id
    assert "ticket" not in text and "M-1001" not in text

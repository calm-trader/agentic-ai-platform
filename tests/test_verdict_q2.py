"""Commands must finish reading, checking and closing before they give one answer."""

import errno
import json
import os
import shutil
import sys
from dataclasses import replace

import pytest
from skills.evals.base.claims_desk.app import build as claims

from causeway.authority.signer import HmacSigner
from causeway.cli import check, proof
from causeway.cli.loading import CannotRun
from causeway.evidence import anchor, events, export_jsonl, read_anchor, verify_jsonl, write_anchor
from causeway.lint import Finding, LintReport, Severity, Waiver
from causeway.sdk import Platform
from causeway.stores import MemoryStore, SqliteStore
from causeway.templates import write_template
from causeway.templates.general.app import build
from skills_support import SKILLS, capability, gate, policy, replay
from store_helpers import approval_for, draft, move, proposed, record
from test_cli_evidence import command
from test_receipt_progress import pending, settle
from test_skills_checks import incident_script as incident_script
from test_skills_checks import release as release

GENERAL = "causeway.templates.general.app:build"
HEALTH = "causeway.templates.healthcare.app:build"
LIVE = f"{__name__}:live"


def delivered(monkeypatch, checked):
    with MemoryStore() as store:
        answers = iter([None, checked, checked])
        desk, action = pending(store, lambda r: next(answers), lambda i, k: True)
        settle(desk, action)
        monkeypatch.setitem(globals(), "live", desk.platform)
        for ids in ((), (action,)):
            code, data = command("reconcile", "--app", LIVE, *ids)
            assert code == 1
            yield data["actions"][0]["result"]


@pytest.mark.parametrize("checked", [False, None])
def test_landed(monkeypatch, checked):
    for answer in delivered(monkeypatch, checked):
        assert answer == "happened, verification " + ("pending" if checked is None else "failed")


@pytest.fixture
def queue(tmp_path):
    path = tmp_path / "queue.db"
    with SqliteStore(path) as store:
        item = record(build="old")
        store.create_action(item, proposed(item))
        move(store, item, "human.approval_requested", approval=approval_for(item))
        return path, store.head()


def inspect(queue):
    path, head = queue
    code, data = command("gate", "--app", GENERAL, "--store", path, "--skip", "policy",
                         "--skip", "controls", "--skip", "conformance", "--skip", "lint")
    assert code == 0 and head.event_hash in str(data["parts"])
    assert data["waiting_under_other_build"] == 1


def test_waiting(queue):
    inspect(queue)


def test_rotation(queue, monkeypatch):
    path, _ = queue
    spare = path.with_name("spare.db")
    with SqliteStore(spare) as other:
        other.append(draft(events.RUN_STARTED))
    opened = check.StoreToCheck

    def rotate(path):
        store = opened(path)
        close = store.close

        def after():
            close()
            if spare.exists():
                path.rename(path.with_name("old.db"))
                spare.rename(path)

        monkeypatch.setattr(store, "close", after)
        return store

    monkeypatch.setattr(check, "StoreToCheck", rotate)
    inspect(queue)


def test_changed_head(queue, monkeypatch):
    path, _ = queue
    verify = check.verified_head

    def append(*args, **asked):
        head = verify(*args, **asked)
        with SqliteStore(path) as writer:
            writer.append(draft(events.RUN_STARTED))
        return head

    monkeypatch.setattr(check, "verified_head", append)
    code, data = command("gate", "--app", GENERAL, "--store", path, "--skip", "policy",
                         "--skip", "controls", "--skip", "conformance", "--skip", "lint")
    assert code == 2 and "evidence changed" in data["verdict"]


def simulate(app, name, *args):
    return command("policy", "simulate", "--app", app, name, "--all-facts", *args)


def test_decided():
    assert simulate(GENERAL, "order.read")[0] == 0
    assert simulate(GENERAL, "refund.issue", "--role", "visitor")[0] == 1
    assert simulate(HEALTH, "patient.send_message", "--signal", "injection_probability=0",
                    "--signal", "egress_probability=0.1")[0] == 0


def test_facts():
    code, result = simulate(HEALTH, "visit.read", "--fact", "relationship.treating=true",
                            "--fact", "patient.accepts_channel=false")
    assert code == 0 and result["facts_assumed"]["patient.accepts_channel"] is False


def test_partial():
    code, result = simulate("apps.benefits_casework.app:build", "determination.draft")
    assert code == 2 and not result["complete"] and result["effect"] == "allow"
    assert "injection_probability" in result["verdict"] and "egress" not in result["verdict"]
    for flags in ((), ("--signal", "injection_probability=0.1")):
        code, result = simulate(HEALTH, "patient.send_message", *flags)
        assert code == 2 and not result["ok"] and "egress_probability" in result["verdict"]


def test_closed_store(monkeypatch):
    with Platform.build(build()) as platform:
        monkeypatch.setitem(globals(), "live", platform)
        assert simulate(LIVE, "order.read")[0] == 0
    code, result = simulate(LIVE, "order.read")
    assert code == 2 and "closed" in result["verdict"] and "effect" not in result


def test_repeated(queue, tmp_path):
    path, _ = queue
    for args in (("evidence", "verify", "--store", "missing", "--store", path),
                 ("evidence", "export", tmp_path / "out", "--store", path, "--reason", "audit",
                  "--by", "desk", "--by=archive"),
                 ("demo", "--profile", "general", "--profile", "healthcare")):
        code, result = command(*args)
        assert code == 2 and "repeated option: give it once" in result["verdict"]
    assert not (tmp_path / "out").exists()
    answer = incident(tmp_path, "good", "--run", "open")
    assert answer.code == 2 and "repeated option" in answer.err


def incident(folder, factory, *more):
    (folder / "desk.py").write_text("""
print("loading incident")
from causeway.stores import MemoryStore
from causeway.conformance import _store_records as make
from causeway.evidence import events
from causeway.sdk import Platform
from causeway.templates.general.app import build
from causeway.errors import StoreUnavailable

class Store(MemoryStore):
    def close(self):
        print("closing incident")
        super().close()
        if self.fault:
            raise StoreUnavailable('close failed')

def good(fault=False):
    store = Store()
    store.fault = fault
    p = Platform.build(build(), store=store)
    for name in ('open', 'settled'):
        store.append(make.event(events.RUN_STARTED, run_id=name))
    return p

def bad():
    return good(True)
""")
    return replay(folder, "--platform", "desk:" + factory, *more, "--run", "settled")


def test_closed(tmp_path):
    answer = incident(tmp_path, "good")
    assert answer.code == 0 and answer.result["verdict"] == "passed"


def test_failed_close(tmp_path):
    answer = incident(tmp_path, "bad")
    assert answer.code == 2 and '"passed"' not in answer.out
    assert answer.result["state"] == "open" and "close failed" in answer.out


def sign(release, path, **changes):
    need = release.Condition("control:one", "Check access.", "Review lead")
    entry = dict(item=need.item, by="Équipe A", role=need.signs, on="2025-01-01",
                 evidence="Access review, section 6")
    path.write_text(json.dumps(dict(release="r", signoffs=[entry | changes])))
    rows, problems = release.signed([need], path, "r")
    return release.report("r", problems, rows, [], scope="fixture", as_json=True)


def test_signed(release, tmp_path):
    assert sign(release, tmp_path / "signoffs") == 0
    assert sign(release, tmp_path / "signoffs", by="Na") == 0


@pytest.mark.parametrize("field", ["role", "by"])
@pytest.mark.parametrize("value", [" tBd ", "TBD.", "TBD (awaiting approval)", "Pending approval"])
def test_placeholder(release, tmp_path, field, value):
    assert sign(release, tmp_path / "signoffs", **{field: value}) == 1


@pytest.fixture
def desk(tmp_path):
    return shutil.copytree(SKILLS / "evals/base", tmp_path / "desk")


@pytest.mark.parametrize("run", [capability, gate])
def test_notebook(desk, run):
    (desk / "claims_desk/review.ipynb").write_text('{"cells":[]}')
    answer = run(desk)
    assert answer.code == 2 and answer.result["state"] == "open"
    assert any(item["code"] == "CWL004" and item["incomplete"] and "review.ipynb" in item["where"]
               for item in answer.result["findings"])


def test_warning(release, monkeypatch):
    warning = Finding("CWL201", Severity.WARNING, "app.py", 1, "Review", "Check it")
    monkeypatch.setattr(release, "lint_paths", lambda *a, **kw: LintReport((warning,)))
    monkeypatch.setattr(release, "lint_app", lambda *a, **kw: LintReport(()))
    assert not list(release.linted(claims(), None))


def score(desk, value):
    path = desk / "policy_cases.json"
    table = json.loads(path.read_text())
    table[0]["signals"] = {"injection_probability": value}
    path.write_text(json.dumps(table))
    return policy(desk)


@pytest.mark.parametrize("number", [0.0, 0.1])
def test_decimal(desk, number):
    answer = score(desk, number)
    assert answer.code == 0 and answer.result["ok"]


def test_integer(desk):
    assert score(desk, 0).code == 0


@pytest.mark.parametrize("bad", [True, -0.1, 1.1, "0.1"])
def test_bad_signal(desk, bad):
    assert score(desk, bad).code == 2


@pytest.fixture
def review(monkeypatch):
    monkeypatch.syspath_prepend(str(SKILLS / "causeway-policy-review/scripts"))
    monkeypatch.delitem(sys.modules, "_support", raising=False)
    import check_policy

    yield check_policy
    sys.modules.pop("check_policy", None)
    sys.modules.pop("_support", None)


@pytest.fixture
def prohibited(desk):
    spec = claims()
    pack = spec.domain_packs[0]
    pack = replace(pack, rules=pack.rules[1:],
                   hard_deny_capabilities=pack.hard_deny_capabilities | {"claim.read"})
    spec = replace(spec, domain_packs=(pack,), samples=spec.samples[1:])
    table = json.loads((desk / "policy_cases.json").read_text())
    for case in table[:3]:
        case.update(expect="deny", reason="prohibited_autonomy")
    with Platform.build(spec) as platform:
        yield platform, table


def test_prohibited(review, prohibited):
    platform, table = prohibited
    assert not list(review.cases(platform, None, table))


def test_wrong_refusal(review, prohibited):
    platform, table = prohibited
    invalid = table[0] | {"arguments": {}, "reason": "validation_failed"}
    missing = list(review.cases(platform, None, [invalid, *table[3:]]))
    assert any(f.where == "claim.read" and "prohibited_autonomy" in f.problem for f in missing)


def test_missing_case(review, desk):
    table = json.loads((desk / "policy_cases.json").read_text())
    with Platform.build(claims()) as platform:
        assert not list(review.cases(platform, None, table))
        missing = list(review.cases(platform, None, table[1:]))
        assert any(f.where == "claim.read" and "permitted use" in f.problem for f in missing)


def waiver(path):
    return LintReport((), (Waiver("CWL206", str(path), 12, "Read only", True),))


def test_external(tmp_path, monkeypatch):
    sub = tmp_path / "work"
    sub.mkdir()
    monkeypatch.chdir(sub)
    with pytest.raises(CannotRun, match=r"outside.*run.*common parent"):
        proof.waiver_ids(waiver(tmp_path / "app.py"), "build")


def test_local():
    assert proof.waiver_ids(waiver("a/app.py"), "build")[0].startswith("waiver:CWL206:a/app.py:")


@pytest.fixture
def linkless(monkeypatch):
    def unsupported(*args):
        raise OSError(errno.ENOTSUP, "no links")

    monkeypatch.setattr(os, "link", unsupported)


def test_linkless(linkless, tmp_path):
    with MemoryStore() as store:
        note = anchor(store, HmacSigner())
        path = tmp_path / "note"
        try:
            write_anchor(note, path)
        except OSError as exc:
            pytest.fail(f"cannot write an ordinary anchor: {exc}")
        assert read_anchor(path) == note
        target = tmp_path / "events"
        assert export_jsonl(store, target) == verify_jsonl(target)
        assert target.stat().st_mode & 0o077 == 0
        assert write_template("general", "claims_desk", tmp_path)


def test_linkless_race(linkless, tmp_path):
    from causeway.publish import publish

    path = tmp_path / "report"

    def build_file(temp):
        temp.write_text("second")
        path.write_text("first")

    with pytest.raises(FileExistsError):
        publish(path, build_file, kind="file")
    assert path.read_text() == "first"


def test_copy_failure(linkless, tmp_path, monkeypatch):
    def stop(source, output):
        output.write(source.read(12))
        raise OSError("drive full")

    monkeypatch.setattr(shutil, "copyfileobj", stop)
    path = tmp_path / "events"
    with MemoryStore() as store:
        with pytest.raises(OSError, match="drive full"):
            export_jsonl(store, path, reader="desk", reason="check")
        assert not path.exists()
        assert store.events()[-1].event_type == events.EXPORT_REQUESTED


def factory_proof(tmp_path, monkeypatch, fault):
    from causeway.errors import StoreUnavailable
    from causeway.templates.general import app

    class Connection:
        def __init__(self, db):
            self.db = db

        def __getattr__(self, name):
            return getattr(self.db, name)

        def close(self):
            self.db.close()
            if fault:
                raise StoreUnavailable("close failed")

    def factory():
        platform = Platform.build(build())
        platform._store._db = Connection(platform._store._db)
        return platform

    monkeypatch.setattr(app, "factory", factory, raising=False)
    path = tmp_path / "proof"
    code, result = command("gate", "--app", app.__name__ + ":factory", "--proof", path)
    return code, result, path


def test_no_proof_after_failed_close(tmp_path, monkeypatch):
    code, result, path = factory_proof(tmp_path, monkeypatch, True)
    assert code == 2 and "close failed" in result["verdict"]
    assert not path.exists()


def test_factory_proof(tmp_path, monkeypatch):
    code, result, path = factory_proof(tmp_path, monkeypatch, False)
    assert code == 0 and result["ok"] and path.is_file()


def test_denied_score(capsys):
    from causeway.cli import main

    args = ["policy", "simulate", "--app", "apps.benefits_casework.app:build",
            "determination.draft", "--all-facts", "--signal", "injection_probability=0.99"]
    assert main(args) == 1
    assert "0.99" in capsys.readouterr().out


def test_replayed(incident_script, monkeypatch, capsys):
    with MemoryStore() as store:
        desk, action = pending(store, lambda r: None, lambda i, k: True)
        settle(desk, action)
        monkeypatch.setattr(incident_script, "load", lambda _: desk.platform)
        for more in ([], ["--reconcile"]):
            args = ["replay", "--platform", "desk", "--action", action, "--json", *more]
            monkeypatch.setattr(sys, "argv", args)
            assert incident_script.main() == 1
            doc = json.loads(capsys.readouterr().out)
            assert [f["problem"] for f in doc["findings"]] == ["landed, verification pending"]


def test_erased(monkeypatch):
    from datetime import timedelta

    from causeway.contracts.policy import Obligation
    from causeway.policy.pack import Rule, RuleEffect
    from causeway.profiles import load_profile
    from guard_kit import LEND, NOW, Desk, ToolLibrary

    profile = load_profile("general")
    schedule = replace(profile.retention[0], days=1)
    loans = ToolLibrary()
    ask = Rule("ask", RuleEffect.REQUIRE, capabilities=frozenset({"lend_tool"}),
               obligations=frozenset({Obligation.REQUIRE_HUMAN_APPROVAL}))
    now = NOW
    with MemoryStore(clock=lambda: now) as store:
        desk = Desk(store, loans, profile=replace(profile, retention=(schedule,)),
                    rules=(ask,))
        run, pause = desk.approved("lend_tool", LEND, key="paid")
        loans.confirms = None
        from causeway.errors import OutcomeUnknown

        with pytest.raises(OutcomeUnknown):
            desk.resume(pause)
        settle(desk, pause.action_id)
        run.end()
        now += timedelta(days=3)
        store.dispose(before=now - timedelta(days=1), retention_class=schedule.id,
                      authority="records")
        monkeypatch.setitem(globals(), "live", desk.platform)
        code, reply = command("reconcile", "--app", LIVE, pause.action_id)
        assert code == 0
        expected = "1 delivered, verification unanswered"
        assert reply["actions"][0]["result"] == expected
        code, reply = command("reconcile", "--app", LIVE)
        assert code == 0 and reply["actions"] == []


def stopped(reason):
    from causeway.policy.pack import Rule, RuleEffect

    spec = claims()
    pack = spec.domain_packs[0]
    deny = Rule("stop", RuleEffect.DENY, capabilities=frozenset({"claim.read"}),
                principal_roles=frozenset({"cleaner"}), reason_code=reason)
    return replace(spec, roles=spec.roles | {"cleaner"},
                   domain_packs=(replace(pack, rules=(*pack.rules, deny)),))


def test_named_denial(monkeypatch):
    with Platform.build(stopped("guardrail_missing")) as platform:
        monkeypatch.setitem(globals(), "live", platform)
        code, doc = simulate(LIVE, "claim.read", "--role", "cleaner")
        assert code == 1 and "rule stop denies" in doc["verdict"]


def test_reason_is_not_permission(review, desk):
    table = json.loads((desk / "policy_cases.json").read_text())
    with Platform.build(stopped("review")) as platform:
        cases = [table[2] | {"reason": "review"}, *table[3:]]
        issues = list(review.cases(platform, None, cases))
        assert any(f.where == "claim.read" and "permitted use" in f.problem for f in issues)


def test_recorded_statement(review, desk):
    spec = claims()
    pack = spec.domain_packs[0]
    pack = replace(pack, rules=tuple(r for r in pack.rules if r.id != "confirm-payment"),
                   hard_deny_capabilities=pack.hard_deny_capabilities | {"say.paid"})
    table = json.loads((desk / "policy_cases.json").read_text())
    with Platform.build(replace(spec, domain_packs=(pack,))) as platform:
        assert not list(review.cases(platform, None, table))


def test_widening(review, desk):
    old = desk / "policy.previous.json"
    spec = claims()
    approval = desk / "accepted.json"
    for by in ["Review lead", "TBD"]:
        approval.write_text(json.dumps({
            "from": review.load(old).artifact_digest,
            "to": spec.domain_packs[0].artifact_digest,
            "accepted_by": by,
            "widenings": [{"path": "limit", "reason": "Review complete"}],
        }))
        if by == "TBD":
            with pytest.raises(review.CannotCheck, match="accepted_by"):
                review.accepted(approval, spec, old)
        else:
            assert review.accepted(approval, spec, old) == {"limit": "Review complete"}


def test_noisy_lookup(incident_script, monkeypatch, capsys):
    def lookup(intent, key):
        print("checking status")
        return True

    with MemoryStore() as store:
        desk, action = pending(store, lambda r: None, lookup)
        monkeypatch.setattr(incident_script, "load", lambda _: desk.platform)
        args = ["replay", "--platform", "desk", "--action", action, "--json", "--reconcile"]
        monkeypatch.setattr(sys, "argv", args)
        assert incident_script.main() == 1
        output = capsys.readouterr().out
        assert "checking status" not in output
        assert json.loads(output)["findings"]


def test_noisy_close(tmp_path):
    incident(tmp_path, "good")
    result = replay(tmp_path, "--platform", "desk:good", "--run", "absent")
    assert "closing incident" not in result.out
    assert result.code == 2 and result.result["state"] == "open"


def test_signal_text():
    code, doc = simulate(GENERAL, "order.read", "--signal", "injection_probability=low")
    assert code == 2 and "--signal: invalid number: write NAME=NUMBER" in doc["verdict"]

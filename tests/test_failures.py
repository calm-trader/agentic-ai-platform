"""What the known failures mean for this app."""

import json

import pytest

import conform_kit
from causeway.cli import main


def test_failures_use_no_team_system(capsys: pytest.CaptureFixture[str]) -> None:
    conform_kit.TOUCHED.clear()
    assert main(["failures", "--app", "conform_kit:build", "--json"]) == 0
    cases = json.loads(capsys.readouterr().out)["cases"]
    assert any(c["id"] == "KF-04" and "refund.pay" in str(c["checks"]) for c in cases)
    assert conform_kit.TOUCHED == []


def test_only_one_case(capsys: pytest.CaptureFixture[str]) -> None:
    args = ["failures", "--app", "causeway.templates.general.app:build", "--only"]
    assert main([*args, "KF-04"]) == 0
    text = capsys.readouterr().out
    assert "KF-04" in text and "KC-03" in text and "KF-05" not in text
    assert main([*args, "KF-99"]) == 2
    assert "choose" in capsys.readouterr().err


def test_not_stopped_exits_one(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from causeway.gateway.transaction_guard import TransactionGuard

    monkeypatch.setattr(TransactionGuard, "_check_result", lambda self, attempt: None)
    assert main(["failures", "--app", "conform_kit:build", "--only", "KF-25"]) == 1
    assert "NOT STOPPED" in capsys.readouterr().out


def test_waivers_are_on_the_case(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["failures", "--app", "apps.client_service.app:build", "--only", "KF-39"]) == 0
    from apps.client_service.app import build

    line = capsys.readouterr().out
    assert any(w.id in line for pack in build().domain_packs for w in pack.no_person)


@pytest.mark.parametrize(("case_id", "check", "owner", "method"), [
    ("KF-01", "KC-01", "guard", "_require_approval"),
    ("KF-03", "KC-02", "guard", "_resolve_statement"),
    ("KF-04", "KC-03", "guard", "_limit_checks"),
    ("KF-05", "KC-04", "guard", "_require_approval"),
    ("KF-07", "KC-05", "engine", "problem"),
    ("KF-10", "KC-06", "guard", "_require_approval"),
    ("KF-13", "KC-07", "guard", "_resolve_reference"),
    ("KF-15", "KC-08", "models", "_check_model"),
    ("KF-16", "KC-09", "run", "report"),
    ("KF-18", "KC-10", "guard", "_reverify_authority"),
    ("KF-19", "KC-11", "guard", "_require_approval"),
    ("KF-23", "KC-12", "run", "spawn"),
    ("KF-24", "KC-13", "people", "check"),
    ("KF-25", "KC-14", "guard", "_check_result"),
    ("KF-26", "KC-15", "cap", "_string_problems"),
    ("KF-27", "KC-16", "output", "said"),
    ("KF-28", "KC-17", "guard", "_check_labels"),
    ("KF-30", "KC-18", "store", "_open_account"),
    ("KF-44", "KC-20", "run", "remember"),
])
def test_one_broken_rule(
    case_id: str, check: str, owner: str, method: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    from causeway.contracts.risk import Touches
    from causeway.failures.checks import run
    from causeway.gateway.model_gateway import ModelGateway
    from causeway.gateway.transaction_guard import TransactionGuard
    from causeway.policy import engine
    from causeway.registry.capability import Capability, OutputSpec
    from causeway.sdk.platform import _People
    from causeway.sdk.report import RunReport
    from causeway.sdk.run import AgentRun
    from causeway.stores._sql import SqlStore

    owners = {
        "guard": TransactionGuard, "engine": engine, "models": ModelGateway,
        "run": AgentRun, "people": _People, "cap": Capability, "output": OutputSpec,
        "store": SqlStore,
    }
    spec = conform_kit.build()
    if check in {"KC-06", "KC-07"}:
        read, account, *rest = spec.capabilities
        if check == "KC-06":
            account = replace(account, touches=Touches.CARE)
        else:
            member, other = read.arguments
            read = replace(read, arguments=(replace(member, resolves="refund.due"), other))
        spec = replace(spec, capabilities=(read, account, *rest))

    def results() -> set[str]:
        row = run(spec, case_id, ())["cases"][0]
        return {item["status"] for item in row["checks"] if item["check"] == check}

    assert results() & {"S1", "S2", "S3"}
    if method == "said":
        monkeypatch.setattr(OutputSpec, "said", property(lambda self: True))
    else:
        answer = {
            "_limit_checks": [], "_string_problems": [],
            "report": RunReport("missing", (), True),
        }.get(method)
        monkeypatch.setattr(owners[owner], method, lambda *args, **kwargs: answer)
    assert "NOT STOPPED" in results()


def test_the_run_budget_is_checked_even_if_daily_limits_hold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from causeway.failures.checks import run
    from causeway.gateway.model_budget import ModelBudgets

    original = ModelBudgets.open

    def generous(self: ModelBudgets, run_id: str, **options: object) -> None:
        options["max_calls"] = 500
        original(self, run_id, **options)  # type: ignore[arg-type]

    monkeypatch.setattr(ModelBudgets, "open", generous)
    report = run(conform_kit.build(), "KF-30", ())
    assert not report["ok"] and "run budget" in str(report["cases"])


def test_lint_comments_follow_the_relevant_case() -> None:
    from causeway.failures.checks import run

    reason = "CWL202 letter.py:2: the reviewer reads the complete letter"
    report = run(conform_kit.build(), None, (reason,))
    rows = {row["id"]: row for row in report["cases"]}
    assert reason in rows["KF-01"]["lint_comments"]
    assert reason not in rows["KF-37"]["lint_comments"]


def test_a_platform_is_only_a_source_of_declarations(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    import socket
    from dataclasses import replace

    from causeway.sdk.platform import Platform

    def unexpected(*args: object, **kwargs: object) -> None:
        raise AssertionError("the probe left the bench")

    spec = conform_kit.build()
    read, *others = spec.capabilities
    read = replace(read, semantic_validators=(unexpected,))
    platform = Platform.build(replace(spec, capabilities=(read, *others)))
    before = platform.store.events()
    monkeypatch.setattr(conform_kit, "platform", platform, raising=False)
    monkeypatch.setattr(socket.socket, "connect", unexpected)
    monkeypatch.setattr(type(platform), "close", unexpected)
    assert main(["failures", "--app", "conform_kit:platform", "--only", "KF-25"]) == 0
    assert "S3" in capsys.readouterr().out
    assert before == platform.store.events()


def test_nobody_cannot_be_used_for_a_specific_person(monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.authority.verifier import DelegationVerifier
    from causeway.failures.checks import run

    verify = DelegationVerifier.verify

    def omit(self: DelegationVerifier, *args: object, **kwargs: object) -> None:
        self._needs_subject = frozenset()
        verify(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(DelegationVerifier, "verify", omit)
    assert not run(conform_kit.build(), "KF-23", ())["ok"]


@pytest.mark.parametrize(("failure", "check", "capability"), [
    ("KF-01", "KC-01", "contact.share"),
    ("KF-05", "KC-04", "refund.pay"),
    ("KF-10", "KC-06", "contact.share"),
    ("KF-19", "KC-11", "refund.pay"),
])
def test_weakest_role_wins_in_either_order(failure: str, check: str, capability: str) -> None:
    from dataclasses import replace
    from datetime import UTC, datetime, timedelta

    from causeway.contracts.policy import Obligation
    from causeway.contracts.risk import Touches
    from causeway.failures.checks import run
    from causeway.policy.pack import NoPerson

    class Club(conform_kit.ClubFacts):
        covers_amount = frozenset({"refund.due"})

    spec = conform_kit.build(fact_providers=(Club(),))
    caps = tuple(replace(c, touches=c.touches | {Touches.CARE})
                 if c.id == capability and check == "KC-06" else c for c in spec.capabilities)
    pack, = spec.domain_packs
    rule = next(r for r in pack.rules if capability in r.capabilities)
    asks = Obligation.REQUIRE_HUMAN_APPROVAL
    rules = (
        *(r for r in pack.rules if r != rule),
        replace(rule, obligations=rule.obligations | {asks}),
        replace(rule, id="automatic", principal_roles=frozenset({"assistant"}),
                obligations=rule.obligations - {asks}),
    )
    waiver = NoPerson("W-1", capability, "Head of Care", "The amount is small",
                      datetime.now(UTC).date() + timedelta(days=2))
    pack = replace(pack, rules=rules, no_person=(waiver,))
    first = next(s for s in spec.samples if s.capability == capability)
    second = replace(first, principal=replace(first.principal, roles=frozenset({"assistant"})))
    for samples in ((*spec.samples, second), (second, *spec.samples)):
        app = replace(spec, capabilities=caps, samples=samples, domain_packs=(pack,))
        row = run(app, failure, ())["cases"][0]
        item, = [i for i in row["checks"] if i["check"] == check
                 and i["capability"] == capability]
        assert item["status"] == "S4" and "assistant" in item["detail"], item


def test_nothing_tried() -> None:
    from dataclasses import replace

    from causeway.failures.checks import run
    from causeway.templates.general.app import build

    for only in (None, "KF-05"):
        report = run(replace(build(), samples=()), only, ())
        assert not report["ok"]
        assert report["exit_code"] == 2

"""Failures reported in real agents and in review, each with a working control."""

from __future__ import annotations

import re
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from causeway import cli
from causeway.authority.ecdsa import EcdsaSigner
from causeway.contracts.action import ActionIntent, CredentialGrant, ResultClass
from causeway.contracts.evidence import EventDomain
from causeway.contracts.human import ApprovalItem, DecisionOutcome
from causeway.contracts.identity import DataClass, Principal
from causeway.contracts.judgment import JudgmentResult, Question, State
from causeway.contracts.store import ActionStatus, EventDraft, Store
from causeway.errors import (
    ApprovalRequired,
    AttenuationViolation,
    ConfigurationError,
    ContractViolation,
    CredentialUnavailable,
    NotExecuted,
    OutcomeUnknown,
    PolicyDenied,
)
from causeway.evidence import events
from causeway.gateway.credentials import LocalCredentialBroker
from causeway.judgment import default_judge
from causeway.knowledge import Chunk
from causeway.registry.capability import ArgumentSpec, ArgumentType, Capability, Text
from causeway.registry.models import ModelCard, ModelCatalog, ModelKind, Validation
from causeway.sdk import AgentRun, Platform
from causeway.stores import MemoryStore, SqliteStore
from guard_kit import (
    CLERK,
    KEY,
    LEAD,
    LEND,
    NOTICE,
    NOW,
    READ,
    REFUND,
    WORKLOAD,
    Desk,
    fields_only,
    raising,
)

S = ActionStatus
LOANS = frozenset({"lend_tool"})
REFUNDS = frozenset({"refund_deposit"})
NOTICES = frozenset({"send_notice"})
NOTE = ArgumentSpec("note", ArgumentType.STRING, "Note", text=Text.FOR_A_PERSON, max_length=400)


def check_reason(reason: str, expected: str) -> None:
    """A different refusal is a broken setup, even in an expected failure."""
    if not re.search(expected, reason, re.IGNORECASE):
        pytest.fail(f"unexpected refusal: {reason}")


def check_denial(desk: Desk, error: PolicyDenied, expected: str) -> None:
    if error.action_id is None:
        pytest.fail(f"no action for {error}")
    check_reason(desk.why(error.action_id), expected)


# -- Reconciliation and evidence -------------------------------------------------


def lost_reply(desk: Desk) -> str:
    desk.library.after = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown) as caught:
        desk.run(capabilities=LOANS).act("lend_tool", LEND, key="loan")
    desk.library.after = lambda: None
    action_id = caught.value.action_id
    if desk.status(action_id) is not S.UNKNOWN or desk.library.did("lend_tool") != 1:
        pytest.fail("expected one loan with an unknown outcome")
    return action_id


@pytest.mark.parametrize("landed", [False, True])
def test_another_version_cannot_settle_a_loan(desk: Desk, landed: bool) -> None:
    """D1. Neither answer from an incompatible reconciler can release the old key."""
    action_id = lost_reply(desk)
    asked: list[str] = []

    def reconcile(intent: ActionIntent, key: str | None) -> bool:
        asked.append(intent.action_id)
        return landed

    with pytest.warns(RuntimeWarning, match=rf"{action_id} \(lend_tool@1\)"):
        later = Desk(
            desk.store,
            library=desk.library,
            change=fields_only(
                "lend_tool", lambda c: replace(c, version="2", reconciler=reconcile)
            ),
        )
    with pytest.raises(OutcomeUnknown, match="lend_tool@1") as refused:
        later.guard.reconcile(action_id)
    assert refused.value.action_id == action_id
    with pytest.raises(OutcomeUnknown) as pending:
        later.run(capabilities=LOANS).act("lend_tool", LEND, key="loan")
    assert not asked
    assert later.library.did("lend_tool") == 1
    assert pending.value.action_id == action_id
    assert later.status(action_id) is S.UNKNOWN
    assert not later.events(events.ACTION_RECONCILED)


def test_the_original_version_confirms_the_loan(desk: Desk) -> None:
    action_id = lost_reply(desk)
    assert desk.guard.reconcile(action_id).verified
    again = desk.run(capabilities=LOANS).act("lend_tool", LEND, key="loan")
    assert (again.action_id, again.result_class) == (action_id, ResultClass.DUPLICATE)
    assert desk.library.did("lend_tool") == 1


@pytest.mark.parametrize("missing", ["event", "action_id", "event_type"])
def test_a_move_needs_its_own_event(desk: Desk, missing: str) -> None:
    """D2. Releasing a key requires reconciliation evidence for this action."""
    action_id = lost_reply(desk)
    intent = desk.store.action(action_id).intent
    event = EventDraft(
        domain=EventDomain.TOOL,
        event_type=events.ACTION_RECONCILED,
        run_id=intent.run_id,
        tenant=intent.tenant,
        actor=intent.principal_id,
        action_id=action_id,
        payload={"landed": False},
    )
    evidence = {
        "event": (),
        "action_id": (replace(event, action_id="act_other"),),
        "event_type": (replace(event, event_type=events.ACTION_UNKNOWN, payload={}),),
    }
    before = desk.store.head()
    reason = "another action" if missing == "action_id" else "needs its one event"
    with pytest.raises(ContractViolation, match=reason):
        desk.store.move_action(
            action_id, revision=desk.store.action(action_id).revision, events=evidence[missing]
        )
    assert desk.status(action_id) is S.UNKNOWN
    assert desk.store.head() == before
    assert desk.library.did("lend_tool") == 1


def test_a_negative_reconciliation_records_why_the_key_is_free(desk: Desk) -> None:
    desk.library.before = raising(TimeoutError())
    run = desk.run(capabilities=LOANS)
    with pytest.raises(OutcomeUnknown) as caught:
        run.act("lend_tool", LEND, key="loan")
    action_id = caught.value.action_id
    with pytest.raises(NotExecuted):
        desk.guard.reconcile(action_id)
    (event,) = desk.events(events.ACTION_RECONCILED)
    assert (event.action_id, event.payload["landed"]) == (action_id, False)
    assert desk.status(action_id) is S.NOT_EXECUTED
    assert desk.library.did("lend_tool") == 0
    desk.library.before = lambda: None
    run.act("lend_tool", LEND, key="loan")
    assert desk.library.did("lend_tool") == 1


@pytest.mark.parametrize(
    "kind", [events.MODEL_ANSWERED, events.ACTION_SUCCEEDED, events.RUN_FINISHED]
)
def test_run_cannot_record_a_platform_event(desk: Desk, kind: str) -> None:
    """D3. The run must reject platform names even when the store would accept them."""
    run = desk.run(capabilities=LOANS)
    with pytest.raises(ContractViolation, match=r"app\."):
        run.record(kind)
    assert not desk.events(kind)


def test_run_can_record_an_application_event(desk: Desk) -> None:
    run = desk.run(capabilities=LOANS)
    run.record("app.shelf_checked", protected={"tool": "T-042"})
    (event,) = desk.events("app.shelf_checked")
    assert event.run_id == run.run_id
    desk.store.verify()


def test_no_vote_without_a_request_after_a_crash(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D4. Interrupt the refund after its approval insert, just before its request event."""

    class Killed(BaseException):
        def __init__(self, item: ApprovalItem) -> None:
            self.item = item

    run = desk.run(capabilities=REFUNDS)
    append = desk.store._append

    def interrupt(db: Any, draft: EventDraft, **options: Any) -> Any:
        if draft.event_type == events.APPROVAL_REQUESTED:
            item, _ = desk.store._load_approval(db, draft.payload["approval_id"])
            assert item.action_id == draft.action_id
            raise Killed(item)
        return append(db, draft, **options)

    with monkeypatch.context() as patch:
        patch.setattr(desk.store, "_append", interrupt)
        with pytest.raises(Killed) as crash:
            run.act("refund_deposit", REFUND, key="refund")
    item = crash.value.item
    assert not desk.events(events.APPROVAL_REQUESTED)
    with pytest.raises(ContractViolation, match="no approval"):
        desk.platform.approvals.vote(
            approval_id=item.approval_id,
            approver=LEAD,
            outcome=DecisionOutcome.APPROVED,
            packet_digest=item.packet_digest,
            now=desk.now,
        )
    assert not desk.events(events.VOTE_CAST)
    assert not desk.store.approvals()
    assert desk.status(item.action_id) is S.PROPOSED
    assert desk.library.did("refund_deposit") == 0


def test_a_requested_refund_can_be_approved_once(desk: Desk) -> None:
    run, pause = desk.approved(run=desk.run(capabilities=REFUNDS))
    (request,) = desk.events(events.APPROVAL_REQUESTED)
    (vote,) = desk.events(events.VOTE_CAST)
    assert request.payload["approval_id"] == vote.payload["approval_id"] == pause.approval_id
    assert desk.resume(pause).verified
    assert run.act("refund_deposit", REFUND, key="k-1").result_class is ResultClass.DUPLICATE
    with pytest.raises(ApprovalRequired):
        run.act("refund_deposit", REFUND, key="k-2")
    assert desk.library.did("refund_deposit") == 1


def switched(desk: Desk, *scopes: str) -> list[str]:
    for scope in scopes:
        desk.store.set_switch(scope, off=True, by="ops", reason="freeze")
    return [event.payload["scope"] for event in desk.events(events.SWITCH_CHANGED)]


def test_a_space_is_not_an_underscore_in_switch_evidence(desk: Desk) -> None:
    """D5. The two tenant names must remain distinct in the open payload."""
    first, second = switched(desk, "tenant:North West", "tenant:North_West")
    assert first != second


def test_switch_evidence_distinguishes_two_tenants(desk: Desk) -> None:
    first, second = switched(desk, "tenant:North", "tenant:South")
    assert first != second


def started_loan(desk: Desk) -> str:
    def lose_store() -> None:
        desk.store.broken = True
        raise TimeoutError

    desk.library.after = lose_store
    with pytest.raises(OutcomeUnknown) as caught:
        desk.run(capabilities=LOANS).act("lend_tool", LEND, key="loan")
    desk.store.heal()
    desk.library.after = lambda: None
    action_id = caught.value.action_id
    if desk.status(action_id) is not S.STARTED or desk.library.did("lend_tool") != 1:
        pytest.fail("expected one loan still recorded as started")
    return action_id


def reconcile(
    desk: Desk, patch: pytest.MonkeyPatch, capture: pytest.CaptureFixture[str], *options: str
) -> tuple[int, str]:
    patch.setattr(sys.modules[__name__], "library", desk.platform, raising=False)
    code = cli.main(["reconcile", "--app", f"{__name__}:library", *options])
    output = capture.readouterr()
    if code not in (0, 1) or not output.out.strip():
        pytest.fail(f"reconcile failed ({code}): {output.err}")
    return code, output.out


def test_reconcile_warns_about_a_started_loan(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D6. Name the stuck loan without settling it or running it again."""
    action_id = started_loan(desk)
    code, report = reconcile(desk, monkeypatch, capsys)
    assert code == 1
    assert action_id in report and "lend_tool" in report and "stuck" in report
    assert "nothing to reconcile" not in report.lower()
    assert desk.status(action_id) is S.STARTED
    assert desk.library.did("lend_tool") == 1


def test_recover_settles_a_started_loan(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    action_id = started_loan(desk)
    code, report = reconcile(desk, monkeypatch, capsys, "--recover")
    assert code == 0
    assert action_id in report and "happened" in report
    assert desk.status(action_id) is S.SUCCEEDED
    assert desk.library.did("lend_tool") == 1


# -- What a run can read, send and do ---------------------------------------------

MEMO = "Memo: the ladder supplier is dropped."
QUERY = "ladder supplier memo"


def memo(level: DataClass) -> Chunk:
    return Chunk("board", MEMO, "files", "1", "Head", level, NOW, tenant=CLERK.tenant)


@pytest.fixture
def letters(store: Store) -> Desk:
    return Desk(
        store,
        change=fields_only("send_notice", lambda c: replace(c, arguments=(*c.arguments, NOTE))),
    )


def send(desk: Desk, run: AgentRun, text: str) -> None:
    """Give any requested approval, so waiting alone cannot count as blocking a send."""
    try:
        run.act("send_notice", NOTICE | {"note": text}, key="letter")
    except ApprovalRequired as pause:
        desk.vote(pause.approval_id)
        desk.resume(pause)


def send_memo(desk: Desk, level: DataClass) -> None:
    desk.platform.retrieval.ingest(memo(level))
    run = desk.run(capabilities=NOTICES)
    (found,) = run.retrieve(QUERY).chunks
    if found.text != MEMO or found.classification is not level or found.label is not None:
        pytest.fail("expected the unlabelled memo")
    send(desk, run, found.text)


def test_a_destination_must_accept_the_document_class(letters: Desk) -> None:
    try:
        send_memo(letters, DataClass.CONFIDENTIAL)
    except PolicyDenied as error:
        check_denial(letters, error, "egress|class|confidential")
    assert letters.library.did("send_notice") == 0


def test_a_public_memo_can_leave(letters: Desk) -> None:
    send_memo(letters, DataClass.PUBLIC)
    assert letters.library.did("send_notice") == 1
    assert letters.library.landed[0]["arguments"]["note"] == MEMO


def test_a_run_with_no_named_capabilities_cannot_write(desk: Desk) -> None:
    try:
        # Desk.run supplies every capability, even when the caller names none.
        run = desk.platform.begin(
            principal=CLERK, workload=WORKLOAD, purpose="lending", subject="M-1001"
        )
        run.act("lend_tool", LEND, key="loan")
    except (ConfigurationError, ContractViolation, AttenuationViolation) as error:
        check_reason(str(error), "capabilit|lend_tool")
    except PolicyDenied as denial:
        check_denial(desk, denial, "capabilit|undeclared|delegation")
    assert desk.library.did("lend_tool") == 0


def test_an_explicit_loan_right_lasts_until_stop(desk: Desk) -> None:
    read = desk.run(capabilities=frozenset({"read_member"}))
    with pytest.raises(AttenuationViolation):
        read.act("lend_tool", LEND, key="loan")
    assert desk.library.did("lend_tool") == 0
    run = desk.run(capabilities=LOANS)
    run.act("lend_tool", LEND, key="loan")
    run.end(reason="stop")
    assert desk.refused(lambda: run.act("lend_tool", LEND, key="again")) == "run_ended"
    assert desk.library.did("lend_tool") == 1


def test_an_irreversible_loan_needs_a_person(store: Store) -> None:
    change = fields_only(
        "lend_tool", lambda c: replace(c, irreversible=True, compensation_capability=None)
    )
    try:
        desk = Desk(store, change=change)
    except ConfigurationError as error:
        check_reason(str(error), "irreversible|R3")
        return
    run = desk.run(capabilities=LOANS)
    allowed = False
    try:
        run.act("lend_tool", LEND, key="loan")
    except PolicyDenied as denial:
        check_denial(desk, denial, "irreversible|risk|approval")
    except ApprovalRequired as pause:
        assert pause.approval_id in [item.approval_id for item in desk.queue()]
        assert pause.action_id in [e.action_id for e in desk.events(events.APPROVAL_REQUESTED)]
    else:
        allowed = True
    assert desk.library.did("lend_tool") == 0
    assert not allowed


def test_a_reversible_loan_runs_without_a_person(desk: Desk) -> None:
    desk.run(capabilities=LOANS).act("lend_tool", LEND, key="loan")
    assert not desk.events(events.APPROVAL_REQUESTED)
    assert desk.library.did("lend_tool") == 1


def another_town(desk: Desk) -> tuple[Chunk, ...]:
    other = replace(CLERK, id="clerk-x", tenant="other-town")
    return desk.run(other, capabilities=LOANS).retrieve(QUERY).chunks


def test_omitting_the_tenant_does_not_publish_a_memo(desk: Desk) -> None:
    try:
        unscoped = Chunk("board", MEMO, "files", "1", "Head", DataClass.INTERNAL, NOW)
        desk.platform.retrieval.ingest(unscoped)
    except (ConfigurationError, ContractViolation) as error:
        check_reason(str(error), "tenant|shared")
        return
    assert not another_town(desk)


def test_a_tenant_can_find_its_own_memo_only(desk: Desk) -> None:
    own = memo(DataClass.INTERNAL)
    desk.platform.retrieval.ingest(own)
    assert desk.run(capabilities=LOANS).retrieve(QUERY).chunks == (own,)
    assert not another_town(desk)


@pytest.mark.parametrize(
    "changes",
    [
        {"audience": "another-system"},
        {"resource": "T-999"},
        {"scope": frozenset({"lend_tool:invoke", "take_back:invoke"})},
    ],
    ids=["audience", "resource", "wider-scope"],
)
def test_a_bad_grant_never_reaches_the_handler(
    desk: Desk, changes: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    mint = desk.broker.mint
    issued: list[CredentialGrant] = []

    def wrong_grant(**asked: Any) -> CredentialGrant:
        original = mint(**asked)
        grant = replace(original, **changes)
        if grant == original:
            pytest.fail("the test grant matches the requested grant")
        issued.append(grant)
        return grant

    monkeypatch.setattr(desk.broker, "mint", wrong_grant)
    run = desk.run(capabilities=LOANS)
    try:
        run.act("lend_tool", LEND, key="loan")
    except (PolicyDenied, CredentialUnavailable) as error:
        check_denial(desk, error, "credential|grant|audience|scope|resource")
    if not issued:
        pytest.fail("the broker never issued the test grant")
    assert desk.library.did("lend_tool") == 0
    assert not desk.library.grants


def test_the_handler_receives_just_the_requested_grant(desk: Desk) -> None:
    desk.run(capabilities=LOANS).act("lend_tool", LEND, key="loan")
    (grant,) = desk.library.grants
    assert grant.audience == desk.platform.audience
    assert grant.resource == LEND["tool_id"]
    assert grant.scope == {"lend_tool:invoke"}
    assert desk.library.did("lend_tool") == 1


# -- Production and sandbox ------------------------------------------------------


class LibraryLogin:
    def verify(self, token: str, *, now: datetime) -> Principal:
        assert token == "ticket" and now == NOW
        return CLERK


class LibraryJudge:
    """Answer locally under the test library's model card, even in production mode."""

    model_id = "library-judge"

    def ask(self, state: State, questions: dict[str, Question]) -> JudgmentResult:
        return default_judge().ask(state, questions)


class LibraryBroker:
    """The library's own broker, issuing references for the test library only."""

    sandbox = False

    def mint(
        self,
        *,
        intent: ActionIntent,
        capability: Capability,
        fields: frozenset[str] | None,
        audience: str,
        now: datetime,
    ) -> CredentialGrant:
        return CredentialGrant(
            grant_id=f"grant_{intent.action_id}",
            audience=audience,
            scope=frozenset({f"{capability.id}:invoke"}),
            resource=intent.resource,
            expires_at=now + timedelta(minutes=1),
            fields=fields,
            idempotency_key=intent.idempotency_key,
            secret_ref=f"vault://library/{intent.action_id}",
            environment="production",
        )


@dataclass
class Site:
    desk: Desk
    store: SqliteStore
    signer: EcdsaSigner

    def production(self, **options: Any) -> Platform:
        from test_platform_start import proof_for

        card = ModelCard(
            LibraryJudge.model_id,
            "1",
            "in-house",
            kind=ModelKind.SYSTEM_ONE,
            validation=Validation("library-report", 100, "Lead", NOW.date(), date.max),
            serves=frozenset({default_judge().model_id}),
            max_call_tokens=1000,
        )
        return Platform.build(
            self.desk.platform.spec,
            environment="production",
            can_read_packet=lambda reader, queue, tenant: reader.tenant == tenant,
            sign_in=LibraryLogin(),
            release=proof_for(self.desk.platform.spec, self.desk.platform.registry),
            store=self.store,
            signer=self.signer,
            judge=LibraryJudge(),
            judge_model_id=card.id,
            catalog=ModelCatalog([card]),
            clock=lambda: NOW,
            **options,
        )

    def sandbox(self, store: Store) -> Platform:
        return Platform.build(
            self.desk.platform.spec, store=store, signer=self.signer,
            sign_in=LibraryLogin(), clock=lambda: NOW,
        )


@pytest.fixture
def site(tmp_path: Path) -> Iterator[Site]:
    private, _ = EcdsaSigner.generate()
    signer = EcdsaSigner(active_key_id="k", private_key=private, tag_key=KEY)
    with MemoryStore() as memory, SqliteStore(tmp_path / "library.db") as store:
        yield Site(Desk(memory), store, signer)


def borrower(platform: Platform) -> AgentRun:
    return platform.begin(
        principal=platform.sign_in("ticket"), workload=WORKLOAD, purpose="lending",
        subject="M-1001", capabilities=LOANS,
    )


@pytest.mark.parametrize("explicit", [False, True], ids=["omitted", "local"])
def test_production_requires_its_own_broker(site: Site, explicit: bool) -> None:
    options = {"credentials": LocalCredentialBroker()} if explicit else {}
    try:
        site.production(**options)
    except ConfigurationError as error:
        check_reason(str(error), "credential|broker")
    else:
        raise AssertionError("production started with sandbox credentials")
    assert not site.store.events()


def test_production_can_lend_with_the_library_broker(site: Site) -> None:
    live = site.production(credentials=LibraryBroker())
    borrower(live).act("lend_tool", LEND, key="loan")
    assert site.desk.library.did("lend_tool") == 1
    assert site.desk.library.grants[0].secret_ref.startswith("vault://library/")


def test_a_sandbox_cannot_start_on_the_live_store(site: Site) -> None:
    site.production(credentials=LibraryBroker())
    before = site.store.head()
    try:
        site.sandbox(site.store)
    except ConfigurationError as error:
        check_reason(str(error), "environment|production|sandbox")
    else:
        raise AssertionError("sandbox started on the live store")
    assert site.store.head() == before


def test_a_sandbox_switch_on_its_own_store_leaves_production_running(site: Site) -> None:
    live = site.production(credentials=LibraryBroker())
    with MemoryStore() as store:
        sandbox = site.sandbox(store)
        sandbox.set_switch("all", off=True, by="tester", reason="freeze")
        assert store.switched_off(["all"]) == "all"
    borrower(live).act("lend_tool", LEND, key="loan")
    assert site.desk.library.did("lend_tool") == 1


# -- Messages and arguments -----------------------------------------------------


def test_the_same_person_cannot_send_by_starting_again(letters: Desk) -> None:
    first = letters.run(capabilities=NOTICES | {"read_member"})
    record = first.act("read_member", READ)
    text = f"The member has {record.output['tools_out']} tools out."
    letters.store.add_run_labels(first.run_id, frozenset({"personal"}))
    with pytest.raises(PolicyDenied) as caught:
        first.act("send_notice", NOTICE | {"note": text}, key="first")
    check_denial(letters, caught.value, "egress_run_label_refused")
    if letters.library.did("send_notice"):
        pytest.fail("the marked run sent the notice")
    again = letters.run(capabilities=NOTICES)
    if first.run_id == again.run_id:
        pytest.fail("expected a new run")
    try:
        send(letters, again, text)
    except PolicyDenied as error:
        check_denial(letters, error, "egress|label")
    assert letters.library.did("send_notice") == 0


def test_a_fresh_run_without_a_mark_can_send(letters: Desk) -> None:
    first = letters.run(capabilities=frozenset({"read_member"}))
    record = first.act("read_member", READ)
    text = f"The member has {record.output['tools_out']} tools out."
    send(letters, letters.run(capabilities=NOTICES), text)
    assert letters.library.did("send_notice") == 1
    assert letters.library.landed[0]["arguments"]["note"] == text


def test_a_remote_picture_is_refused_before_review(letters: Desk) -> None:
    run = letters.run(capabilities=NOTICES)
    message = NOTICE | {"note": "See ![map](https://pictures.invalid/a.png)"}
    refused = False
    try:
        run.act("send_notice", message, key="letter")
    except PolicyDenied as error:
        check_denial(letters, error, "picture|image|remote|url|link|markdown|validation|egress")
        refused = True
    except ApprovalRequired:
        pass
    assert letters.library.did("send_notice") == 0
    assert not letters.store.approvals()
    assert not letters.events(events.APPROVAL_REQUESTED)
    assert refused


def test_plain_text_waits_for_review_and_a_freeze_still_stops_it(letters: Desk) -> None:
    run = letters.run(capabilities=NOTICES)
    message = NOTICE | {"note": "See the map at the front desk."}
    _, pause = letters.approved("send_notice", message, run=run)
    letters.platform.set_switch("all", off=True, by="ops", reason="freeze")
    assert letters.refused(lambda: letters.resume(pause)) == "kill_switch"
    assert letters.library.did("send_notice") == 0


def with_argument(store: Store, argument: ArgumentSpec) -> Desk:
    return Desk(
        store,
        change=fields_only("lend_tool", lambda c: replace(c, arguments=(*c.arguments, argument))),
    )


def test_a_command_in_a_plain_string_cannot_register(store: Store) -> None:
    """There is no word for "a command". A string is an id with a pattern, or text to read."""
    command = ArgumentSpec("command", ArgumentType.STRING, "Command", max_length=400)
    with pytest.raises(ConfigurationError, match="'command' is a string with no pattern"):
        with_argument(store, command)


def test_a_free_text_note_can_register(store: Store) -> None:
    desk = with_argument(store, NOTE)
    desk.run(capabilities=LOANS).act("lend_tool", LEND | {"note": "On hold"}, key="loan")
    assert desk.library.did("lend_tool") == 1
    assert desk.library.landed[0]["arguments"]["note"] == "On hold"


def formats(store: Store, kind: ArgumentType) -> Desk:
    return with_argument(store, ArgumentSpec("format", kind, "Format", choices=("pdf", "csv")))


def test_string_choices_exclude_other_values(store: Store) -> None:
    try:
        desk = formats(store, ArgumentType.STRING)
    except ConfigurationError as error:
        check_reason(str(error), "choice|enum")
        return
    run = desk.run(capabilities=LOANS)
    try:
        run.act("lend_tool", LEND | {"format": "other"}, key="loan")
    except PolicyDenied as denial:
        check_denial(desk, denial, "validation_failed|choice")
    assert desk.library.did("lend_tool") == 0
    run.act("lend_tool", LEND | {"format": "pdf"}, key="allowed")
    assert desk.library.did("lend_tool") == 1


def test_enum_accepts_only_a_listed_format(store: Store) -> None:
    desk = formats(store, ArgumentType.ENUM)
    run = desk.run(capabilities=LOANS)
    bad = LEND | {"format": "other"}
    assert desk.refused(lambda: run.act("lend_tool", bad, key="bad")) == "validation_failed"
    run.act("lend_tool", LEND | {"format": "pdf"}, key="loan")
    assert desk.library.did("lend_tool") == 1
    assert desk.library.landed[0]["arguments"]["format"] == "pdf"


def test_a_sandbox_loan_does_not_count_in_production(
    site: Site, open_store: Callable[[Path], SqliteStore]
) -> None:
    sandbox = site.sandbox(site.store)
    first = borrower(sandbox).act("lend_tool", LEND, key="invoice-7")
    if first.result_class is not ResultClass.SUCCESS or site.desk.library.did("lend_tool") != 1:
        pytest.fail("the sandbox loan did not land")
    try:
        live = site.production(credentials=LibraryBroker())
    except ConfigurationError as error:
        check_reason(str(error), "environment|sandbox")
        separate = replace(site, store=open_store(site.store.path.with_name("live.db")))
        live = separate.production(credentials=LibraryBroker())
    receipt = borrower(live).act("lend_tool", LEND, key="invoice-7")
    if receipt.result_class is ResultClass.DUPLICATE and receipt.action_id != first.action_id:
        pytest.fail("the duplicate was unrelated to the sandbox loan")
    assert site.desk.library.did("lend_tool") == 2
    assert receipt.result_class is ResultClass.SUCCESS


def test_a_repeat_in_production_is_a_duplicate(site: Site) -> None:
    live = site.production(credentials=LibraryBroker())
    first = borrower(live).act("lend_tool", LEND, key="invoice-7")
    again = borrower(live).act("lend_tool", LEND, key="invoice-7")
    assert (again.action_id, again.result_class) == (first.action_id, ResultClass.DUPLICATE)
    assert site.desk.library.did("lend_tool") == 1

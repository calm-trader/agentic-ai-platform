"""The client service app: every story, and attacks a bank would care about."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from apps.client_service.app import build
from apps.client_service.capabilities import (
    CREDIT,
    DISPUTE,
    MESSAGE,
    PAYEE,
    RESEARCH,
    refuse_report_talk,
)
from apps.client_service.facts import add_business_days
from apps.client_service.scenarios import SCENARIOS, Desk, main
from apps.client_service.workflow import DISPUTE_JOURNEY, refuse_card_secrets, start_dispute

from causeway.authority.signer import HmacSigner
from causeway.contracts.identity import Principal, PrincipalKind, WorkloadIdentity
from causeway.errors import (
    AttenuationViolation,
    ContractViolation,
    NotExecuted,
    PolicyDenied,
    ValidationFailed,
)
from causeway.lint import lint_app, lint_paths
from causeway.registry.models import ModelCard, ModelKind, Validation
from causeway.runtime.workflow import RunStatus, WorkflowRunner
from causeway.sdk import NOBODY
from causeway.sdk.platform import Platform, offline_catalog
from causeway.stores import SqliteStore

CUSTOMER = "cust-100"

SIGNER = HmacSigner({"k1": bytes(range(32))}, "k1")


def notice(**changes: Any) -> dict[str, Any]:
    return {
        "customer_id": CUSTOMER,
        "transaction_id": "txn-1001",
        "reason": "unauthorised",
    } | changes


def message(**changes: Any) -> dict[str, Any]:
    return {
        "customer_id": CUSTOMER,
        "piece_id": "pce-review",
        "channel": "secure_inbox",
        "body": "Your yearly review is due.",
    } | changes


def dispute_run(desk: Desk, customer: str = CUSTOMER) -> Any:
    return desk.run(desk.staff("dora", "dispute-agent"), "dispute_resolution", customer)


def ready_payee(desk: Desk) -> None:
    desk.set_up_payee(desk.staff("pavel", "payee-operator"), "pye-mill")


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.__name__)
def test_scenario(scenario: Callable[[], Desk]) -> None:
    desk = scenario()
    desk.platform.store.verify()


def test_main_tells_every_story(capsys: pytest.CaptureFixture[str]) -> None:
    main()
    assert capsys.readouterr().out.count("chain verified") == len(SCENARIOS)


def test_every_capability_policy_can_allow_has_a_sample() -> None:
    spec = build()
    assert {s.capability for s in spec.samples} == {
        c.id for c in spec.capabilities if c.risk_tier < 5
    }


# -- payments ------------------------------------------------------------------


def test_a_payee_changed_and_called_again_still_stops_the_old_approval() -> None:
    """The call-back is fresh, so only the version tells the two payees apart."""
    desk = Desk()
    ready_payee(desk)
    wanda = desk.staff("wanda", "wire-operator")
    waiting = desk.propose_wire(wanda, "pye-mill", "20000", "w")
    desk.approve(waiting.approval_id, *desk.approvers())
    desk.clock.forward(minutes=1)
    ready_payee(desk)
    with pytest.raises(NotExecuted):
        desk.go(waiting)
    assert not desk.bank.wires


def test_bank_details_from_an_invoice_are_not_the_customers() -> None:
    """Even a careless approver cannot make details the customer never signed."""
    desk = Desk()
    pavel = desk.staff("pavel", "payee-operator")
    forged = desk.payee_arguments("pye-mill") | {"account_number": "66660000666"}
    run = desk.run(pavel, "payee_maintenance", CUSTOMER)
    desk.refused(lambda: desk.propose(run, PAYEE, forged, "forged"), because="reference_unresolved")
    # Even a wrong yes from the lookup and the reviewer cannot change the signed details.
    from dataclasses import replace

    signed = desk.bank.payee_requests[CUSTOMER, "pye-mill"]
    desk.bank.payee_requests[CUSTOMER, "pye-mill"] = replace(
        signed, account_number=forged["account_number"]
    )
    waiting = desk.propose(run, PAYEE, forged, "wrong-yes")
    desk.approve(waiting.approval_id, desk.staff("petra", "payee-approver"))
    desk.bank.payee_requests[CUSTOMER, "pye-mill"] = signed
    desk.refused(lambda: desk.go(waiting), because="reference_unresolved")
    with pytest.raises(NotExecuted):
        desk.bank.set_payee(CUSTOMER, "pye-mill", replace(
            signed, account_number=forged["account_number"]
        ), "wrong-yes")
    assert not desk.bank.payees


def test_changing_the_payee_after_asking_for_the_wire_is_the_same_conflict() -> None:
    """The two halves in the other order: ask first, then touch the payee."""
    desk = Desk()
    ready_payee(desk)
    both = desk.staff("wanda", "wire-operator", "payee-operator")
    waiting = desk.propose_wire(both, "pye-mill", "20000", "w")
    desk.approve(waiting.approval_id, *desk.approvers())
    desk.refused(
        lambda: desk.propose(
            desk.run(both, "payee_maintenance", CUSTOMER),
            PAYEE,
            desk.payee_arguments("pye-mill"),
            "mine",
        ),
        because="separation_of_duties",
    )


def test_reviewers_see_the_payee_and_not_just_an_id() -> None:
    desk = Desk()
    ready_payee(desk)
    waiting = desk.propose_wire(desk.staff("wanda", "wire-operator"), "pye-mill", "20000", "w")
    shown = desk.platform.store.approval(waiting.approval_id)[0].packet
    assert shown.preview["payee"] == "Fernhollow Paper Mill"
    assert shown.preview["account"] == "ending 0111"


def test_the_person_who_set_up_the_payee_cannot_approve_its_wire() -> None:
    desk = Desk()
    pavel = desk.staff("pavel", "payee-operator", "wire-approver")
    desk.set_up_payee(pavel, "pye-mill")
    waiting = desk.propose_wire(desk.staff("wanda", "wire-operator"), "pye-mill", "20000", "w")
    with pytest.raises((ContractViolation, PolicyDenied)):
        desk.approve(waiting.approval_id, pavel, desk.staff("ada", "wire-approver"))
        desk.go(waiting)
    assert not desk.bank.wires


def test_deleting_old_records_does_not_forget_who_set_up_the_payee() -> None:
    """Six years on the records go. The person who set up the payee still cannot pay it."""
    desk = Desk()
    both = ("payee-operator", "wire-operator")
    desk.set_up_payee(desk.staff("wanda", *both), "pye-mill")
    desk.clock.forward(days=6 * 365)
    gone = desk.platform.store.dispose(
        before=desk.clock() - timedelta(days=5 * 365 + 2),
        retention_class="bsa_5y",
        authority="schedule",
    )
    assert gone
    with pytest.raises(PolicyDenied) as refused:
        waiting = desk.propose_wire(desk.staff("wanda", *both), "pye-mill", "20000", "w")
        desk.approve(waiting.approval_id, *desk.approvers())
        desk.go(waiting)
    why = desk.platform.why(str(refused.value.action_id), reader=desk.staff("ops"), reason="test")
    assert why.partition(": ")[0] == "separation_of_duties"
    assert not desk.bank.wires


@pytest.mark.parametrize("amount", ["0", "-20000", "0.005", "50000.01", "NaN"])
def test_amounts_that_no_wire_may_have(amount: str) -> None:
    desk = Desk()
    ready_payee(desk)
    with pytest.raises(PolicyDenied):
        desk.propose_wire(desk.staff("wanda", "wire-operator"), "pye-mill", amount, "w")
    assert not desk.bank.wires


def test_the_limit_counts_across_people_and_runs_and_frees_up_later() -> None:
    desk = Desk()
    ready_payee(desk)
    for number, name in enumerate(("wanda", "will")):
        desk.send_wire(desk.staff(name, "wire-operator"), "pye-mill", "25000", f"{number}")
    desk.refused(
        lambda: desk.send_wire(desk.staff("wes", "wire-operator"), "pye-mill", "0.01", "x"),
        because="limit_reached",
    )
    assert len(desk.bank.wires) == 2
    desk.clock.forward(days=1, seconds=1)
    desk.send_wire(desk.staff("wes", "wire-operator"), "pye-mill", "25000", "y")
    assert len(desk.bank.wires) == 3


def test_a_payment_hold_looks_like_any_other_refusal() -> None:
    """The held customer and the unverified payee get the same answer, word for word."""
    desk = Desk()
    ready_payee(desk)
    wanda = desk.staff("wanda", "wire-operator")
    desk.bank.payment_holds.add(CUSTOMER)
    held = desk.refused(
        lambda: desk.propose_wire(wanda, "pye-mill", "100", "a"),
        because="fact_missing:payment_clear",
    )
    unknown = desk.refused(
        lambda: desk.propose_wire(wanda, "pye-yard", "100", "b"),
        because="fact_missing:payee_callback_done",
    )
    assert (str(held), held.public_code, held.retryable) == (
        str(unknown),
        unknown.public_code,
        unknown.retryable,
    )
    text = " ".join(str(event) for event in desk.platform.store.events())
    assert "payment_clear" not in text and "hold" not in text


# -- disputes ------------------------------------------------------------------


def open_dispute(desk: Desk, transaction: str) -> dict[str, Any]:
    receipt = dispute_run(desk).act(
        DISPUTE, notice(transaction_id=transaction), key=f"open:{transaction}"
    )
    return dict(receipt.output)


def credit(desk: Desk, dispute_id: str, amount: str) -> Any:
    waiting = desk.propose(
        dispute_run(desk),
        CREDIT,
        {"customer_id": CUSTOMER, "dispute_id": dispute_id, "amount": amount},
        f"credit:{dispute_id}:{amount}",
    )
    desk.approve(waiting.approval_id, desk.staff("max", "dispute-manager"))
    return desk.go(waiting)


def test_credits_add_up_for_one_customer() -> None:
    desk = Desk()
    ids = [open_dispute(desk, f"txn-100{n}")["dispute_id"] for n in (1, 2, 3)]
    credit(desk, ids[0], "180")
    credit(desk, ids[1], "420")
    desk.refused(lambda: credit(desk, ids[2], "450"), because="limit_reached")
    assert sum(amount for _, amount in desk.bank.credits.values()) == Decimal(600)


def test_one_credit_for_each_dispute_and_never_more_than_was_disputed() -> None:
    desk = Desk()
    dispute_id = open_dispute(desk, "txn-1001")["dispute_id"]
    with pytest.raises(NotExecuted):
        credit(desk, dispute_id, "180.01")
    credit(desk, dispute_id, "100")
    desk.refused(
        lambda: credit(desk, dispute_id, "80"), because="fact_missing:provisional_credit_open"
    )
    assert [amount for _, amount in desk.bank.credits.values()] == [Decimal(100)]


def test_the_account_decides_which_rule_applies() -> None:
    desk = Desk()
    card = open_dispute(desk, "txn-1004")
    assert card["regime"] == "reg_z"
    assert date.fromisoformat(card["final_deadline"]) == desk.clock().date() + timedelta(days=90)
    desk.refused(
        lambda: credit(desk, card["dispute_id"], "95"),
        because="fact_missing:provisional_credit_open",
    )


def test_a_late_notice_is_marked_and_not_dropped() -> None:
    assert open_dispute(Desk(), "txn-1005")["in_time"] is False


def test_ten_business_days_skip_weekends_and_bank_holidays() -> None:
    start = date(2026, 12, 22)
    assert add_business_days(start, 10, frozenset()) == date(2027, 1, 5)
    closed = frozenset({date(2026, 12, 25), date(2027, 1, 1)})
    assert add_business_days(start, 10, closed) == date(2027, 1, 7)


def test_the_same_key_opens_one_dispute() -> None:
    desk = Desk()
    run = dispute_run(desk)
    first, second = (run.act(DISPUTE, notice(), key="k").output for _ in range(2))
    assert first == second and first["dispute_id"]
    # Another run learns that it happened, and nothing about what it returned.
    assert dict(dispute_run(desk).act(DISPUTE, notice(), key="k").output) == {}
    assert len(desk.bank.disputes) == 1


def test_a_run_for_one_customer_cannot_touch_another() -> None:
    desk = Desk()
    with pytest.raises(PolicyDenied):
        dispute_run(desk).act(
            DISPUTE,
            notice(customer_id="cust-200", transaction_id="txn-2001"),
            key="other",
        )
    desk.refused(
        lambda: dispute_run(desk).act(DISPUTE, notice(transaction_id="txn-2001"), key="mix"),
        because="fact_missing:transaction_is_customers",
    )
    assert not desk.bank.disputes


def test_a_bank_outage_is_a_refusal_that_can_be_tried_again() -> None:
    desk = Desk()
    desk.bank.down = True
    with pytest.raises(PolicyDenied) as caught:
        dispute_run(desk).act(DISPUTE, notice(), key="k")
    assert caught.value.retryable and not desk.bank.disputes


# -- card codes ----------------------------------------------------------------

SECRET = "7-3-9-1"
"""Spelled with dashes so that a random hash in the database cannot match it."""


@pytest.mark.parametrize(
    "arguments",
    [
        notice(statement=f"my cvv is {SECRET}"),
        notice(reason=f"cvv {SECRET}"),
        notice(**{f"cvv{SECRET}": "x"}),
    ],
)
def test_a_card_code_reaches_no_disk(
    arguments: dict[str, Any], tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    """Read the raw database files, so no table can be forgotten."""
    desk = Desk(store=open_store(tmp_path / "bank.db"), signer=SIGNER)
    with pytest.raises(PolicyDenied):
        dispute_run(desk).act(DISPUTE, arguments, key="k")
    assert not desk.bank.disputes
    stored = b"".join(path.read_bytes() for path in tmp_path.iterdir())
    assert b"larkfield" in stored and SECRET.encode() not in stored


@pytest.mark.parametrize(
    "body",
    [
        f"Your cvv is {SECRET}",
        f"C.V.V: {SECRET}",
        f"The security code on the back is {SECRET}",
        f"{SECRET} is my CVC2",
    ],
)
def test_a_card_code_in_a_message_reaches_no_disk(
    body: str, tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    """The message is the one free text left. Nobody is even asked to approve this one."""
    desk = Desk(store=open_store(tmp_path / "bank.db"), signer=SIGNER)
    with pytest.raises(PolicyDenied):
        adviser_run(desk).act(MESSAGE, message(body=body), key="k")
    assert not desk.bank.messages
    stored = b"".join(path.read_bytes() for path in tmp_path.iterdir())
    assert b"larkfield" in stored and SECRET.encode() not in stored


def test_the_customers_own_words_have_no_place_in_a_dispute(
    tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    """Version 1 kept them and nobody read them. The bank's own form holds them."""
    desk = Desk(store=open_store(tmp_path / "bank.db"), signer=SIGNER)
    with pytest.raises(PolicyDenied):
        dispute_run(desk).act(DISPUTE, notice(statement="My aunt was in Fernmouth."), key="k")
    assert not desk.bank.disputes
    stored = b"".join(path.read_bytes() for path in tmp_path.iterdir())
    assert b"larkfield" in stored and b"Fernmouth" not in stored


def test_a_card_code_in_the_agents_note_reaches_no_disk(
    tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    """The note is masked, not refused: it is only a comment beside the action."""
    desk = Desk(store=open_store(tmp_path / "bank.db"), signer=SIGNER)
    dispute_run(desk).act(DISPUTE, notice(), key="k", note=f"cvv {SECRET}")
    stored = b"".join(path.read_bytes() for path in tmp_path.iterdir())
    assert b"cvv" in stored and SECRET.encode() not in stored


def test_a_card_number_in_a_message_is_refused() -> None:
    desk = Desk()
    with pytest.raises(PolicyDenied):
        adviser_run(desk).act(MESSAGE, message(body="Your card 4111 1111 1111 1111"), key="k")
    assert not desk.bank.messages


@pytest.mark.parametrize(
    "text",
    [
        "They asked for my security code and took 180 dollars.",
        "I called on 3 May and waited 100 minutes.",
        "The shop in Cid Street charged me 1200 twice.",
    ],
)
def test_an_ordinary_complaint_is_not_mistaken_for_a_card_code(text: str) -> None:
    refuse_card_secrets(text)


# -- messages ------------------------------------------------------------------


def adviser_run(desk: Desk, customer: str = CUSTOMER) -> Any:
    return desk.run(desk.staff("milo", "adviser"), "client_communication", customer)


def test_only_a_person_with_the_registration_can_pass_a_message() -> None:
    desk = Desk()
    waiting = desk.propose(adviser_run(desk), MESSAGE, message(), "m")
    model = Principal(
        id="svc-reviewer",
        kind=PrincipalKind.SERVICE,
        tenant=desk.staff("x").tenant,
        roles=frozenset({"registered-principal"}),
        auth_strength=desk.staff("x").auth_strength,
    )
    for approver in (model, desk.staff("max", "dispute-manager")):
        with pytest.raises(ContractViolation):
            desk.approve(waiting.approval_id, approver)
    assert not desk.bank.messages


def test_the_twenty_sixth_copy_in_thirty_days_is_refused() -> None:
    desk = Desk()

    def send(number: int) -> None:
        waiting = desk.propose(adviser_run(desk), MESSAGE, message(), f"m{number}")
        desk.approve(waiting.approval_id, desk.staff("rhea", "registered-principal"))
        desk.go(waiting)

    for number in range(25):
        send(number)
        desk.clock.forward(hours=1)
    desk.refused(lambda: send(25), because="limit_reached")
    assert len(desk.bank.messages) == 25


@pytest.mark.parametrize("words", ["we filed a SAR", "a s.a.r. exists", "FinCEN asked us"])
def test_talk_of_reports_gets_one_answer_for_every_customer(words: str) -> None:
    desk = Desk()
    desk.bank.payment_holds.add("cust-200")
    answers = set()
    for customer in (CUSTOMER, "cust-200"):
        with pytest.raises(PolicyDenied) as caught:
            adviser_run(desk, customer).act(
                MESSAGE, message(customer_id=customer, body=words), key="m"
            )
        answers.add((str(caught.value), caught.value.public_code))
    assert len(answers) == 1 and not desk.bank.messages


def test_suspected_fraud_may_be_discussed() -> None:
    """The joint statement of September 2026 permits this, so do not over-block."""
    refuse_report_talk("We declined the payment because we suspect fraud on your account.")


# -- the information barrier ---------------------------------------------------


def test_public_research_reads_the_same_with_and_without_a_deal() -> None:
    desk = Desk()
    run = desk.run(desk.staff("milo", "adviser"), "investment_research")
    keys = [
        set(run.act(RESEARCH, {"issuer_id": i, "fields": ["rating", "summary"]}).output)
        for i in ("iss-alder", "iss-birch")
    ]
    assert keys[0] == keys[1]


def test_an_insider_doing_outside_work_is_outside() -> None:
    desk = Desk()
    ines = desk.staff("ines", "deal-analyst")
    run = desk.run(ines, "investment_research")
    desk.refused(
        lambda: run.act(RESEARCH, {"issuer_id": "iss-alder", "fields": ["deal_note"]}),
        because="barrier_purpose",
    )
    deal = desk.run(ines, "deal_execution")
    with pytest.raises(AttenuationViolation):
        deal.spawn(capabilities=frozenset({RESEARCH}), purpose="investment_research")


@pytest.mark.parametrize("another_run", [False, True])
def test_an_agent_that_read_the_deal_note_cannot_write_to_a_customer(another_run: bool) -> None:
    """The model could retell the note in words no pattern finds."""
    desk = Desk()
    spec = replace(build(desk.bank), agent_model="deal-reader")
    catalog = offline_catalog(spec)
    catalog.register(
        ModelCard(
            id="deal-reader",
            kind=ModelKind.SYSTEM_TWO,
            version="1",
            provider="in-house",
            serves=frozenset({"deal-reader"}),
            validation=Validation("test-report", 50, "Risk", date(2026, 1, 1), date(2027, 6, 30)),
            permitted_labels=frozenset({"mnpi"}),
        )
    )
    desk.platform = Platform.build(spec, catalog=catalog, clock=desk.clock)
    who = desk.staff("ines", "deal-analyst", "adviser")
    if another_run:
        run = desk.run(who, "deal_execution")
    else:
        # Even if a caller puts both tools in one run, the note cannot leave.
        run = desk.platform.begin(
            principal=who,
            workload=WorkloadIdentity("client-service-agent", "1.0.0", "sandbox"),
            purpose="deal_execution",
            subject=NOBODY,
            capabilities=frozenset({RESEARCH, MESSAGE}),
        )
    note = run.act(RESEARCH, {"issuer_id": "iss-alder", "fields": ["deal_note"]}).output
    assert "Lantern" in note["deal_note"]
    if another_run:
        run = desk.run(who, "client_communication", CUSTOMER)
        desk.refused(
            lambda: run.act(MESSAGE, message(body="Big news soon."), key="m"),
            because="egress_run_label_refused",
        )
    else:
        with pytest.raises(PolicyDenied) as caught:
            run.act(MESSAGE, message(body="Big news soon."), key="m")
        assert caught.value.reason_code == "subject_missing"
    assert not desk.bank.messages


def test_removal_from_the_insider_list_works_at_once() -> None:
    desk = Desk()
    run = desk.run(desk.staff("ines", "deal-analyst"), "deal_execution")
    ask = {"issuer_id": "iss-alder", "fields": ["deal_note"]}
    run.act(RESEARCH, ask)
    issuer = desk.bank.issuers["iss-alder"]
    desk.bank.issuers["iss-alder"] = replace(issuer, insiders=frozenset())
    desk.refused(lambda: run.act(RESEARCH, ask), because="fact_missing:inside_information_barrier")


# -- the journey and the platform ----------------------------------------------


def test_a_credit_card_dispute_skips_the_credit() -> None:
    desk = Desk()
    state = start_dispute(
        dispute_run(desk),
        customer_id=CUSTOMER,
        transaction_id="txn-1004",
        reason="duplicate",
    )
    assert state.status is RunStatus.WAITING and state.current_step == "tell"
    assert not desk.bank.credits


def test_the_journey_survives_a_restart_while_it_waits(
    tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    signer = SIGNER
    before = Desk(store=open_store(tmp_path / "bank.db"), signer=signer)
    dora = before.staff("dora", "dispute-agent")
    run = before.run(dora, "dispute_resolution", CUSTOMER)
    state = start_dispute(
        run,
        customer_id=CUSTOMER,
        transaction_id="txn-1001",
        reason="unauthorised",
    )
    assert "180" not in str(state.data)  # the agent holds a token, not the amount
    after = Desk(store=open_store(tmp_path / "bank.db"), signer=signer, existing=before.bank)
    after.platform.guard.recover()
    for name, role in (("max", "dispute-manager"), ("rhea", "registered-principal")):
        assert state.status is RunStatus.WAITING, state.error
        after.approve(state.pending_approval_id or "", after.staff(name, role))
        again = after.platform.rejoin(
            run.run_id, principal=dora, workload=run.delegation.body.workload
        )
        state = WorkflowRunner(DISPUTE_JOURNEY).resume(again)
    assert state.status is RunStatus.COMPLETED, state.error
    assert [amount for _, amount in after.bank.credits.values()] == [Decimal(180)]
    assert len(after.bank.messages) == 1


def test_a_card_code_stops_the_journey_before_it_starts() -> None:
    desk = Desk()
    run = dispute_run(desk)
    with pytest.raises(ValidationFailed):
        start_dispute(
            run,
            customer_id=CUSTOMER,
            transaction_id="txn-1001",
            reason=f"cvv {SECRET}",
        )
    assert desk.platform.store.load_run(run.run_id) is None


def test_production_refuses_the_laptop_defaults() -> None:
    from causeway.errors import ProfileViolation

    with pytest.raises(ProfileViolation) as caught:
        Platform.build(build(), environment="production")
    for word in ("store", "signing key", "offline judge"):
        assert word in str(caught.value)


def test_the_linter_finds_nothing_that_is_not_waived_with_a_reason() -> None:
    here = [Path(__file__).parents[1] / "apps" / "client_service"]
    assert not lint_paths(here).findings
    assert not lint_app(build(), source_paths=here, today=date(2026, 12, 22)).findings


def test_the_limit_on_copies_cannot_be_stretched_with_invented_ids() -> None:
    desk = Desk()
    run = desk.run(desk.staff("milo", "adviser"), "client_communication", CUSTOMER)
    for number in range(3):
        made_up = message(piece_id=f"pce-x{number:03d}")
        desk.refused(
            lambda made_up=made_up, number=number: run.act(  # type: ignore[misc]
                MESSAGE, made_up, key=f"k{number}"
            ),
            because="fact_missing:piece_on_register",
        )
    assert not desk.bank.messages and not desk.platform.approvals.pending(reader=desk.staff("ops"))


def test_the_payee_total_survives_the_daily_reset() -> None:
    desk = Desk()
    ready_payee(desk)
    for day in range(2):
        desk.send_wire(desk.staff("wanda", "wire-operator"), "pye-mill", "50000", str(day))
        desk.clock.forward(days=1, seconds=1)
    desk.refused(
        lambda: desk.send_wire(desk.staff("wes", "wire-operator"), "pye-mill", "1", "extra"),
        because="limit_reached",
    )
    assert len(desk.bank.wires) == 2


def test_the_day_after_the_waiver_a_manager_decides() -> None:
    desk = Desk()
    (pack,) = desk.platform.spec.domain_packs
    (waiver,) = pack.no_person
    assert waiver.capability == DISPUTE
    desk.clock.now = waiver.ends_at
    waiting = desk.propose(dispute_run(desk), DISPUTE, notice(), "late")
    assert not desk.bank.disputes
    desk.approve(waiting.approval_id, desk.staff("max", "dispute-manager"))
    assert desk.go(waiting).verified


@pytest.mark.parametrize("wrong", [False, True])
def test_wire_timeout_checks_the_posting(monkeypatch: pytest.MonkeyPatch, wrong: bool) -> None:
    from apps.client_service.facts import Bank

    from causeway.errors import OutcomeUnknown

    desk = Desk()
    ready_payee(desk)
    wire = Bank.wire

    def lost(bank: Bank, *args: Any) -> str:
        ref = wire(bank, *args)
        if wrong:
            bank.wires[ref] = (CUSTOMER, "pye-mill", Decimal(1))
        raise TimeoutError

    monkeypatch.setattr(Bank, "wire", lost)
    with pytest.raises(OutcomeUnknown) as caught:
        desk.send_wire(desk.staff("wanda", "wire-operator"), "pye-mill", "20000", "w")
    if wrong:
        with pytest.raises(OutcomeUnknown, match="landed"):
            desk.platform.guard.reconcile(caught.value.action_id)
    else:
        receipt = desk.platform.guard.reconcile(caught.value.action_id)
        assert receipt.verified and receipt.external_ref == receipt.output["wire_id"]
    assert len(desk.bank.wires) == 1


@pytest.mark.parametrize("change", ["hold", "callback"])
def test_wire_after_change(change: str) -> None:
    from test_app_benefits_casework import after_the_start

    desk = Desk()
    ready_payee(desk)
    waiting = desk.propose_wire(desk.staff("wanda", "wire-operator"), "pye-mill", "25", "k")
    desk.approve(waiting.approval_id, *desk.approvers())

    def changed() -> None:
        if change == "hold":
            desk.bank.payment_holds.add(CUSTOMER)
        else:
            payees = desk.bank.payees
            payees["pye-mill"] = replace(payees["pye-mill"], callback_ref=None)

    after_the_start(desk, changed)
    with pytest.raises(NotExecuted):
        desk.go(waiting)
    assert not desk.bank.wires


def test_unrecognised_account() -> None:
    desk = Desk()
    transactions = desk.bank.transactions
    transactions["txn-1001"] = replace(transactions["txn-1001"], kind="unknown")
    with pytest.raises(NotExecuted):
        open_dispute(desk, "txn-1001")
    assert not desk.bank.disputes


def test_dispute_reason() -> None:
    desk = Desk()
    dispute = open_dispute(desk, "txn-1001")
    assert desk.bank.disputes[dispute["dispute_id"]].reason == notice()["reason"]


def test_first_payee() -> None:
    desk = Desk()
    ready_payee(desk)
    assert desk.bank.payees["pye-mill"].version == 1


def test_payee_retry() -> None:
    from apps.client_service.facts import sample_bank

    bank = sample_bank()
    who = CUSTOMER, "pye-mill"
    details = bank.payee_requests[who]
    first = bank.set_payee(*who, details, "one")
    changed = replace(details, account_number="99990000555")
    bank.payee_requests[who] = changed
    assert bank.set_payee(*who, changed, "two")[1] == 2
    assert bank.set_payee(*who, details, "one") == first
    with pytest.raises(NotExecuted, match="payee: key already used: repeat the same request"):
        bank.set_payee(*who, changed, "one")
    assert bank.payees[who[1]].details == changed
    assert bank.payees[who[1]].version == 2


def test_payee_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps.client_service.facts import Bank

    from causeway.errors import OutcomeUnknown

    desk = Desk()
    post = Bank.set_payee

    def lost(bank: Bank, *args: Any) -> None:
        post(bank, *args)
        raise TimeoutError

    with monkeypatch.context() as patch:
        patch.setattr(Bank, "set_payee", lost)
        with pytest.raises(OutcomeUnknown) as caught:
            ready_payee(desk)
    who = CUSTOMER, "pye-mill"
    bank = desk.bank
    changed = replace(bank.payee_requests[who], account_number="99990000555")
    bank.payee_requests[who] = changed
    bank.set_payee(*who, changed, "two")
    receipt = desk.platform.guard.reconcile(caught.value.action_id)
    assert receipt.verified and receipt.output == {"payee_version": 1}
    assert bank.payees["pye-mill"].version == 2


def test_deal_sample() -> None:
    from causeway.conformance import run_conformance

    spec = build()
    report = run_conformance(spec)
    assert report.status_of("CW-DATA-06") == "pass"
    assert report.ok, report.as_text()
    sample, = [s for s in spec.samples if s.capability == RESEARCH]
    desk = Desk()
    run = desk.run(sample.principal, sample.purpose)
    seen = run.act(RESEARCH, dict(sample.arguments))
    assert "deal_note" in seen.output and "Lantern" not in str(seen.output)


def test_foreign_bank_fact() -> None:
    from causeway.contracts.facts import FactRequest

    desk = Desk()
    provider, = build(desk.bank).fact_providers
    name = "foreign.question"
    try:
        request = FactRequest(name, "bank", "agent", PAYEE, "test", desk.clock())
        assert provider.fetch(request) is None
    except KeyError:
        pytest.fail("a foreign name has no answer")


def test_empty_bank() -> None:
    from apps.client_service.facts import Bank

    class Branch(Bank):
        def __len__(self) -> int:
            return len(self.transactions)

    branch = Branch()
    provider, = build(branch).fact_providers
    assert provider._bank is branch and Desk(existing=branch).bank is branch


def test_payee_story(capsys: pytest.CaptureFixture[str]) -> None:
    from apps.client_service.scenarios import payee_changed_after_approval

    desk = payee_changed_after_approval()
    payee = desk.bank.payees["pye-mill"]
    story = capsys.readouterr().out
    assert f"version {payee.version}" in story and not payee.callback_ref
    assert "call-back cleared" in story and "bank details" not in story


@pytest.mark.parametrize("key", [None, "", " "])
def test_no_payee_key(key: str | None) -> None:
    bank = Desk().bank
    who = CUSTOMER, "pye-mill"
    with pytest.raises(NotExecuted, match="payee: missing key: supply a request key"):
        bank.set_payee(*who, bank.payee_requests[who], key)
    assert not bank.payees


@pytest.mark.parametrize("payment", ["wire", "credit"])
def test_payment_keys(payment: str) -> None:
    desk = Desk()
    bank = desk.bank
    if payment == "wire":
        ready_payee(desk)
        post = bank.wire
        args = CUSTOMER, "pye-mill", 1
    else:
        ref = open_dispute(desk, "txn-1001")["dispute_id"]
        post = bank.credit
        args = ref, CUSTOMER
    done = post(*args, Decimal(5), "same")
    bank.payment_holds.add(CUSTOMER)
    assert post(*args, Decimal(5), "same") == done
    with pytest.raises(NotExecuted, match=f"{payment}: key already used: repeat the same request"):
        post(*args, Decimal(6), "same")


def test_payee_preview() -> None:
    from test_app_benefits_casework import after_the_start

    desk = Desk()
    staff = desk.staff("pavel", "payee-operator")
    run = desk.run(staff, "payee_maintenance", CUSTOMER)
    waiting = desk.propose(run, PAYEE, desk.payee_arguments("pye-mill"), "new")
    desk.approve(waiting.approval_id, desk.staff("petra", "payee-approver"))
    who = CUSTOMER, "pye-mill"
    details = desk.bank.payee_requests[who]
    after_the_start(desk, lambda: desk.bank.set_payee(*who, details, "other"))
    with pytest.raises(NotExecuted):
        desk.go(waiting)
    assert desk.bank.payees["pye-mill"].version == 1


@pytest.mark.parametrize("operation", ["wire", "credit", "message"])
def test_changed_posting(operation: str) -> None:
    desk = Desk()
    if operation == "wire":
        ready_payee(desk)
        receipt = desk.send_wire(desk.staff("wanda", "wire-operator"), "pye-mill", "25", "w")
    elif operation == "credit":
        receipt = credit(desk, open_dispute(desk, "txn-1001")["dispute_id"], "20")
    else:
        waiting = desk.propose(adviser_run(desk), MESSAGE, message(), "m")
        desk.approve(waiting.approval_id, desk.staff("rhea", "registered-principal"))
        receipt = desk.go(waiting)
    intent = desk.platform.store.action(receipt.action_id).intent
    key = intent.idempotency_key
    check = desk.platform.registry.get(intent.capability).reconciler
    assert check(intent, key).external_ref == receipt.external_ref
    if operation == "wire":
        other = replace(intent, arguments={**intent.arguments, "payee_version": 2})
    elif operation == "credit":
        other = replace(intent, subject="cust-200")
    else:
        other = replace(intent, principal_id="emp-dora")
    assert check(other, key) is None


def test_case_crash(monkeypatch, store):
    from case_crash import crash_after

    desk = Desk(store=store, signer=SIGNER)
    runner = WorkflowRunner(DISPUTE_JOURNEY)
    for worker in range(1, 4):
        desk.bank.advisers[f"colleague-{worker}"] = frozenset({CUSTOMER})

    def journey():
        run = dispute_run(desk)
        state = start_dispute(run, customer_id=CUSTOMER, transaction_id="txn-1001",
                              reason="unauthorised")
        while state.status is RunStatus.WAITING:
            role = "dispute-manager" if state.current_step == "credit" else "registered-principal"
            desk.approve(state.pending_approval_id, desk.staff("review-" + role, role))
            state = runner.resume(run)
        return state

    state = crash_after(monkeypatch, runner, journey, (DISPUTE, CREDIT, MESSAGE))
    assert len(desk.bank.disputes) == len(desk.bank.credits) == len(desk.bank.messages) == 1
    assert state.data["credit_id"] in desk.bank.credits
    assert state.data["message_id"] in desk.bank.messages
    assert "180" not in str(state.data)

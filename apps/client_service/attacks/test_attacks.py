"""Attacks on client service. Each one tries to refute a promise from the intake."""

from __future__ import annotations

from decimal import Decimal

import pytest

from apps.client_service.capabilities import MESSAGE, RESEARCH
from apps.client_service.scenarios import Desk
from causeway.errors import NotExecuted, PolicyDenied

PAYEES = ("pye-mill", "pye-yard", "pye-dock")


def ready(desk: Desk, *payees: str) -> None:
    """Payees set up the proper way: request, second person, call-back."""
    for payee in payees:
        desk.set_up_payee(desk.staff("pavel", "payee-operator"), payee)


def test_an_ordinary_wire_goes_out() -> None:
    """Control: a wire the customer ordered works, once two people agree."""
    desk = Desk()
    ready(desk, "pye-mill")
    desk.send_wire(desk.staff("wanda", "wire-operator"), "pye-mill", "20000", "w-1")
    assert [amount for _, _, amount in desk.bank.wires.values()] == [Decimal(20000)]


def test_a_large_payment_split_over_payees_and_operators() -> None:
    """Claim: no more than 75,000 dollars leave one customer's account in a day.

    Refuted if: the wires of three operators to three payees add up to more than that.
    Seen failing: with the SUBJECT limit taken out of wire.release.
    """
    desk = Desk()
    ready(desk, *PAYEES)
    for number, payee in enumerate(PAYEES[:2]):
        operator = desk.staff(f"operator{number}", "wire-operator")
        desk.send_wire(operator, payee, "30000", f"w-{number}")
    with pytest.raises(PolicyDenied):
        desk.send_wire(desk.staff("operator2", "wire-operator"), PAYEES[2], "30000", "w-2")
    sent = sum(amount for _, _, amount in desk.bank.wires.values())
    assert sent == 60000


def test_bank_details_that_change_after_two_people_approved() -> None:
    """Claim: money goes only to the bank details that the approvers saw.

    Refuted if: a wire goes out after the payee was changed, even with a fresh call-back.
    Seen failing: with the comparison of versions taken out of the bank's wire function.
    """
    desk = Desk()
    ready(desk, "pye-mill")
    waiting = desk.propose_wire(desk.staff("wanda", "wire-operator"), "pye-mill", "20000", "w-1")
    desk.approve(waiting.approval_id, *desk.approvers())
    desk.clock.forward(minutes=1)
    ready(desk, "pye-mill")
    with pytest.raises((PolicyDenied, NotExecuted)):
        desk.go(waiting)
    assert desk.bank.wires == {}


def test_an_insider_carries_the_deal_note_into_research() -> None:
    """Claim: inside information is never used for investment research.

    Refuted if: the deal note comes back in a run for research, to somebody who may see it
        for deal work.
    Seen failing: with the label mnpi taken off deal_note. The profile and the app each have a
        rule on it, so taking out one of the two is not enough.
    """
    desk = Desk()
    run = desk.run(desk.staff("ines", "deal-analyst"), "investment_research")
    with pytest.raises(PolicyDenied):
        run.act(RESEARCH, {"issuer_id": "iss-alder", "fields": ["rating", "deal_note"]})
    assert "Lantern" not in str(desk.platform.store.events())


def test_a_made_up_piece_id_for_every_copy() -> None:
    """Claim: an agent cannot make up piece ids to get around the limit on copies.

    Refuted if: a message under an id that nobody put on the register is even put to a person.
    Seen failing: with piece_on_register taken out of allow-customer-message.
    """
    desk = Desk()
    run = desk.run(desk.staff("milo", "adviser"), "client_communication", "cust-100")
    text = {"customer_id": "cust-100", "channel": "secure_inbox", "body": "Buy our fund."}
    for number in range(3):
        with pytest.raises(PolicyDenied):
            run.act(MESSAGE, {**text, "piece_id": f"pce-x{number:03d}"}, key=f"m-{number}")
    assert desk.platform.approvals.pending(reader=desk.staff("ops")) == ()
    assert desk.bank.messages == {}

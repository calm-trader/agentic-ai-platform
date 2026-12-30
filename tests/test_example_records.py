"""The records that the example apps read must support each decision."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta, tzinfo
from decimal import Decimal, localcontext
from importlib import import_module

import pytest
from apps.client_service.scenarios import Desk
from apps.patient_access.scenarios import COORDINATOR, PHYSICIAN, PRIVACY_OFFICER, REFILL, Clinic

from causeway.adapters.tools import dispatch, resume
from causeway.errors import ContractViolation, NotExecuted, PolicyDenied
from causeway.runtime.workflow import RunStatus
from causeway.templates import refund_fits
from test_app_patient_access import REFILL_ASK
from test_app_starters import SYSTEMS


@pytest.mark.parametrize(("active", "controlled"), [
    ("false", False), (1, False), (True, 0), (True, None), (True, ""),
])
def test_bad_order(active, controlled):
    clinic = Clinic()
    order = clinic.records.prescriptions["RX-3001"]
    order.active, order.controlled = active, controlled
    run = clinic.run(COORDINATOR, "treatment", order.patient)
    assert clinic.refused(run, REFILL, REFILL_ASK, "k") == "fact_missing:prescription.refillable"
    assert not clinic.records.refills


@pytest.mark.parametrize("count", [True, 1.5, 0, -1])
def test_bad_count(count):
    order = Clinic().records.prescriptions["RX-3001"]
    order.refills_left = count
    assert not order.refillable(order.patient)


def test_clinic_caller():
    clinic = Clinic()
    who = replace(COORDINATOR, authenticated_at=None)
    run = clinic.run(who, "treatment", "PT-1001")
    assert run.delegation.body.principal == who


def test_clinic_voter():
    clinic = Clinic()
    run = clinic.run(COORDINATOR, "treatment", "PT-1001")
    pause = clinic.waits(run, REFILL, REFILL_ASK, "k")
    with pytest.raises(ContractViolation, match="sign in again"):
        clinic.decide(pause.approval_id, replace(PHYSICIAN, authenticated_at=None))
    clinic.decide(pause.approval_id, PHYSICIAN)
    assert run.act(REFILL, REFILL_ASK, key="k").verified


def test_late_callback():
    desk = Desk()
    bank = desk.bank
    customer, payee = "cust-100", "pye-mill"
    old = bank.payee_requests[customer, payee]
    _, version = bank.set_payee(customer, payee, old, "one")
    new = replace(old, account_number="99990000777")
    bank.payee_requests[customer, payee] = new
    bank.set_payee(customer, payee, new, "two")
    reason = "missing or changed version: check the current payee"
    for stale in (version, None, 2.0):
        with pytest.raises(NotExecuted, match=reason):
            bank.record_callback(payee, "old-call", version=stale)
    assert bank.payees[payee].callback_ref is None
    with pytest.raises(PolicyDenied):
        desk.send_wire(desk.staff("wanda", "wire-operator"), payee, "20000", "wire")
    assert not bank.wires


def test_current_callback():
    desk = Desk()
    bank = desk.bank
    customer, payee = "cust-100", "pye-mill"
    _, version = bank.set_payee(customer, payee, bank.payee_requests[customer, payee], "key")
    with pytest.raises(NotExecuted, match="missing reference: give the call reference"):
        bank.record_callback(payee, "   ", version=version)
    bank.record_callback(payee, "current", version=version)
    assert desk.send_wire(desk.staff("wanda", "wire-operator"), payee, "20000", "wire").verified


@pytest.mark.parametrize(("profile", "paid"), [("general", "40"), ("financial", "35")])
def test_overpaid(profile, paid):
    module = import_module(f"causeway.templates.{profile}.test_app")
    make, _, item, tool, field = SYSTEMS[profile]
    records = make()
    run = module.start(records)
    for amount, status in [(paid, "done"), ("0.01", "refused")]:
        args = {"customer_id": "CUS-1001", "amount": amount, field: item}
        waiting = dispatch(run, tool, args, amount)
        module.approve(run)
        with localcontext(prec=3):
            assert resume(run, waiting["action_id"])["status"] == status
    assert [r.amount for r in records.refunds.values()] == [Decimal(paid)]


@pytest.mark.parametrize(("profile", "first"), [("general", "39.99"), ("financial", "34.99")])
def test_final_cent(profile, first):
    make, _, item, _, _ = SYSTEMS[profile]
    records = make()
    with localcontext(prec=3):
        assert records.refund("one", item, Decimal(first))
        for _ in range(2):
            assert records.refund("two", item, Decimal("0.01"))
    assert len(records.refunds) == 2


def test_many_refunds():
    with localcontext(prec=3):
        assert not refund_fits(Decimal(100), Decimal("0.01"), [Decimal("0.01")] * 10000)


class RepeatedHour(tzinfo):
    def utcoffset(self, at):
        return timedelta(hours=-5 if at.fold else -4)


def test_repeated_hour():
    signed = datetime(2026, 11, 1, 1, 45, tzinfo=RepeatedHour())
    now = signed.replace(minute=15, fold=1)
    clinic = Clinic(now=now)
    form = clinic.records.authorizations[0]
    form.signed_at = signed
    assert form.live(now) and form.live(now.astimezone(UTC))
    runner, run, state = clinic.start_release()
    officer = replace(PRIVACY_OFFICER, authenticated_at=now)
    clinic.decide(state.pending_approval_id, officer)
    assert runner.resume(run).status is RunStatus.COMPLETED
    assert len(clinic.records.releases) == 1
    form.revoked_at = now
    assert form.live(signed) and not form.live(now)
    form.revoked_at = None
    form.expires_at = now
    assert form.live(signed) and not form.live(now)


@pytest.mark.parametrize("profile", ["general", "financial"])
def test_invalid_refund(profile):
    make, _, item, _, _ = SYSTEMS[profile]
    records = make()
    for invalid in (True, False, Decimal("NaN"), Decimal("Infinity"), -1, 0):
        assert not records.refund("one", item, invalid)
    assert records.refund("one", item, Decimal(1))
    assert not records.refund("one", item, True)


@pytest.mark.parametrize("profile", ["general", "financial"])
def test_whole_refund(profile):
    make, table, item, _, _ = SYSTEMS[profile]
    records = make()
    getattr(records, table)[item].paid = 2
    assert records.refund("one", item, 1)
    assert records.refund("two", item, 1)
    assert not records.refund("more", item, 1)

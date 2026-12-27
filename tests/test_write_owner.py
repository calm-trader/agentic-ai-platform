"""Change only the owner between the final policy check and the write."""

from dataclasses import replace

import pytest
from apps.patient_access.app import COORDINATOR, PHYSICIAN
from apps.patient_access.capabilities import REFILL
from apps.patient_access.scenarios import Clinic
from apps.sparring_partner.app import ENGINEER
from apps.sparring_partner.capabilities import CLOSE_CASE, OPEN_CASE
from apps.sparring_partner.scenarios import CASE, Office

from causeway.errors import NotExecuted
from test_app_benefits_casework import CASE as FILE
from test_app_benefits_casework import Office as Benefits
from test_app_benefits_casework import after_the_start, file_notice, paused, propose_issue, released
from test_app_client_service import Desk, credit, open_dispute
from test_app_patient_access import REFILL_ASK


def close():
    office = Office()
    run = office.run(ENGINEER, "model_review")
    opened = run.act(OPEN_CASE, CASE, key="one").output["case_id"]
    case = office.desk.cases[opened]

    def send():
        run.act(CLOSE_CASE, {"case_id": opened, "reason": "Opened twice."}, key="two")

    return office, send, lambda: setattr(case, "opened_by", "other"), lambda: case.status == "open"


def pay():
    desk = Desk()
    ref = open_dispute(desk, "txn-1001")["dispute_id"]

    def change():
        desk.bank.disputes[ref] = replace(desk.bank.disputes[ref], customer_id="other")

    return desk, lambda: credit(desk, ref, "100"), change, lambda: not desk.bank.credits


def refill():
    clinic = Clinic()
    run = clinic.run(COORDINATOR, "treatment", "PT-1001")
    pause = clinic.waits(run, REFILL, REFILL_ASK, "one")
    clinic.decide(pause.approval_id, PHYSICIAN)
    order = clinic.records.prescriptions["RX-3001"]

    def change():
        clinic.records.patients["PT-1002"].name = clinic.records.patients[order.patient].name
        order.patient = "PT-1002"

    return (clinic, lambda: run.act(REFILL, REFILL_ASK, key="one"), change,
            lambda: not clinic.records.refills)


def letter():
    office = Benefits()
    run = office.run(90001)
    office.case(90001).missing_evidence = ("proof_of_income",)
    args = dict(FILE, items=["proof_of_income"], channel="claimant-mail")

    def change():
        office.case(90001).claimant_id = "CLM-90002"

    return (office, lambda: run.act("evidence.request", args, key="letter"), change,
            lambda: not office.system.requests)


def release():
    office = Benefits()
    waiting = released(office)
    office.approve(waiting, "privacy-officer-1", "privacy_officer")

    def change():
        office.case(90001).claimant_id = "CLM-90002"

    return office, lambda: office.resume(waiting), change, lambda: not office.system.releases


def issue():
    office = Benefits()
    waiting = paused(propose_issue(office, 90001, file_notice(office, 90001)))
    office.approve(waiting, "official-3", "deciding_official")
    notices = office.case(90001).notices

    def change():
        notices[0] = replace(notices[0], claimant_id="CLM-90002")

    return office, lambda: office.resume(waiting), change, lambda: notices[0].sent_at is None


writes = pytest.mark.parametrize("prepare", [close, pay, refill, letter, release, issue])


@writes
def test_owner_change(prepare):
    office, send, change, untouched = prepare()
    after_the_start(office, change)
    with pytest.raises(NotExecuted):
        send()
    assert untouched()


@writes
def test_owner_stays(prepare):
    office, send, _, untouched = prepare()
    send()
    assert not untouched()
    office.platform.store.verify()


def test_changed_draft(monkeypatch):
    from apps.benefits_casework.records import CaseSystem

    from test_app_benefits_casework import draft

    office = Benefits()
    write = CaseSystem.add_notice

    def change(system, **kwargs):
        office.case(90001).claimant_id = "CLM-90002"
        return write(system, **kwargs)

    monkeypatch.setattr(CaseSystem, "add_notice", change)
    with pytest.raises(NotExecuted):
        draft(office)()
    assert not office.case(90001).notices

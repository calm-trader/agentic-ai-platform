"""Address votes follow the party and each dispatch. Only the lender knows the owner."""
from dataclasses import replace

import pytest

from causeway.contracts.human import DecisionOutcome
from causeway.contracts.risk import RiskTier, Touches
from causeway.errors import ConfigurationError, ContractViolation, NotExecuted
from causeway.registry import ArgumentSpec, ArgumentType, CapabilityResult
from causeway.stores import SqliteStore
from guard_kit import (
    LEAD,
    LEND,
    OTHER_CLERK,
    REFUND,
    SECOND_LEAD,
    SELL,
    Desk,
    ToolLibrary,
)
from test_guard_items import ASK, Loans
from test_guard_last_moment import address_book
from test_one_spelling import member
from test_returns import payment, reversible_return, voter
from test_review_people import dispose
from test_review_people import no_window as no_window

LOAN = dict(LEND, remark="4 Mill Lane")
OTHER = dict(SELL, member_id="M-1002")


class Lender(ToolLibrary):
    """The system of record can change while a request waits."""

    def __init__(self):
        super().__init__()
        self.borrowers = {"T-042": "M-1001", "T-043": "M-1002"}

    def write(self, intent, grant):
        if (intent.capability == "take_back"
                and self.borrowers.get(intent.resource) != intent.subject):
            raise NotExecuted("loan: wrong member: use the borrower on file")
        return super().write(intent, grant)


@pytest.mark.parametrize("source", ["waiting", "older", "disposed", "optional", "missing"])
@pytest.mark.usefixtures("no_window")
def test_handler_checks_owner(store, source):
    library = Lender()

    def change(cap):
        if cap.id == "take_back" and source == "waiting":
            return replace(cap, risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
                           irreversible=True, compensation_capability=None)
        return reversible_return(cap)

    if source in {"older", "disposed", "optional"}:
        old = Desk(store, library, change=change) if source == "optional" else Desk(store, library)
        run = old.run()
        run.act("lend_tool", LEND, key="loan")
        run.end()
        if source == "disposed":
            dispose(old)
            assert store.actions()[0].redacted
    d = Desk(store, library, change=change)
    other = d.run(subject="M-1002")
    if source == "waiting":
        library.borrowers["T-042"] = "M-1002"
        _, ask = d.approved("take_back", OTHER, run=other, key="back")
        library.borrowers["T-042"] = "M-1001"
        with pytest.raises(NotExecuted):
            d.resume(ask)
        _, right = d.approved("take_back", SELL, key="right")
        assert d.resume(right).verified
    else:
        if source == "missing":
            del library.borrowers["T-042"]
        with pytest.raises(NotExecuted):
            other.act("take_back", OTHER, key="wrong")
        assert other.act("take_back", dict(OTHER, tool_id="T-043"), key="right").verified
    assert library.did("take_back") == 1


def test_collision(store):
    def change(cap):
        if cap.id == "lend_tool":
            def lend(i, g):
                return CapabilityResult(external_ref="T-042" if i.subject == "M-1002" else "T-045")
            return replace(address_book(cap), handler=lend)
        return cap

    d = Desk(store, Lender(), change=change)
    d.run().act("lend_tool", LOAN, key="one")
    other = d.run(subject="M-1002")
    other.act("lend_tool", dict(LOAN, member_id="M-1002", tool_id="T-043"), key="two")
    with pytest.raises(NotExecuted):
        other.act("take_back", OTHER, key="wrong")
    assert d.run().act("take_back", SELL, key="right").verified


def test_reuse(store):
    library = Lender()
    d = Desk(store, library, change=address_book)
    d.run().act("lend_tool", LOAN, key="one")
    d.run().act("take_back", SELL, key="back")
    other = d.run(subject="M-1002")
    assert other.act("lend_tool", dict(LOAN, member_id="M-1002"), key="two").verified
    library.borrowers["T-042"] = "M-1002"
    assert other.act("take_back", OTHER, key="again").verified


def test_unused_index(tmp_path):
    path = tmp_path / "store.db"
    with SqliteStore(path) as store, store._transaction() as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='address_targets'").fetchone()
        db.execute("CREATE TABLE address_targets (target TEXT, action_id TEXT, field TEXT)")
        db.execute("INSERT INTO settings VALUES ('address_targets', 'ready')")
    with SqliteStore(path) as store:
        Desk(store, change=address_book).run().act("lend_tool", LOAN, key="loan")
        with store._reading() as db:
            assert not db.execute("SELECT * FROM address_targets").fetchall()


def test_missing_party(store):
    def change(cap):
        if cap.id == "change_address":
            args = (*cap.arguments[:-1], replace(cap.arguments[-1], holds_address=True))
            return replace(cap, arguments=args, bindings=replace(cap.bindings, subject=None))
        return cap

    with pytest.raises(ConfigurationError, match="change_address: address write: add subject="):
        Desk(store, change=change)


def test_different_names(store):
    def change(cap):
        if cap.id != "take_back":
            return address_book(cap)
        borrower = replace(cap.arguments[0], name="borrower")
        return replace(cap, arguments=(borrower, cap.arguments[1]),
                       bindings=replace(cap.bindings, subject="borrower"))

    run = Desk(store, Lender(), change=change).run()
    run.act("lend_tool", LOAN, key="loan")
    run.act("take_back", dict(borrower="M-1001", tool_id="T-042"), key="back")
    assert run.report().lines[0].undo == "all"


def spelling(cap):
    return member(r"[Éé]-[0-9]{4,6}", any_script=True)(address_book(cap))


@pytest.mark.parametrize("blank", [False, True])
@pytest.mark.usefixtures("no_window")
def test_spelling(store, blank):
    d = Desk(store, change=spelling)
    run = d.run(OTHER_CLERK, subject="É-01001")
    loan = run.act("lend_tool", dict(LOAN, member_id="É-01001"), key="loan")
    run.end()
    if blank:
        dispose(d)
        assert store.action(loan.action_id).redacted
    _, ask = d.waiting(arguments=dict(REFUND, member_id="é-001001"), run=d.run(subject="é-001001"))
    assert store.approval(ask.approval_id)[0].address_changes == (loan.action_id,)
    with pytest.raises(ContractViolation, match="conflicting step"):
        d.vote(ask.approval_id, OTHER_CLERK)


def refund(d, name, key):
    _, ask = d.approved(arguments=dict(REFUND, member_id=name), run=d.run(subject=name), key=key)
    return d.resume(ask)


@pytest.mark.parametrize("blank", [False, True])
@pytest.mark.usefixtures("no_window")
def test_total(store, blank):
    d = Desk(store, change=spelling)
    for key in ("one", "two"):
        refund(d, "É-01001", key)
    if blank:
        dispose(d)
        assert store.actions()[0].redacted
    assert d.refused(lambda: refund(d, "é-001001", "third")) == "limit_reached"


def test_other_member(store):
    d = Desk(store, change=spelling)
    d.run(OTHER_CLERK, subject="É-01001").act("lend_tool", dict(LOAN, member_id="É-01001"),
                                              key="loan")
    refund(d, "É-01001", "one")
    refund(d, "É-01001", "two")
    paid = refund(d, "é-1002", "third")
    assert paid.verified
    assert not store.approval(store.action(paid.action_id).approval_id)[0].address_changes


def test_integer_supplier(store):
    def change(cap):
        if cap.id == "lend_tool":
            args = address_book(cap).arguments
            return replace(cap, arguments=(replace(args[0], pattern=r"[0-9]{4}"), *args[1:]))
        if cap.id == "refund_deposit":
            supplier = ArgumentSpec("supplier", ArgumentType.INTEGER, "Supplier",
                                    minimum=1000, maximum=9999)
            return replace(cap, arguments=(*cap.arguments, supplier))
        return cap

    d = Desk(store, change=change)
    d.run(OTHER_CLERK, subject="1234").act("lend_tool", dict(LOAN, member_id="1234"), key="loan")
    for number in (1235, 1234):
        _, ask = d.waiting(arguments=dict(REFUND, supplier=number), key=str(number))
        assert bool(store.approval(ask.approval_id)[0].address_changes) == (number == 1234)


def test_money_writer(store):
    def change(cap):
        if cap.id == "refund_deposit":
            account = ArgumentSpec("account", ArgumentType.STRING, "New bank account",
                                   pattern=r"DE[0-9]{8}", holds_address=True, required=False)
            return replace(cap, arguments=(*cap.arguments, account),
                           touches={Touches.MONEY, Touches.RECORD})
        return cap

    d = Desk(store, change=change)
    _, first = d.approved(arguments=dict(REFUND, account="DE12345678"), key="first",
                          run=d.run(OTHER_CLERK))
    d.resume(first)
    _, ask = d.waiting()
    for person in (OTHER_CLERK, LEAD):
        with pytest.raises(ContractViolation, match="conflicting step"):
            d.vote(ask.approval_id, person)
    d.vote(ask.approval_id, SECOND_LEAD)
    assert d.resume(ask).verified


def batch(store):
    loans = Loans()

    def change(cap):
        if cap.id != "lend_tool":
            return cap
        many = loans.batch(cap)
        return replace(many, arguments=(*many.arguments, address_book(cap).arguments[-1]))

    return Desk(store, loans, change=change), loans


def lend_many(d):
    return d.run(OTHER_CLERK).act("lend_tool", dict(ASK, remark="4 Mill Lane"), key="loans")


@pytest.mark.parametrize("item", [1, 2])
def test_later_item(store, item):
    d, loans = batch(store)
    votes = []

    def approve():
        if len(loans.calls) == item:
            votes.append(d.approved()[1])

    loans.after = approve
    assert lend_many(d).items_done == 3
    assert d.refused(lambda: d.resume(votes[0])) == "stale_decision"
    assert not loans.did("refund_deposit")


def test_fresh_vote(store):
    d, _ = batch(store)
    assert lend_many(d).items_done == 3
    _, ask = d.approved()
    assert d.resume(ask).verified


def test_old_write(store):
    old = Desk(store, change=address_book)
    old.run().act("lend_tool", LOAN, key="loan")
    d = Desk(store, change=lambda cap: replace(cap, version="2"))
    d.wait(hours=80)
    clerk = voter(d, OTHER_CLERK)
    back = d.run(clerk).act("take_back", SELL, key="back")
    item = payment(d)
    assert item.address_changes == (back.action_id,)
    with pytest.raises(ContractViolation, match="conflicting step"):
        d.vote(item.approval_id, clerk)
    d.vote(item.approval_id, LEAD)


def test_corrected(store):
    d = Desk(store, change=address_book)
    _, first = d.waiting(key="first")
    d.vote(first.approval_id, LEAD, DecisionOutcome.DENIED)
    d.run(OTHER_CLERK).act("lend_tool", LOAN, key="move")
    _, ask = d.approved(arguments=dict(REFUND, amount="10.00"), key="fixed")
    facts = store.approval(ask.approval_id)[0].packet.facts
    assert "address" in facts[0] and "1 earlier no" in facts[1] and "changed amount" in facts[2]
    assert d.resume(ask).verified


def test_failed_item(store):
    d, loans = batch(store)

    def unavailable():
        if len(loans.calls) == 2:
            raise NotExecuted("tool unavailable")

    loans.before = unavailable
    loans.after = lambda: d.wait(hours=80)
    assert lend_many(d).items_done == 1
    d.wait(minutes=2)
    fact = payment(d).packet.facts[0]
    assert "tried 2 minutes ago" in fact and "may have changed" in fact


@pytest.mark.usefixtures("no_window")
def test_stored_undo_without_registry(store):
    d = Desk(store, change=address_book)
    d.run().act("lend_tool", LOAN, key="loan")
    _, ask = d.waiting()
    assert store.address_warnings(ask.action_id, d.now, frozenset())


@pytest.mark.parametrize("reverse_link", [False, True])
def test_old_chain(store, reverse_link):
    old = Desk(store, change=reversible_return)
    first = old.run().act("lend_tool", LOAN, key="loan")
    back = old.run().act("take_back", SELL, key="back")
    # An earlier release wrote the undo names but left the first return unmarked.
    with store._transaction() as db:
        db.execute("UPDATE actions SET body = json_set(body, '$.fields.can_restore_address',"
                   " json('false')) WHERE action_id = ?", (back.action_id,))
        if reverse_link:
            db.execute("UPDATE actions SET body = json_set(body, '$.fields.compensation', null)"
                       " WHERE action_id = ?", (first.action_id,))

    def change(cap):
        if cap.id == "sell_tool":
            cap = reversible_return(cap)
        if cap.id == "lend_tool" and reverse_link:
            cap = replace(cap, compensation_capability=None, irreversible=True,
                          risk_tier=RiskTier.R3_CUSTOMER_IMPACT)
        return replace(cap, version="2")

    d = Desk(store, change=change)
    d.wait(hours=80)
    last = d.run(voter(d, OTHER_CLERK)).act("sell_tool", SELL, key="restore")
    assert payment(d).address_changes == (last.action_id,)


def test_link_during_list(store):
    loans = Loans()
    d = Desk(store, loans, change=lambda c: loans.batch(c) if c.id == "take_back" else c)
    votes = []

    def before_next():
        if len(loans.calls) == 1:
            loans.after = lambda: None
            # Another worker records an address write whose undo is this running list.
            original = d.run().act("lend_tool", LEND, key="old")
            with store._transaction() as db:
                db.execute("UPDATE actions SET body = json_set(body, '$.fields.writes_address',"
                           " json('true')) WHERE action_id = ?", (original.action_id,))
            votes.append(d.approved()[1])

    loans.after = before_next
    back = d.run(OTHER_CLERK).act("take_back", ASK, key="back")
    assert back.action_id in store.approval(votes[0].approval_id)[0].address_changes
    assert d.refused(lambda: d.resume(votes[0])) == "stale_decision"

"""One comparison for each kind of limit, whatever the id looks like."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from causeway.contracts.limits import Limit, LimitScope
from causeway.errors import ContractViolation, OutcomeUnknown
from causeway.registry import ArgumentSpec, ArgumentType, CapabilityResult
from guard_kit import LEND, REFUND, Desk, fields_only, person
from test_one_spelling import member

WIDE = "\uff50\uff45\uff54\uff52\uff41"
CLERKS = ["clerk-1", "clerk-01", "EMP-0042", "j\u00f6rg", "petra.gro\u00df", WIDE]
PARTIES = ["M-1001", "M-01001", "m-1001", "ma\u00df-1001"]
LISTS = {
    LimitScope.PRINCIPAL: CLERKS,
    LimitScope.SUBJECT: PARTIES,
    LimitScope.RESOURCE: PARTIES,
    LimitScope.TENANT: ["M-1001"],
}
names = member(r"\w{1,8}-[0-9]{4,5}", any_script=True)


def desk(store, scope, days=1):
    def change(cap):
        cap = names(cap)
        if cap.id != "lend_tool":
            return cap
        if scope is LimitScope.RESOURCE:
            cap = replace(cap, bindings=replace(cap.bindings, resource="member_id"))
        return replace(cap, limits=(Limit(scope, timedelta(days=days), max_count=2),))

    return Desk(store, change=change)


def lend(d, scope, name, n):
    who, member_id = (name, "M-1001") if scope is LimitScope.PRINCIPAL else ("clerk-9", name)
    run = d.run(person(who, "clerk"), subject=member_id)
    return run.act("lend_tool", dict(LEND, member_id=member_id, tool_id=f"T-04{n}"), key=str(n))


@pytest.mark.parametrize(("scope", "name"), [(s, n) for s, names in LISTS.items() for n in names])
def test_one_spelling_has_its_whole_limit(store, scope, name):
    d = desk(store, scope)
    for n in range(2):
        lend(d, scope, name, n)
    assert d.refused(lambda: lend(d, scope, name, 2)) == "limit_reached"


@pytest.mark.parametrize(
    ("scope", "one", "other"),
    [
        (LimitScope.PRINCIPAL, "petra.gro\u00df", "PETRA.GROSS"),
        (LimitScope.PRINCIPAL, "petra", WIDE),
        (LimitScope.PRINCIPAL, "EMP-0042", "emp-0042"),
        (LimitScope.SUBJECT, "M-1001", "m-01001"),
        (LimitScope.RESOURCE, "M-1001", "m-01001"),
    ],
)
def test_two_spellings_share_a_limit(store, scope, one, other):
    d = desk(store, scope)
    lend(d, scope, one, 0)
    lend(d, scope, other, 1)
    assert d.refused(lambda: lend(d, scope, other, 2)) == "limit_reached"


@pytest.mark.parametrize(
    ("scope", "one", "other"),
    [
        (LimitScope.PRINCIPAL, "clerk-1", "clerk-01"),
        (LimitScope.SUBJECT, "ma\u00df-1001", "mass-1001"),
    ],
)
def test_two_owners_have_two_limits(store, scope, one, other):
    d = desk(store, scope)
    for n in range(2):
        lend(d, scope, one, n)
    lend(d, scope, other, 2)


@pytest.mark.parametrize(
    ("payee", "votes", "paid"),
    [
        ("clerk-7", "clerk-01", True),
        ("clerk-1", "clerk-01", False),
        ("clerk-01", "CLERK-01", False),
    ],
)
def test_a_typed_payee_may_be_the_approver(store, payee, votes, paid):
    spec = ArgumentSpec("payee", ArgumentType.STRING, "Payee", pattern=r"clerk-[0-9]{1,3}")
    d = Desk(store, change=fields_only("refund_deposit", lambda c: replace(
        c, arguments=(*c.arguments, spec), bindings=replace(c.bindings, resource="payee"))))
    _, waiting = d.waiting(arguments=dict(REFUND, payee=payee))
    if paid:
        d.vote(waiting.approval_id, person(votes, "lead"))
        assert d.resume(waiting).verified
    else:
        with pytest.raises(ContractViolation, match="names this person"):
            d.vote(waiting.approval_id, person(votes, "lead"))


def paid_with(store, given, verifier):
    def handler(intent, grant):
        d.library.write(intent, grant)
        return CapabilityResult(external_ref=given)

    d = Desk(store, change=fields_only("refund_deposit", lambda c: replace(
        c, handler=handler, verifier=verifier,
        reconciler=lambda i, k: CapabilityResult(external_ref="42"))))
    return d, d.approved()[1]


@pytest.mark.parametrize("given", [Decimal(42), b"42", 42.0], ids=repr)
def test_a_no_without_the_id_is_not_final(store, given):
    d, waiting = paid_with(store, given, lambda i, r: r.external_ref == "42")
    with pytest.raises(OutcomeUnknown):
        d.resume(waiting)
    assert d.guard.reconcile(waiting.action_id).verified
    assert d.library.did("refund_deposit") == 1


def test_a_yes_without_the_id_counts(store):
    """This check looks the payment up by its own key."""
    d, waiting = paid_with(store, Decimal(42), lambda i, r: True)
    assert d.resume(waiting).verified


@pytest.mark.parametrize("given", [None, "41"])
def test_a_no_with_the_whole_reply_is_final(store, given):
    d, waiting = paid_with(store, given, lambda i, r: r.external_ref == "42")
    with pytest.raises(OutcomeUnknown):
        d.resume(waiting)
    with pytest.raises(OutcomeUnknown):
        d.guard.reconcile(waiting.action_id)

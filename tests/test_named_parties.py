"""The parties on both sides of an address warning and the person behind a limit."""

from dataclasses import replace
from datetime import timedelta

import pytest

from causeway.contracts.limits import Limit, LimitScope
from causeway.errors import ConfigurationError, ContractViolation, OutcomeUnknown
from causeway.registry import INSIDE, ArgumentSpec, ArgumentType, Text
from causeway.stores import SqliteStore
from guard_kit import (
    LEAD,
    MOVE,
    NOW,
    OTHER_CLERK,
    REFUND,
    SECOND_LEAD,
    SELL,
    Desk,
    ToolLibrary,
    person,
    raising,
)
from store_helpers import NOW as START
from store_helpers import SIGNER, check, record
from test_review_people import dispose
from test_review_people import one_day as one_day
from test_review_people import scheduled_store as scheduled_store
from test_store_contract import started_payment

SUPPLIER = ArgumentSpec("supplier", ArgumentType.STRING, "Supplier", pattern=r"[Ss]-[0-9]{4,5}")
PAY = dict(REFUND, supplier="s-07001")
PROSE = ArgumentSpec("payee", ArgumentType.STRING, "Payee", text=Text.FOR_A_PERSON, max_length=80)


def payees(cap):
    if cap.id == "change_address":
        member, address = cap.arguments
        return replace(cap, arguments=(member, replace(address, holds_address=True)))
    if cap.id == "refund_deposit":
        return replace(cap, arguments=(*cap.arguments, PROSE), destinations=INSIDE,
                       conflicts_with=frozenset())
    return cap


@pytest.mark.parametrize("settle", [False, True])
def test_prose_decision(store, settle):
    d = Desk(store, change=payees)
    _, ask = d.waiting(arguments=dict(REFUND, payee=LEAD.id))
    if settle:
        d.vote(ask.approval_id, SECOND_LEAD)
        d.library.before = raising(TimeoutError())
        with pytest.raises(OutcomeUnknown):
            d.resume(ask)
        with pytest.raises(ContractViolation, match="names this person"):
            d.platform.approvals.settle(action_id=ask.action_id, person=LEAD, happened=False,
                                        now=d.now, reason="Checked the complete signed ledger")
    else:
        with pytest.raises(ContractViolation, match="names this person"):
            d.vote(ask.approval_id, LEAD)


def test_typed_party(store):
    d = Desk(store, change=payees)
    _, ask = d.waiting(arguments=dict(REFUND, payee="O\u2019Neil\nPark"))
    with pytest.raises(ContractViolation, match="names this person"):
        d.vote(ask.approval_id, person("O'Neil Park", "lead"))
    d.vote(ask.approval_id)
    assert d.resume(ask).verified


def test_prose_field_choice(store):
    def change(cap):
        if cap.id != "refund_deposit":
            return cap
        choices = replace(PROSE, type=ArgumentType.STRING_LIST, choices=("reference", LEAD.id))
        return replace(cap, arguments=(*cap.arguments, choices), destinations=INSIDE,
                       bindings=replace(cap.bindings, fields="payee"))

    d = Desk(store, change=change)
    _, ask = d.waiting(arguments=dict(REFUND, payee=["reference", LEAD.id]))
    with pytest.raises(ContractViolation, match="names this person"):
        d.vote(ask.approval_id, LEAD)


def move_member(d, **extra):
    args = dict(MOVE, member_id="M-2002") | extra
    run, ask = d.approved("change_address", args, run=d.run(OTHER_CLERK, subject="M-2002"))
    assert d.resume(ask).verified
    run.end()
    return ask.action_id


@pytest.mark.parametrize("side", ["payment", "change", "list"])
@pytest.mark.usefixtures("one_day")
def test_prose_warning(tmp_path, side):
    def change(cap):
        cap = payees(cap)
        if side == "change" and cap.id == "change_address":
            return replace(cap, arguments=(*cap.arguments, replace(PROSE, names_party=True)))
        if side == "list" and cap.id == "refund_deposit":
            many = replace(PROSE, type=ArgumentType.STRING_LIST)
            return replace(cap, arguments=(*cap.arguments[:-1], many))
        return cap

    path = tmp_path / "desk.db"
    now = NOW
    with SqliteStore(path, clock=lambda: now) as store:
        d = Desk(store, change=change, now=now)
        extra = {"payee": REFUND["member_id"]} if side == "change" else {}
        action = move_member(d, **extra)
        d.now = now = NOW + timedelta(days=1, seconds=1)
        assert dispose(d) and store.action(action).redacted
    with SqliteStore(path, clock=lambda: now) as store:
        d = Desk(store, change=change, now=now)
        payee = {"payment": "M-2002", "change": "M-3003", "list": ["M-1000", "M-2002"]}[side]
        _, ask = d.waiting(arguments=dict(REFUND, payee=payee))
        assert store.approval(ask.approval_id)[0].address_changes == (action,)
        with pytest.raises(ContractViolation, match="conflicting step"):
            d.vote(ask.approval_id, OTHER_CLERK, signed_in=now)
        d.vote(ask.approval_id, SECOND_LEAD, signed_in=now)
        assert d.resume(ask).verified


@pytest.mark.parametrize("payee", [f"{LEAD.id} checked M-2002.", "M-3003", "Desk 3\nNorth Wing"])
def test_prose_neighbour(store, payee):
    d = Desk(store, change=payees)
    move_member(d)
    _, ask = d.approved(arguments=dict(REFUND, payee=payee))
    assert not store.approval(ask.approval_id)[0].address_changes
    assert d.resume(ask).verified


def test_currency_without_amount(store):
    def change(cap):
        cap = payees(cap)
        if cap.id == "change_address":
            code = ArgumentSpec("code", ArgumentType.ENUM, "Code", choices=("M-1001",))
            return replace(cap, arguments=(*cap.arguments, code),
                           bindings=replace(cap.bindings, currency="code"))
        return cap

    d = Desk(store, change=change)
    move_member(d, code="M-1001", address="M-1001")
    _, ask = d.waiting(arguments=dict(REFUND, payee="M-3003"))
    assert store.approval(ask.approval_id)[0].address_changes == ()


def suppliers(cap):
    if cap.id == "change_address":
        member, address = cap.arguments
        supplier = replace(SUPPLIER, names_party=True)
        many = replace(supplier, name="suppliers", type=ArgumentType.STRING_LIST,
                       resolves="member_in_good_standing")
        args = (member, replace(address, holds_address=True), supplier, many)
        return replace(cap, arguments=args)
    if cap.id == "refund_deposit":
        return replace(cap, arguments=(*cap.arguments, SUPPLIER), conflicts_with=frozenset())
    return cap


def change_address(d):
    args = dict(MOVE, member_id="M-2002", supplier="S-7002", suppliers=["S-7000", "S-7001"])
    run, ask = d.approved("change_address", args, run=d.run(OTHER_CLERK, subject="M-2002"))
    assert d.resume(ask).verified
    run.end()
    return ask.action_id


@pytest.mark.parametrize("supplier", ["s-07001", "S-7002"])
@pytest.mark.parametrize("erase", [False, True])
@pytest.mark.usefixtures("one_day")
def test_changed_party(tmp_path, supplier, erase):
    path, copy = tmp_path / "desk.db", tmp_path / "copy.db"
    now = NOW
    with SqliteStore(path, clock=lambda: now) as store:
        action = change_address(Desk(store, change=suppliers))
    if erase:
        now += timedelta(days=1, seconds=1)
        with SqliteStore(path, clock=lambda: now) as store:
            kind = store.action(action).retention_class
            store.dispose(before=NOW + timedelta(seconds=1), retention_class=kind, authority="ops")
            assert store.action(action).redacted
            assert "s-7001" not in "\n".join(store._db.iterdump()).lower()
        SqliteStore.back_up(path, copy, by="ops")
    with SqliteStore(copy if erase else path, clock=lambda: now) as store:
        d = Desk(store, change=suppliers, now=now)
        if erase:
            d.platform.set_switch("all", off=False, by="ops", reason="Checked the backup")
        _, ask = d.waiting(arguments=dict(PAY, supplier=supplier))
        assert store.approval(ask.approval_id)[0].address_changes == (action,)
        with pytest.raises(ContractViolation, match="conflicting step"):
            d.vote(ask.approval_id, LEAD, signed_in=now)
        d.vote(ask.approval_id, SECOND_LEAD, signed_in=now)
        assert d.resume(ask).verified


def test_other_party(store):
    d = Desk(store, change=suppliers)
    change_address(d)
    _, ask = d.approved(arguments=dict(PAY, supplier="S-7003"))
    assert not store.approval(ask.approval_id)[0].address_changes
    assert d.resume(ask).verified


def test_late_change(store):
    d = Desk(store, change=suppliers)
    _, ask = d.approved(arguments=PAY)
    change_address(d)
    assert d.refused(lambda: d.resume(ask)) == "stale_decision"


def numbers(cap):
    if cap.id == "change_address":
        member, address = cap.arguments
        return replace(cap, arguments=(replace(member, pattern=r"[0-9]{1,4}"),
                                       replace(address, holds_address=True)))
    if cap.id == "refund_deposit":
        days = ArgumentSpec("days", ArgumentType.INTEGER, "Days", minimum=1, maximum=365,
                            names_party=False)
        total = Limit(LimitScope.SUBJECT, timedelta(days=1), max_total=100, of="days")
        return replace(cap, limits=(*cap.limits, total), arguments=(*cap.arguments, days),
                       conflicts_with=frozenset())
    return cap


def test_quantity(store):
    d = Desk(store, change=numbers)
    _, move = d.approved("change_address", dict(MOVE, member_id="0040"),
                         run=d.run(OTHER_CLERK, subject="0040"))
    d.resume(move)
    _, ask = d.waiting(arguments=dict(REFUND, days=40))
    assert not store.approval(ask.approval_id)[0].address_changes
    d.vote(ask.approval_id)
    assert d.resume(ask).verified


@pytest.mark.parametrize("settle", [False, True])
def test_quantity_vote(store, settle):
    d = Desk(store, change=numbers)
    _, ask = d.waiting(arguments=dict(REFUND, days=42))
    reviewer = person("0042", "lead")
    if settle:
        d.vote(ask.approval_id)
        d.library.before = raising(TimeoutError())
        with pytest.raises(OutcomeUnknown):
            d.resume(ask)
        d.platform.approvals.settle(action_id=ask.action_id, person=reviewer, happened=False,
                                    now=d.now, reason="Checked the complete signed ledger")
    else:
        d.vote(ask.approval_id, reviewer)
        assert d.resume(ask).verified


def test_person_lookup(store):
    store.use_default_retention("short", tag=SIGNER.tag)
    mine = record()
    limit = check(mine, max_count=2)

    def steps():
        calls = 0

        def count():
            nonlocal calls
            calls += 1
            return 0

        store._db.set_progress_handler(count, 1)
        try:
            assert store.spend([limit], now=START)[limit.key][1] == 0
        finally:
            store._db.set_progress_handler(None, 0)
        return calls

    steps()
    before = steps()
    for n in range(100):
        started_payment(store, "1", principal_id=f"worker-{n}")
    assert steps() <= before + 200


def test_erased_person(scheduled_store):
    store, clock = scheduled_store
    from test_limit_key import desk, lend

    scope = LimitScope.PRINCIPAL
    d = desk(store, scope, days=2)
    lend(d, scope, "staff-01", 0)
    lend(d, scope, "STAFF-01", 1)
    d.wait(days=1, seconds=1)
    clock.now = d.now
    assert dispose(d)
    assert store._db.execute("SELECT principal_key FROM actions").fetchall() == [(None,), (None,)]
    assert d.refused(lambda: lend(d, scope, "Staff-01", 2)) == "limit_reached"
    assert lend(d, scope, "staff-1", 3).verified


@pytest.mark.parametrize("route", ["helper", "workflow", "tool", "mcp"])
def test_routes(store, route):
    from causeway.adapters.mcp import McpServer
    from causeway.adapters.session import Session
    from causeway.adapters.tools import dispatch
    from causeway.runtime.workflow import StepOutcome
    from guard_kit import CLERK, WORKLOAD
    from test_review_people import one_step
    from test_security_team import ask

    d = Desk(store, change=suppliers)
    action = change_address(d)
    cap = "refund_deposit"
    if route == "helper":
        helper = d.run().spawn(capabilities=frozenset({cap}))
        d.waiting(arguments=PAY, run=helper)
    elif route == "workflow":
        def step(run, state):
            run.act(cap, PAY, part="pay")
            return StepOutcome.finish()

        one_step(step, cap).start(d.run(), initial={"case": "A"})
    elif route == "tool":
        assert dispatch(d.run(), cap, PAY, "pay")["status"] == "needs_approval"
    else:
        session = Session(principal=CLERK, workload=WORKLOAD, purpose="lending", subject="M-1001",
                          capabilities=frozenset({cap}), id="desk")
        assert ask(McpServer(d.platform, session), PAY, "pay")["status"] == "needs_approval"
    item, = d.queue()
    assert store.approval(item.approval_id)[0].address_changes == (action,)


def test_missing_tags(tmp_path):
    from store_helpers import asked, begin, move

    now = START
    with SqliteStore(tmp_path / "direct.db", clock=lambda: now) as store:
        store.use_default_retention("std", days={"std": 1})
        item = replace(record(party_arguments=frozenset({"tags"})), writes_address=True,
                       party_tag="known", resource_tag="known")
        store.create_action(item, asked(item))
        begin(store, item)
        move(store, item, "tool.action_succeeded")
        now += timedelta(hours=25)
        kept = timedelta(days=1)
        with pytest.raises(ContractViolation, match="missing tag inside a window"):
            store.dispose(before=now - kept, retention_class="std", authority="schedule")
        assert not store.action(item.intent.action_id).redacted
        store.use_default_retention("std", tag=SIGNER.tag)
        assert store.dispose(before=now - kept, retention_class="std", authority="schedule")


def test_returned_units(store):
    from causeway.contracts.action import named_ids
    from test_limits import quantity

    d = Desk(store, change=quantity)
    args = dict(member_id="M-1001", tool_id="T-042", quantity=20)
    loan = d.run().act("lend_tool", args, key="lend")
    back = d.run().act("take_back", dict(args, return_of=loan.action_id), key="back")
    assert named_ids(store.action(back.action_id).intent) == {"M-1001", "T-042", "20"}


def test_shared_currency(store):
    from causeway.contracts.risk import Touches

    def change(cap):
        if cap.id != "refund_deposit":
            return cap
        code = ArgumentSpec("code", ArgumentType.ENUM, "Currency", choices=("EUR",))
        address = ArgumentSpec("account", ArgumentType.STRING, "New bank account",
                               pattern=r"DE[0-9]{8}", holds_address=True, required=False)
        return replace(cap, arguments=(*cap.arguments, code, address),
                       bindings=replace(cap.bindings, currency="code", fixed_currency=None),
                       touches={Touches.MONEY, Touches.RECORD})

    d = Desk(store, change=change)
    args = dict(REFUND, member_id="M-2002", account="DE12345678", code="EUR")
    _, first = d.approved(arguments=args, run=d.run(OTHER_CLERK, subject="M-2002"))
    d.resume(first)
    _, next_one = d.waiting(arguments=dict(REFUND, code="EUR"))
    assert not store.approval(next_one.approval_id)[0].address_changes
    d.vote(next_one.approval_id)
    assert d.resume(next_one).verified


@pytest.mark.parametrize("empty", [False, True])
def test_unreadable_history(scheduled_store, empty, monkeypatch):
    store, clock = scheduled_store
    d = Desk(store, change=suppliers)
    change_address(d)
    d.wait(days=1, seconds=1)
    clock.now = d.now
    assert dispose(d)
    _, ask = d.waiting(arguments=PAY)
    monkeypatch.setattr(store, "_tag", (lambda *_: "") if empty else None)
    with pytest.raises(ContractViolation, match="address: missing tag key: open"):
        store.address_warnings(ask.action_id, d.now, frozenset())


@pytest.mark.parametrize("empty", [False, True])
def test_bare_total(tmp_path, empty):
    from store_helpers import move

    later = START + timedelta(hours=2)
    now = START
    with SqliteStore(tmp_path / "bare.db", clock=lambda: now) as store:
        store.use_default_retention("std", days={"std": 1})
        first = started_payment(store, "1", principal_id="Staff-02")
        move(store, first, "tool.action_succeeded")
        if empty:
            store.use_default_retention("std", tag=lambda *_: "")
        now = later + timedelta(days=1)
        assert store.dispose(before=later, retention_class="std", authority="ops")
        for tag in ([SIGNER.tag] if empty else [None, SIGNER.tag]):
            store.use_default_retention("std", tag=tag)
            for name, count in (("staff-2", 0), ("STAFF-02", 1)):
                limit = check(record(principal_id=name), max_count=1)
                assert store.spend([limit], now=later)[name][1] == count


@pytest.mark.parametrize("binding", ["currency", "fields", "limit"])
def test_wrong_binding(store, binding):
    def change(cap):
        if binding == "limit":
            cap = numbers(cap)
            if cap.id == "refund_deposit":
                days = replace(cap.arguments[-1], names_party=None)
                return replace(cap, arguments=(*cap.arguments[:-1], days))
            return cap
        cap = payees(cap)
        if cap.id != "refund_deposit":
            return cap
        choices = ("M-2002",)
        if binding == "currency":
            arg = ArgumentSpec("payee", ArgumentType.ENUM, "Payee", choices=choices)
            bind = replace(cap.bindings, currency="payee", fixed_currency=None)
        else:
            arg = ArgumentSpec("payee", ArgumentType.STRING_LIST, "Payees", choices=choices)
            bind = replace(cap.bindings, fields="payee")
        return replace(cap, arguments=(*cap.arguments[:-1], arg), bindings=bind)

    d = Desk(store, change=change)
    if binding == "limit":
        _, ask = d.approved("change_address", dict(MOVE, member_id="0040"),
                            run=d.run(OTHER_CLERK, subject="0040"))
        d.resume(ask)
        action = ask.action_id
        args = dict(REFUND, days=40)
    else:
        action = move_member(d)
        args = dict(REFUND, payee=["M-2002"] if binding == "fields" else "M-2002")
    _, ask = d.waiting(arguments=args)
    assert store.approval(ask.approval_id)[0].address_changes == (action,)
    with pytest.raises(ContractViolation, match="conflicting step"):
        d.vote(ask.approval_id, OTHER_CLERK)


@pytest.mark.parametrize("kind", ["branch", "channel", "destination", "code", "codes",
                                  "number", "note", "flag"])
def test_shared_data(store, kind):
    from causeway.contracts.identity import DataClass

    channel = ArgumentSpec("channel", ArgumentType.ENUM, "Channel", choices=("phone", "desk"))
    spec, value = {
        "channel": (channel, "phone"),
        "destination": (channel, "phone"),
        "branch": (ArgumentSpec("branch", ArgumentType.STRING, "Branch", pattern=r"B-[0-9]",
                                resolves="branch_open", names_party=False), "B-7"),
        "code": (ArgumentSpec("code", ArgumentType.STRING, "Code", pattern=r"C-[0-9]",
                              names_party=False), "C-7"),
        "codes": (ArgumentSpec("codes", ArgumentType.STRING_LIST, "Codes",
                               choices=("phone", "desk")), ["phone"]),
        "number": (ArgumentSpec("copies", ArgumentType.INTEGER, "Copies", minimum=1,
                                maximum=9, names_party=False), 1),
        "note": (replace(PROSE, name="note", names_party=False, max_length=20000), "word " * 3800),
        "flag": (ArgumentSpec("called", ArgumentType.BOOLEAN, "Called"), True),
    }[kind]

    def change(cap):
        if cap.id not in ("refund_deposit", "change_address"):
            return cap
        if cap.id == "change_address":
            cap = payees(cap)
        else:
            cap = replace(cap, conflicts_with=frozenset(), destinations=INSIDE)
        options = {}
        if kind == "destination":
            options = dict(bindings=replace(cap.bindings, destination="channel"),
                           destinations={"phone": DataClass.RESTRICTED})
        return replace(cap, arguments=(*cap.arguments, spec), **options)

    library = ToolLibrary()
    library.facts["branch_open"] = True
    d = Desk(store, library, change=change)
    extra = {spec.name: value}
    for i in range(3):
        _, pay = d.waiting(arguments=dict(REFUND, amount="10") | extra, key=f"pay{i}")
        assert not store.approval(pay.approval_id)[0].address_changes
        d.vote(pay.approval_id, OTHER_CLERK)
        member = f"M-{2002+i}"
        run, move = d.approved("change_address", dict(MOVE, member_id=member) | extra,
                               run=d.run(OTHER_CLERK, subject=member), key=f"move{i}")
        assert d.resume(move).verified
        run.end()
        assert d.resume(pay).verified
    assert library.did("refund_deposit") == 3
    assert not store._db.execute("SELECT 1 FROM action_parties").fetchall()


@pytest.mark.parametrize("choice", [False, True])
def test_supplier_destination(store, choice):
    from causeway.contracts.identity import DataClass

    def change(cap):
        if cap.id == "change_address":
            spec = (ArgumentSpec("supplier", ArgumentType.ENUM, "Supplier", choices=("S-7001",))
                    if choice else SUPPLIER)
            cap = payees(cap)
            return replace(cap, arguments=(*cap.arguments, replace(spec, names_party=True)),
                           bindings=replace(cap.bindings, destination="supplier"),
                           destinations={"S-7001": DataClass.RESTRICTED})
        if cap.id == "refund_deposit":
            many = replace(SUPPLIER, type=ArgumentType.STRING_LIST)
            return replace(cap, arguments=(*cap.arguments, many), conflicts_with=frozenset())
        return cap

    d = Desk(store, change=change)
    action = move_member(d, supplier="S-7001")
    _, pay = d.waiting(arguments=dict(PAY, supplier=["S-7000", "s-07001"]))
    assert store.approval(pay.approval_id)[0].address_changes == (action,)


def test_destination_vote(store):
    def change(cap):
        if cap.id != "refund_deposit":
            return cap
        arg = ArgumentSpec("channel", ArgumentType.ENUM, "Channel", choices=("phone",),
                           names_party=False)
        return replace(cap, arguments=(*cap.arguments, arg),
                       bindings=replace(cap.bindings, destination="channel"))

    d = Desk(store, change=change)
    _, pay = d.waiting(arguments=dict(REFUND, channel="phone"))
    d.vote(pay.approval_id, person("phone", "lead"))


@pytest.mark.parametrize("cap_id", ["take_back", "sell_tool"])
def test_restore_supplier(store, cap_id):
    from test_returns import reversible_return

    def change(cap):
        cap = reversible_return(cap)
        if cap.id == cap_id:
            return replace(cap, arguments=(*cap.arguments, replace(SUPPLIER, names_party=True)))
        if cap.id == "refund_deposit":
            return suppliers(cap)
        return cap

    d = Desk(store, change=change)
    run = d.run(OTHER_CLERK, subject="M-2002", capabilities=frozenset({cap_id}))
    back = run.act(cap_id, dict(SELL, member_id="M-2002", supplier="S-7001"), key="back")
    _, pay = d.waiting(arguments=PAY)
    assert store.approval(pay.approval_id)[0].address_changes == (back.action_id,)


@pytest.mark.parametrize("kind", ["text", "pattern", "destination", "resolved",
                                  "number", "undo", "redo", "malformed", "list"])
def test_missing_word(store, kind):
    from test_returns import reversible_return

    target = {"undo": "take_back", "redo": "sell_tool"}.get(kind, "change_address")
    name = {"text": "payee", "number": "days"}.get(kind, "supplier")

    def change(cap):
        if kind in ("undo", "redo"):
            cap = reversible_return(cap)
        if cap.id != target:
            return cap
        cap = payees(cap)
        arg = SUPPLIER
        if kind == "malformed":
            with pytest.raises(ConfigurationError, match="holds_address"):
                replace(cap, arguments=(*cap.arguments, replace(arg, holds_address="false")))
            arg = replace(arg, holds_address=False)
        if kind == "list":
            arg = replace(arg, type=ArgumentType.STRING_LIST)
        if kind == "text":
            arg = PROSE
        if kind == "number":
            arg = ArgumentSpec("days", ArgumentType.INTEGER, "Days", minimum=1, maximum=30)
        if kind == "resolved":
            arg = replace(arg, resolves="member_in_good_standing")
        options = {}
        if kind == "destination":
            options = dict(bindings=replace(cap.bindings, destination="supplier"),
                           destinations={"S-7001"})
        return replace(cap, arguments=(*cap.arguments, arg), **options)

    with pytest.raises(ConfigurationError) as error:
        Desk(store, change=change)
    assert str(error.value) == (
        f"{target}.{name}: missing party declaration: write names_party=True if it names "
        "a person or company, or names_party=False otherwise"
    )


@pytest.mark.parametrize("name", ["member_id", "tool_id", "flag", "rate", "typo"])
def test_bad_word(store, name):
    def change(cap):
        if cap.id != "lend_tool":
            return cap
        if name in ("member_id", "tool_id"):
            args = tuple(replace(a, names_party=False) if a.name == name else a
                         for a in cap.arguments)
        else:
            arg = {
                "flag": ArgumentSpec(name, ArgumentType.BOOLEAN, "Flag", names_party=True),
                "rate": ArgumentSpec(name, ArgumentType.DECIMAL, "Rate", minimum=0, maximum=5,
                                      names_party=True),
                "typo": replace(SUPPLIER, name=name, names_party=1),
            }[name]
            args = (*cap.arguments, arg)
        return replace(cap, arguments=args)

    with pytest.raises(ConfigurationError) as error:
        Desk(store, change=change)
    why = "bound subject or resource: remove names_party=False"
    if name in ("flag", "rate"):
        why = "cannot hold an id: remove names_party=True"
    if name == "typo":
        why = "invalid names_party: use True, False or None"
    assert str(error.value) == f"capability 'lend_tool': {name!r}: {why}"


def test_proposal(tmp_path):
    path = tmp_path / "vote.db"
    with SqliteStore(path, clock=lambda: NOW) as store:
        d = Desk(store, change=payees)
        _, pay = d.waiting(arguments=dict(REFUND, payee=LEAD.id))
        intent = store.action(pay.action_id).intent
        for field in ("party_arguments", "non_party_arguments"):
            assert replace(intent, **{field: frozenset({"payee"})}).digest != intent.digest

    def later(cap):
        cap = payees(cap)
        if cap.id == "refund_deposit":
            return replace(cap, arguments=(*cap.arguments[:-1], replace(PROSE, names_party=False)))
        return cap

    with SqliteStore(path, clock=lambda: NOW) as store:
        d = Desk(store, change=later)
        with pytest.raises(ContractViolation, match="names this person"):
            d.vote(pay.approval_id, LEAD)


def test_fixed_channel(store):
    def change(cap):
        if cap.id == "refund_deposit":
            return replace(cap, destinations={"phone"})
        return cap

    d = Desk(store, change=change)
    reviewer = person("phone", "lead")
    _, pay = d.waiting()
    with pytest.raises(ContractViolation, match="names this person"):
        d.vote(pay.approval_id, reviewer)
    d.vote(pay.approval_id)
    d.library.before = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown):
        d.resume(pay)
    d.platform.approvals.settle(action_id=pay.action_id, person=reviewer, happened=False,
                                now=d.now, reason="Checked the complete signed ledger")


@pytest.mark.parametrize("original", [False, True])
def test_later_undo(tmp_path, original):
    from test_guard_last_moment import address_book

    def build(cap, *, before):
        if cap.id == "take_back":
            arg = replace(SUPPLIER, names_party=original if before else not original)
            return replace(cap, arguments=(*cap.arguments, arg))
        if cap.id == "refund_deposit":
            return suppliers(cap)
        return cap if before else address_book(cap)

    path = tmp_path / "undo.db"
    with SqliteStore(path, clock=lambda: NOW) as store:
        d = Desk(store, change=lambda c: build(c, before=True))
        run = d.run(OTHER_CLERK, subject="M-2002")
        args = dict(SELL, member_id="M-2002", supplier="S-7001")
        back = run.act("take_back", args, key="back")
        assert not store.action(back.action_id).can_restore_address
        run.end()
    with SqliteStore(path, clock=lambda: NOW) as store:
        d = Desk(store, change=lambda c: build(c, before=False))
        _, pay = d.waiting(arguments=PAY)
        expected = (back.action_id,) if original else ()
        assert store.approval(pay.approval_id)[0].address_changes == expected

"""Actual requests decide which checks, currency and advice apply."""

from dataclasses import replace
from datetime import timedelta

import pytest

from causeway.adapters import dispatch, resume
from causeway.contracts import BreakGlass, FactCondition, Obligation
from causeway.errors import ConfigurationError, PolicyDenied
from causeway.evidence import events
from causeway.policy import Rule, RuleEffect
from causeway.registry import ArgumentSpec, ArgumentType
from causeway.runtime.workflow import RunStatus, WorkflowRunner
from causeway.sdk import Platform
from causeway.stores import SqliteStore
from guard_kit import CLERK, LEND, READ, RULES, WORKLOAD, Desk, MemoryStore, ToolLibrary
from test_guard_run import LENDING
from test_registry_touches import AMOUNT, ID, PAY, money
from test_repeats import Client
from test_second_look import STAFF, lending


def emergency(desk):
    return BreakGlass("flood", CLERK.id, desk.now + timedelta(days=1))


def test_one(store):
    loans = ToolLibrary()
    desk = Desk(store, loans)
    loans.facts["member_in_good_standing"] = False
    run = desk.run(emergency=emergency(desk))
    done = dispatch(run, "lend_tool", LEND, "urgent")
    assert done["status"] == "done"
    assert dispatch(run, "lend_tool", LEND, "urgent")["action_id"] == done["action_id"]
    assert loans.did("lend_tool") == 1
    assert len(desk.queue()) == 1
    item, = store.approvals()
    assert item.after_the_fact
    assert item.packet.waived_facts == ("member_in_good_standing",)
    assert len(desk.events(events.EMERGENCY_REVIEW_OPENED)) == 1


def test_restart(tmp_path):
    loans = ToolLibrary()
    loans.facts["member_in_good_standing"] = False
    with SqliteStore(tmp_path / "desk.db") as store:
        desk = Desk(store, loans)
        done = desk.run(emergency=emergency(desk)).act("lend_tool", LEND, key="u")
    with SqliteStore(tmp_path / "desk.db") as store:
        desk = Desk(store, loans)
        assert desk.run().act("lend_tool", LEND, key="u").action_id == done.action_id
        assert len(desk.queue()) == loans.did("lend_tool") == 1
        store.verify()


@pytest.mark.parametrize("same", [False, True])
def test_private(store, same):
    loans = ToolLibrary()
    hold = Rule("hold", RuleEffect.REQUIRE, capabilities=frozenset({"lend_tool"}),
                facts=RULES[1].facts if same else (FactCondition("address_confirmed"),))
    loans.facts.update(address_confirmed=False, member_in_good_standing=False)
    desk = Desk(store, loans, rules=(hold,))
    run = desk.run(emergency=emergency(desk))
    with pytest.raises(PolicyDenied, match=r"^not_permitted$"):
        run.act("lend_tool", LEND, key="one")
    assert not loans.landed and not desk.queue()


@pytest.mark.parametrize("reason", [
    "sign_in_required", "run_ended", "run_time_over", "stale_code",
    "idempotency_key_conflict",
])
def test_rule(store, reason):
    stop = Rule("private", RuleEffect.DENY, labels=frozenset({"personal"}),
                reason_code=reason, description="Ask the desk.", disclose_reason=True)
    desk = Desk(store, rules=(stop,))
    args = dict(READ, fields=["name"])
    with pytest.raises(PolicyDenied, match=r"^Ask the desk\.$") as refused:
        desk.run().act("read_member", args)
    assert refused.value.reason_code == reason
    client = Client(desk)
    tool = dispatch(desk.run(), "read_member", args, "read")
    for reply in tool, client.call("read_member", args):
        assert reply["status"] == "refused" and reply["code"] == "not_permitted"
        assert reply["next"].startswith("Do not try this again")
    assert client.call("read_member", dict(READ, fields=["tools_out"]))["status"] == "done"


def test_pattern():
    code = ArgumentSpec("unit", ArgumentType.STRING, "Currency", pattern="[a-z]{3}")
    cap = money(arguments=(ID, AMOUNT, code), currencies=frozenset({"eur"}),
                bindings=replace(PAY, fixed_currency=None, currency="unit"))
    args = dict(order_id="O-1", amount="1.00", unit="eur")
    assert cap.normalise(args)["unit"] == "eur"
    assert cap.as_written(args)["unit"] == "EUR"
    assert cap.registered_constraints.currencies == {"EUR"}
    assert replace(cap, version="2").normalise(args)["unit"] == "eur"
    with pytest.raises(ConfigurationError, match="unusable currency"):
        replace(cap, currencies=frozenset({"USD"}))


def duties(key):
    group = frozenset({"phone", "web"})
    read = frozenset({"read_member"})
    personal = frozenset({"personal"})
    stops = tuple(Rule(f"stop-{role}", RuleEffect.DENY, principal_roles=frozenset({role}),
                       capabilities=read, labels=personal) for role in sorted(group))
    demand = Rule("check", RuleEffect.REQUIRE, principal_roles=group,
                  capabilities=read, labels=personal,
                  facts=() if key else (FactCondition("consent"),),
                  obligations=frozenset({Obligation.REQUIRE_IDEMPOTENCY_KEY}) if key
                  else frozenset())
    return *stops, demand


def split_app(rules):
    with MemoryStore() as store:
        spec = Desk(store).platform.spec
    pack, = spec.domain_packs
    return replace(spec, roles=frozenset({"clerk", "lead", "web", "phone"}), custody_role=None,
                   domain_packs=(replace(pack, rules=(*pack.rules, *rules)),))


@pytest.mark.parametrize("key", [False, True])
def test_split(key):
    first, second, ask = duties(key)
    for rules in (first, second, ask), (ask, second, first):
        with Platform.build(split_app(rules)) as desk:
            def run(person):
                return desk.begin(principal=person, workload=WORKLOAD, purpose="lending",
                                  subject="M-1001", capabilities=frozenset({"read_member"}))
            assert run(CLERK).act("read_member", READ).output["tools_out"] == 2
            both = replace(CLERK, roles=CLERK.roles | {"web"})
            with pytest.raises(PolicyDenied):
                run(both).act("read_member", dict(READ, fields=["name"]))
            assert run(both).act("read_member", dict(READ, fields=["tools_out"])).output


@pytest.mark.parametrize("key", [False, True])
def test_live(key):
    first, _, ask = duties(key)
    why = "a read never has an idempotency key" if key else "no provider answers consent"
    with pytest.raises(ConfigurationError, match=why):
        Platform.build(split_app((first, ask)))


def stop_for(reason):
    return Rule("stop", RuleEffect.DENY, capabilities=frozenset({"lend_tool"}),
                reason_code=reason, description="Use the desk.", disclose_reason=True)


def test_workflow(store):
    desk = Desk(store, rules=(stop_for("token_expired"),))
    state = WorkflowRunner(LENDING).start(desk.run(), initial={"case": "A"})
    assert state.status is RunStatus.FAILED and state.error == "not_permitted"


@pytest.mark.parametrize("code", ["run_ended", "process_stopped", "proposal_expired"])
def test_record(tmp_path, code):
    with SqliteStore(tmp_path / "s.db") as store:
        desk = Desk(store, rules=(stop_for(code),))
        run = desk.run()
        result = dispatch(run, "lend_tool", LEND, "first")
        assert result["status"] == "refused" and result["next"].startswith("Do not try")
        assert desk.why(result["action_id"]) == code
    with SqliteStore(tmp_path / "s.db") as store:
        desk = Desk(store, rules=(stop_for(code),))
        joined = desk.run(run_id=run.run_id)
        assert resume(joined, result["action_id"]) == result
        assert not desk.library.landed


def test_plain_reason(store):
    desk = Desk(store, rules=(stop_for("desk_closed"),))
    result = dispatch(desk.run(), "lend_tool", LEND, "first")
    assert store.action(result["action_id"]).reason_code == "desk_closed"


def test_no_review():
    spec = lending(STAFF, None)
    pack, = spec.domain_packs
    stop = Rule("no-return", RuleEffect.DENY, capabilities=frozenset({"take_back"}))
    spec = replace(spec, domain_packs=(replace(pack, rules=(*pack.rules, stop)),))
    with Platform.build(spec):
        pass


def test_many_roles():
    from causeway.policy.reads import reachable
    from causeway.profiles import load_profile
    from test_c4 import capability

    roles = frozenset(f"role-{i}" for i in range(10000))
    grant = replace(RULES[0], principal_roles=roles)
    cap = capability("read_member")
    scheme = load_profile("general").labels
    assert [rule for rule, _ in reachable(cap, [grant], scheme, {}, None)] == [grant]


def test_two_groups():
    from causeway.policy.reads import reachable
    from causeway.profiles import load_profile
    from test_c4 import capability

    first, second, ask = duties(False)
    grant = replace(RULES[0], principal_roles=frozenset({"desk", "mail"}))
    desk = replace(first, id="stop-desk", principal_roles=frozenset({"desk"}))
    mail = replace(first, id="stop-mail", principal_roles=frozenset({"mail"}))
    cap = capability("read_member")
    scheme = load_profile("general").labels
    for stops, possible in (
        ([first, desk], True), ([first, second], False), ([desk, mail], False),
        ([desk, replace(mail, labels=frozenset({"secret"})), second], True),
    ):
        rules = [grant, *stops, ask]
        paths = reachable(cap, rules, scheme, {}, None)
        assert any(rule == ask for rule, _ in paths) is possible

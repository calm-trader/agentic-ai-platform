"""Shared inputs and the boundary between building a result and naming it."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from causeway.errors import ConfigurationError, OutcomeUnknown
from causeway.policy import strict
from store_helpers import NOW, SIGNER, record


def pack(number):
    from causeway.policy.pack import load_pack

    raw = ('{"name":"pack","kind":"guardrail","version":"1","rules":[{"effect":"require",'
           '"id":"check","facts":[{"name":"fresh","max_age_seconds":' + number + '}]}]}')
    return load_pack(strict.parse_json(raw, "pack"))


@pytest.mark.parametrize("number", ["1" * 10000, "1e1000000000000000000000000", "1" + "0" * 15],
                         ids=["digits", "exponent", "duration"])
def test_extreme_policy_numbers(number):
    with pytest.raises(ConfigurationError, match=r"(pack|facts\[0\]).*: .*: (use|write)"):
        pack(number)


def test_ordinary_pack():
    assert pack("8640000000").rules[0].facts[0].max_age == timedelta(days=100000)
    assert strict.parse_json("0.10", "pack").as_tuple() == Decimal("0.10").as_tuple()


def test_strict_choices():
    from causeway import strict as shared

    assert strict.StrictObject is shared.StrictObject
    with pytest.raises(ConfigurationError, match="missing"):
        shared.StrictObject({}, "$").need("on", shared.boolean)
    with pytest.raises(ConfigurationError, match="true or false"):
        shared.StrictObject({"on": None}, "$").get("on", shared.boolean, True)
    assert shared.read(shared.boolean, False, "$") is False
    assert shared.probability(Decimal("1"), "$") == 1
    assert shared.duration(timedelta(0), "$", zero=True) == timedelta(0)
    assert shared.duration(timedelta(1), "$", maximum=timedelta(1)) == timedelta(1)
    assert shared.members(("a",), "$", shared.name, kind=tuple, empty=False) == ("a",)
    assert shared.sync(lambda: None, "check")() is None


@pytest.mark.parametrize("value", [True, -1, 0, Decimal("NaN"), float("inf"), 1.1,
                                   Decimal("1.000000000000000001"), Decimal("1e-400")])
def test_number_bounds(value):
    with pytest.raises(ConfigurationError, match="score"):
        strict.probability(value, "score")


def test_bad_settings():
    from causeway import strict as shared

    class Worker:
        async def __call__(self):
            return True

    for fn in (Worker(), lambda: Worker()()):
        with pytest.raises(ConfigurationError, match="check"):
            shared.sync(fn, "check")()
    for value in (None, True, "1", timedelta(0), timedelta(-1), timedelta(2)):
        with pytest.raises(ConfigurationError, match="age"):
            shared.duration(value, "age", maximum=timedelta(1))
    for group in (["x"], ("a", "A"), (), "abc"):
        with pytest.raises(ConfigurationError, match="names"):
            shared.members(group, "names", lambda v, _: v.lower(), kind=tuple, empty=False)
    for raw in ('"\\ud800"', '{"a":{"b":0,"b":1}}', "[" * 2000):
        with pytest.raises(ConfigurationError, match="pack"):
            strict.parse_json(raw, "pack")
    with pytest.raises(ConfigurationError, match="name"):
        shared.text("\udfff", "name")


def test_owner_keys():
    from causeway.contracts.identity import Identity

    def key(subject):
        return Identity.owner("app", "tenant", "user", subject, "purpose", "scope")

    assert len({key(None), key(""), key("a1"), key("A01"), key("á"), key("á")}) == 6
    assert key(None) != replace(key(None), app="app2")
    assert key(None) != replace(key(None), scope_tag="another")


def test_request_keys():
    from causeway.contracts.identity import Identity
    from causeway.stores import codec

    owner = Identity.owner("app", "t", "user", None, "p", "scope")
    keys = Identity(tag=SIGNER.tag, encode=codec.dumps, owner_for=lambda _: owner,
                    former=lambda cap: ("old",) if cap == "pay" else ())

    def request(run="r", cap="pay", value=Decimal("1"), key="k"):
        return keys.request(run, cap, "p", {"value": value}, key)

    first = request()
    assert first == request(run="next")
    assert first.request_tag != request(value="1").request_tag
    assert first.key_tag != request(key="b").key_tag
    assert request(key=None).key_tag is None
    old = request(cap="old")
    assert first.former_tags["old"] == (old.key_tag, old.request_tag)
    with pytest.raises(TypeError):
        first.former_tags["old"] = (None, "changed")


def test_currency_codes():
    from causeway.contracts.identity import Identity

    assert Identity.currency(" usd ") == "USD"
    assert Identity.currency("jpY") == "JPY"


def test_private_units():
    from causeway.contracts.identity import Identity

    assert Identity.currency("Seat") == "Seat"


def test_bad_switch():
    from guard_kit import ToolLibrary, tool_capabilities

    cap = tool_capabilities(ToolLibrary())[0]
    with pytest.raises(ConfigurationError, match="irreversible"):
        replace(cap, irreversible=0)


def test_evidence_values():
    from causeway.contracts.action import When
    from causeway.contracts.operations import Premise, Quote, Rendered
    from causeway.contracts.policy import BoardAdvice, BoardOutcome
    from causeway.stores import codec

    premise = Premise(source_id="id", revision=0, required=When.UNKNOWN, through=None,
                      rendering_tag="tag")
    quote = Quote(page_tag="page", version="1", text_tag="tag", before=NOW)
    seen = replace(record(), permitted=frozenset(), given_ref=0, lookup_required=True)
    advice = BoardAdvice(outcome=BoardOutcome.REVIEW, concern=1, confidence=0,
                         disagreement=0.5, case_id="case")
    for value in (seen, advice, Rendered(text="line", premise=quote), premise):
        assert codec.loads(codec.dumps(value), type(value)) == value
    assert seen.released is None and replace(seen, released=frozenset()) != seen
    with pytest.raises(ConfigurationError, match="revision"):
        replace(premise, revision=True)
    with pytest.raises(ConfigurationError, match="confidence"):
        replace(advice, confidence=True)


def test_recorded_states():
    from causeway.contracts.action import ExecutionReceipt
    from causeway.contracts.store import ActionRecord
    from causeway.stores import MemoryStore
    from guard_kit import LEAD, Desk, raising

    with MemoryStore() as store:
        desk = Desk(store)
        _, pause = desk.approved()
        item = store.action(pause.action_id)
        i = item.intent
        assert not desk.library.landed
        with store._transaction() as db:
            row = db.execute("SELECT action_id FROM nonces WHERE nonce=?",
                             (item.delegation.body.nonce,)).fetchone()
        assert row[0] == i.action_id
        assert store.action_by_key(tenant=i.tenant, principal_id=i.principal_id,
                                   capability=i.capability, key=i.idempotency_key) == item
        desk.library.after = raising(TimeoutError())
        with pytest.raises(OutcomeUnknown):
            desk.resume(pause)
        desk.platform.approvals.settle(action_id=i.action_id, person=LEAD, happened=True,
                                       reason="I checked the record", now=desk.now)
        settled = store.action(i.action_id)
        assert settled.landed_unverified and settled.receipt.verified is None
        assert "pending" in ActionRecord.landed_unverified.__doc__
        assert "reconcile" in ExecutionReceipt.__doc__


def test_batch_and_waiver():
    from causeway.contracts import BreakGlass, Noul, judgment
    from causeway.evidence import events
    from causeway.stores import MemoryStore
    from guard_kit import CLERK, LEND, READ, Desk

    with MemoryStore() as store:
        desk = Desk(store)
        run = desk.run(emergency=BreakGlass("storm", CLERK.id, desk.now + timedelta(days=1)))
        run.act("read_member", READ)
        assert not desk.events(events.EMERGENCY_REVIEW_OPENED)
        run.act("lend_tool", LEND, key="loan")
        assert len(desk.events(events.EMERGENCY_REVIEW_OPENED)) == 1
        small, large = (desk.judge.ask("x", {str(i): Noul("True?") for i in range(n)})
                        for n in (1, 20))
        assert small.usage.output_tokens < large.usage.output_tokens
        assert "waived" in BreakGlass.__doc__
        assert "calibrated probability" not in judgment.__doc__
        assert "parallel in one call" not in judgment.__doc__


def write(path):
    path.write_text("complete")


def bundle(path):
    path.mkdir()
    (path / "sub").mkdir()
    write(path / "sub" / "é")


def test_publish_complete(tmp_path):
    from causeway.publish import publish

    target = tmp_path / "é"
    assert publish(target, write, kind="file") == target
    assert target.read_text() == "complete"
    folder = publish(tmp_path / "out", bundle, kind="directory")
    assert (folder / "sub" / "é").read_text() == "complete"
    assert set(tmp_path.iterdir()) == {target, folder}


def test_competing_file(tmp_path):
    from causeway.publish import publish

    target = tmp_path / "out"

    def race(path):
        write(path)
        target.write_text("first")

    with pytest.raises(FileExistsError):
        publish(target, race, kind="file")
    assert target.read_text() == "first"
    assert list(tmp_path.iterdir()) == [target]


def test_competing_directory(tmp_path):
    from causeway.publish import publish

    target = tmp_path / "out"

    def race(path):
        bundle(path)
        target.mkdir()

    with pytest.raises(FileExistsError):
        publish(target, race, kind="directory")
    assert not list(target.iterdir())


def test_fixture_update(tmp_path):
    from causeway.publish import publish

    target = tmp_path / "out"
    target.write_text("prior")
    publish(target, write, kind="file", replace_owned=True)
    assert target.read_text() == "complete"

    def race(path):
        write(path)
        target.rename(tmp_path / "old")
        target.write_text("other")

    with pytest.raises(FileExistsError):
        publish(target, race, kind="file", replace_owned=True)
    assert target.read_text() == "other"


def test_bad_build(tmp_path):
    from causeway.publish import publish

    target = tmp_path / "out"
    for build in (lambda _: None, lambda p: p.mkdir(), lambda p: p.symlink_to(target)):
        with pytest.raises(OSError):
            publish(target, build, kind="file")
        assert not list(tmp_path.iterdir())


def test_build_failure(tmp_path):
    from causeway.publish import publish

    target = tmp_path / "out"
    target.write_text("prior")

    def stop(path):
        write(path)
        assert target.read_text() == "prior"
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        publish(target, stop, kind="file", replace_owned=True)
    assert target.read_text() == "prior"
    assert list(tmp_path.iterdir()) == [target]


def test_sync_failure(tmp_path, monkeypatch):
    import os
    import stat

    from causeway.publish import publish

    def fail(fd):
        if stat.S_ISREG(os.fstat(fd).st_mode):
            raise PermissionError

    monkeypatch.setattr(os, "fsync", fail)
    target = tmp_path / "out"
    with pytest.raises(PermissionError):
        publish(target, bundle, kind="directory")
    assert not list(tmp_path.iterdir())


def test_signed_inputs_are_immutable():
    signed = record().delegation
    body = signed.body
    with pytest.raises(ConfigurationError, match=r"currencies:.*frozenset"):
        replace(body.constraints, currencies={"USD"})
    with pytest.raises(ConfigurationError, match=r"capabilities:.*frozenset"):
        replace(body, capabilities={"pay"})
    for name in ("roles", "entitlements"):
        with pytest.raises(ConfigurationError, match=name):
            replace(body, principal=replace(body.principal, **{name: set()}))


def test_exact_tags():
    from causeway.contracts.identity import Identity, RequestKey

    for pair in ("ab", (1, "a"), ("key", [])):
        with pytest.raises(ConfigurationError, match="former"):
            RequestKey(key_tag=None, written_tag="a", request_tag="b", former_tags={"c": pair})
    assert Identity.currency("u\u017fd") == "u\u017fd"


def test_collection_errors():
    from causeway import strict as shared

    with pytest.raises(ConfigurationError, match="group"):
        shared.members(({},), "group", lambda v, _: v, kind=tuple, empty=True)
    with pytest.raises(ConfigurationError, match="open_low"):
        shared.finite(0.5, "score", low=0, high=1, open_low="false")
    with pytest.raises(ConfigurationError, match="zero"):
        shared.duration(timedelta(0), "age", zero="false")


def test_direct_number_errors():
    for parser in (strict.boolean, strict.integer(1)):
        with pytest.raises(ConfigurationError, match="value"):
            parser(-(10**6000), "value")


def test_unregistered_caller():
    from causeway.canonical import CanonicalEncodingError
    from causeway.contracts.delegation import SignedDelegation
    from causeway.stores import codec

    class Other(SignedDelegation):
        pass

    signed = record().delegation
    caller = Other(signed.body, signed.signature, signed.key_id, signed.algorithm)
    with pytest.raises(CanonicalEncodingError, match="not a contract type"):
        codec.dumps(replace(record(), delegation=caller))


def test_manifest_snapshot():
    from causeway.evidence import events
    from causeway.profiles import RetentionRule
    from causeway.stores import MemoryStore, codec
    from guard_kit import Desk

    with MemoryStore() as store:
        desk = Desk(store)
        spec = desk.platform.spec
        assert spec.overlap == timedelta(0)
        with pytest.raises(ConfigurationError, match="overlap"):
            replace(spec, overlap=timedelta(days=8))
        with pytest.raises(ConfigurationError, match="tenants"):
            replace(spec, tenants=None)
        with pytest.raises(ConfigurationError, match="days"):
            RetentionRule("desk", "Desk", True, "records")
        start, = desk.events(events.PLATFORM_STARTED)
        saved = codec.dumps(start)
        assert start.payload["capability_ids"] and start.payload["default_retention"]
        start.payload.clear()
        assert codec.dumps(desk.events(events.PLATFORM_STARTED)[0]) == saved


def test_effective_fields():
    from causeway.contracts.facts import FactCondition
    from causeway.contracts.policy import Effective, Obligation
    from causeway.stores import codec

    result = Effective(fields=frozenset(), conditions=(FactCondition("fresh", timedelta(1)),),
                       waived=frozenset(), obligations=frozenset({Obligation.RETAIN_AS_RECORD}),
                       retention_class="keep")
    assert codec.loads(codec.dumps(result), Effective) == result
    with pytest.raises(ConfigurationError, match="fields"):
        replace(result, fields=None)

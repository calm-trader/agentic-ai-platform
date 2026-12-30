"""Every listed reader either returns plain data or refuses before a write."""

import ast
import math
import unittest
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from enum import IntEnum, StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from causeway import strict
from causeway.adapters.mcp import _decode
from causeway.adapters.session import _principal
from causeway.canonical import digest
from causeway.contracts.action import ActionIntent
from causeway.contracts.facts import Fact
from causeway.contracts.human import ApprovalRequirement
from causeway.contracts.identity import check_principal, party_key, person_key
from causeway.contracts.judgment import Choice, ChoiceAnswer, JudgmentResult, Usage
from causeway.contracts.limits import Limit, LimitScope
from causeway.errors import CausewayError
from causeway.gateway.facts import FactDirectory
from causeway.gateway.model_budget import ModelBudgets
from causeway.gateway.transaction_guard import TransactionGuard
from causeway.judgment.validation import ask, checked_usage, read_reply, validate_answers
from causeway.registry.capability import ArgumentSpec, ArgumentType, CapabilityResult
from causeway.runtime.budgets import RunBudget
from causeway.runtime.workflow import Case
from causeway.sdk.app import Daily
from causeway.sdk.platform import _People
from causeway.stores import MemoryStore, SqliteStore, codec
from guard_kit import CLERK, NOW, REFUND, WORKLOAD, Desk, person

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "docs/how-it-works/doors.md"


def rows():
    for line in PAGE.read_text().splitlines():
        if line.startswith("| ") and not line.startswith("| Door "):
            door, function, kinds, old, readers = map(str.strip, line.strip("|").split("|"))
            assert all((door, function, kinds, old, readers))
            yield door, function, readers.split()


class Word(StrEnum):
    READY = "ready"


class Count(IntEnum):
    THREE = 3


def awkward():
    deep = []
    for _ in range(2000):
        deep = [deep]
    return (
        Word.READY, Count.THREE, True, 1.25, math.nan, math.inf, Decimal("NaN"),
        Decimal("Infinity"), Decimal("-0.00"), "-0", "1e3", "9" * 40, 10**39, None,
        "", "   ", "e\u0301", "ab\u200b", "\ud800", NOW.replace(tzinfo=None),
        NOW.astimezone(timezone(timedelta(hours=5, minutes=30))), {5: "private"},
        '{"private":1,"private":2}', "x" * 100_000, deep,
    )


def test_ids():
    for bad in ("", "a\tb", "a\x7fb", "a  b", "a\u2010b", "a\u2011b", "a\u2019b",
                "a\u034fb", "a\u00a0b", "e\u0301", "\u200b", "\ud800", " end", "end "):
        try:
            check_principal(replace(CLERK, id=bad))
        except CausewayError as exc:
            assert "permanent id" in str(exc) and (not bad or bad not in str(exc))
        else:
            raise AssertionError(ascii(bad))
    assert len({person_key(c) for c in ("I", "i", "\u0131", "\u0130", "i\u0307")}) == 1
    assert person_key("a") != person_key("\u0430")
    assert person_key("lead-07") != person_key("lead-7")
    with unittest.TestCase().assertRaisesRegex(CausewayError, "use 'desk-one'"):
        replace(WORKLOAD, service="desk\u2010one")
    for memory in (True, False):
        with TemporaryDirectory() as folder, (
            MemoryStore() if memory else SqliteStore(Path(folder) / "test.db")
        ) as store:
            desk = Desk(store)
            _, wait = desk.waiting(run=desk.run(person("lead-\u0131nci", "clerk")))
            with unittest.TestCase().assertRaisesRegex(CausewayError, "cannot decide"):
                desk.vote(wait.approval_id, person("LEAD-INCI", "lead"))
            assert not desk.library.landed


def test_comparisons():
    for key in (person_key, party_key):
        for value in awkward():
            if isinstance(value, str):
                assert type(key(value)) is str
        for typed, plain in (
            ("  O\u2019Neil\r\n  Park ", "o'neil park"), ("a\u2212b", "A-B"), ("a\u2011b", "a-b"),
            ("a\u00a0b", "a b"), ("E\u0301", "é"), ("a\u200bb", "ab"),
            ("İ", "\u0131"), ("\ud800", ""), ("a\tb", "a b"), ("a\x7fb", "ab"),
        ):
            assert key(typed) == key(plain), (key, ascii(typed))
    assert party_key("A\u2013007") == party_key("a-7")
    assert person_key("A\u2013007") != person_key("a-7")


def test_neighbours():
    for name in ("desk@example.org", r"DOMAIN\desk", "6d3d39dd-1808-419b-aa50-4c3358584729",
                 "CN=Desk One,OU=Ops,DC=example,DC=org", "Desk One", "حساب", "帳戶", "δοκιμή",
                 "खाता", "İşlem", "O'Neil-7"):
        check_principal(replace(CLERK, id=name))
        assert strict.identifier(name, "id") == name
    for unit, number in (("JPY", "120.00"), ("EUR", "1.2300"), ("KWD", "0.0070")):
        assert strict.amount(Decimal(number), "fee", unit) == Decimal(number)
    for code in ("DE89370400440532013000", "E11.9", "S52.521A"):
        assert strict.name(code, "code") == code
    assert Case("claim", "number", "CL-####").number({"number": "CL-0123"}, "run") == "CL-0123"
    assert strict.parse_json('{"一":"two"}', "field") == {"一": "two"}
    assert strict.day(strict.parse_json('"2024-02-29"', "day"), "day") == date(2024, 2, 29)
    assert strict.moment("2024-02-29T05:30:00+05:30", "time") == datetime(2024, 2, 29, tzinfo=UTC)
    assert strict.amount(strict.parse_json("1e3", "money"), "money") == 1000


def test_refusals():
    for read, bad in (
        (strict.text, None), (strict.whole, True), (strict.decimal, 1.25), (strict.share, True),
        (strict.moment, NOW.replace(tzinfo=None)), (strict.mapping, {3: "secret"}),
        (strict.parse_json, '{"secret":1,"secret":2}'), (strict.name, "secret key"),
        (strict.parse_json, r'{"outer":[{"\ud800":1}]}'),
        (strict.output, {"outer": [[float("inf")]]}),
    ):
        with unittest.TestCase().assertRaises(CausewayError) as refused:
            read(bad, "field")
        assert str(refused.exception).startswith("field: ")
        assert "secret" not in str(refused.exception)
    for unit, bad in (("JPY", "1.01"), ("EUR", "1.001"), ("KWD", "1.0001")):
        with unittest.TestCase().assertRaises(CausewayError):
            strict.amount(bad, "fee", unit)


def neighbours():
    wire = {"model": "served", "answers": {"q": {
        "type": "choice", "choice": "ready", "probabilities": {"ready": 1, "wait": 0},
        "confidence": 1,
    }}}
    return (wire, CapabilityResult({"item": "ready"}), "ready", 3, False, 0.25,
            "2024-02-29", "2024-02-29T03:00:00+03:00", NOW,
            timedelta(minutes=30), "D-7", {"item": Word.READY}, '{"item":"ready"}',
            digest("packet"), "DE89370400440532013000", "E11.9", "0.0070")


def probes(desk):
    """Exercise the contract at the door as well as the readers in its row."""
    cap = desk.platform.registry.get("refund_deposit")
    run = desk.run()
    body = run.delegation.body
    people = _People(SimpleNamespace(verify=lambda token, now: replace(CLERK, id=token)), True)
    questions = {"q": Choice("Choose", {"ready": None, "wait": None})}

    def typed(word):
        return JudgmentResult("served", {"q": ChoiceAnswer(word, {"ready": 1, "wait": 0}, 1)})

    def who(word):
        principal = replace(CLERK, id=word)
        check_principal(principal)
        return principal.id

    intent = ActionIntent("a", "r", "t", "tool", "v", {}, "purpose", "clerk", "salt")

    def fact(value):
        def fetch(request):
            return Fact(request.name, True, "record", "R-1", value, request.digest)
        directory = FactDirectory([SimpleNamespace(names={"open"}, fetch=fetch)])
        found = {}
        directory._fetch("open", intent, frozenset(), NOW, found, optional=False)
        return found["open"].observed_at

    def lookup(value):
        result = TransactionGuard._ask_reconciler(
            SimpleNamespace(reconciler=lambda *_: value), intent
        )
        return result.output if isinstance(result, CapabilityResult) else result

    def session(value):
        return _principal({"id": "clerk", "tenant": "desk", "roles": [],
                           "auth_strength": "step_up", "authenticated_at": value},
                          "session").authenticated_at

    def preview(value):
        attempt = SimpleNamespace(cap=SimpleNamespace(compiled=False, preview=lambda _: value),
                                  act=intent)
        return TransactionGuard._preview(SimpleNamespace(_releases=lambda _: None), attempt)

    return {
        "Application": lambda x: replace(desk.platform.spec, version=x).version,
        "Run budget": lambda x: RunBudget(max_subagents=x).max_subagents,
        "Action limits": lambda x: Limit(LimitScope.PRINCIPAL, timedelta(days=1),
                                         max_count=x).max_count,
        "Daily limits": lambda x: ModelBudgets(desk.store, Daily(runs=x), lambda: NOW)._daily.runs,
        "Session file": session,
        "Fact source": fact,
        "Lookup": lookup,
        "Sign-in": lambda x: people.sign_in(x, NOW).id,
        "Person": who,
        "Workload": lambda x: replace(WORKLOAD, version=x).version,
        "Delegation": lambda x: replace(body, audience=x).audience,
        "Case": lambda x: Case("claim", "id", "D-#+").number({"id": x}, "run"),
        "Approval settings": lambda x: ApprovalRequirement("desk", frozenset(), quorum=x).quorum,
        "Arguments": lambda x: ArgumentSpec("units", ArgumentType.INTEGER, "Units").normalise(x),
        "Payment": lambda x: cap.normalise(dict(REFUND, amount=x))["amount"],
        "Fact": lambda x: Fact("open", x, "register", "R-1", NOW, digest("q")).holds,
        "Result": lambda x: CapabilityResult(tenant=x).tenant,
        "Preview": preview,
        "Usage": lambda x: checked_usage(Usage(x, 1)).input_tokens,
        "Typed judge": lambda x: validate_answers(questions, typed(x)).choice("q").choice,
        "Wire judge": lambda x: read_reply(x, questions).model,
        "Independent judge": lambda x: ask(SimpleNamespace(ask=lambda *_: typed(x)),
                                           {}, questions).choice("q").choice,
        "Stored row": lambda x: codec.loads(x, dict),
        "MCP": _decode,
    }


def plain(value):
    if isinstance(value, dict):
        assert type(value) is dict and all(type(k) is str for k in value)
        for item in value.values():
            plain(item)
    elif isinstance(value, list):
        for item in value:
            plain(item)
    else:
        assert type(value) in (int, str, bool, Decimal, float, datetime, timedelta, date,
                                type(None))
        if isinstance(value, datetime):
            assert value.tzinfo is UTC


def test_doors():
    samples = awkward() + neighbours()
    for memory in (True, False):
        with TemporaryDirectory() as folder, (
            MemoryStore() if memory else SqliteStore(Path(folder) / "test.db")
        ) as store:
            desk = Desk(store)
            calls = probes(desk)
            before = store.head()
            with store._reading() as db:
                db.execute("SAVEPOINT round_trip")
                for door, _, readers in rows():
                    checks = []
                    for name in readers:
                        reader = {
                            "integer": strict.integer(1),
                            "record": lambda v, p: strict.record(v, CapabilityResult, p).output,
                            "minor_units": lambda v, p: strict.amount(v, p, "EUR"),
                            "choice": lambda v, p: strict.choice(v, p, ("ready", "wait")),
                        }.get(name, getattr(strict, name))
                        checks.append(lambda v, read=reader, path=door: read(v, path))
                    if door in calls:
                        checks.append(calls.pop(door))
                    for check in checks:
                        accepted = False
                        for index, value in enumerate(samples):
                            changes = db.total_changes
                            try:
                                result = check(value)
                            except CausewayError as exc:
                                words = str(exc)
                                assert words.count(":") >= 2 and "private" not in words, (
                                    door, index, words
                                )
                                assert db.total_changes == changes, (door, index)
                            else:
                                assert db.total_changes == changes, (door, index)
                                plain(result)
                                accepted = True
                                store._set(db, "sample", codec.dumps(result))
                                saved = store._setting(db, "sample")
                                assert codec.loads(saved, type(result)) == result
                        assert accepted, (door, "no honest neighbour accepted")
                db.execute("ROLLBACK TO round_trip")
                assert store._setting(db, "sample") is None
            assert not calls and store.head() == before and not desk.library.landed


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(unittest.FunctionTestCase(fn) for fn in (
        test_ids, test_comparisons, test_neighbours, test_refusals, test_doors, test_table,
    ))


def functions(tree, owner=""):
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            yield from functions(node, node.name + ".")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield owner + node.name, node


PROTOCOLS = {
    "Handler": "", "Verifier": "", "Reconciler": "", "FactProvider": "fetch",
    "SystemOne": "ask", "SignInVerifier": "verify", "ModelClient": "complete",
}


def external(node):
    """Collect protocol calls, including a parameter with an unfamiliar name."""
    names = {"self._judge.ask"}
    for arg in (*node.args.args, *node.args.kwonlyargs, *node.args.posonlyargs):
        if not arg.annotation:
            continue
        for part in ast.walk(arg.annotation):
            kind = getattr(part, "id", getattr(part, "attr", None))
            if kind in PROTOCOLS:
                method = PROTOCOLS[kind]
                names.add(arg.arg + ("." + method if method else ""))
    for call in ast.walk(node):
        if not isinstance(call, ast.Call):
            continue
        name = ast.unparse(call.func)
        token = name == "self._verifier.verify" and {k.arg for k in call.keywords} == {"now"}
        callback = name != "step.handler" and name.endswith(
            (".handler", ".verifier", ".reconciler", ".fetch", ".preview")
        )
        if name in names or token or callback:
            yield call


# Inspect the named function and the specific delegates which do its reading.
# Names in comments, error strings and local assignments cannot satisfy a row.
DELEGATES = {
    "check_id": "contracts.identity:check_id",
    "check_reader": "contracts.identity:check_reader",
    "check_principal": "contracts.identity:check_principal",
    "validate_answers": "judgment.validation:validate_answers",
    "_distribution": "judgment.validation:_distribution",
    "known_usage": "judgment.validation:known_usage",
    "_count": "judgment.validation:_count",
    "_decode": "stores.codec:_decode",
}


def reached(sources, key, seen):
    if key in seen:
        return set()
    seen.add(key)
    words = set()
    for node in ast.walk(sources[key]):
        if isinstance(node, ast.Attribute) and ast.unparse(node.value) == "strict":
            words.add(node.attr)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id in DELEGATES:
                words.update(reached(sources, DELEGATES[node.id], seen))
            elif key.startswith(("strict:", "stores.codec:")):
                words.add(node.id)
    return words


def consumed(node, call):
    """A raw callback answer must feed a reader before a contract takes it."""
    parents = {child: n for n in ast.walk(node) for child in ast.iter_child_nodes(n)}
    parent = parents[call]
    if isinstance(parent, ast.Call):
        return ast.unparse(parent.func) == "validate_answers"
    if not isinstance(parent, ast.Assign) or not isinstance(parent.targets[0], ast.Name):
        return False
    name = parent.targets[0].id
    for use in sorted((n for n in ast.walk(node) if isinstance(n, ast.Name) and
                       n.id == name and n.lineno > call.lineno and isinstance(n.ctx, ast.Load)),
                      key=lambda n: (n.lineno, n.col_offset)):
        expr = parents[use]
        if isinstance(expr, ast.Call) and ast.unparse(expr.func) == "isinstance":
            continue
        if isinstance(expr, ast.Compare):
            continue
        if isinstance(expr, ast.Attribute):
            expr = parents[expr]
        if isinstance(expr, ast.Call):
            reader = ast.unparse(expr.func)
            return reader.startswith("strict.") or reader in {"check_reader", "checked_usage"}
        return False
    return False


def test_table():
    listed = {function: readers for _, function, readers in rows()}
    assert len(listed) == len(list(rows())) > 0
    sources = {}
    root = ROOT / "src/causeway"
    for path in root.rglob("*.py"):
        if "conformance" in path.parts:
            continue
        module = ".".join(path.relative_to(root).with_suffix("").parts)
        for name, node in functions(ast.parse(path.read_text())):
            key = f"{module}:{name}"
            sources[key] = node
            for call in external(node):
                assert key in listed, (key, call.lineno, "add this door to the table")
                assert consumed(node, call), (key, call.lineno, "read the answer first")
    for function, readers in listed.items():
        found = reached(sources, function, set())
        assert set(readers) <= found, (function, set(readers) - found)
    for protocol, method in PROTOCOLS.items():
        invoke = "other" + ("." + method if method else "")
        probe = f"def new(other: {protocol}): return {invoke}()"
        source = ast.parse(probe).body[0]
        call, = external(source)
        assert not consumed(source, call), protocol

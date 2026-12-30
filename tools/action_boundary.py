"""Check migrated records in src using the expression types from the project's mypy."""
import ast
import re
from collections import defaultdict
from pathlib import Path

from mypy.build import BuildSource, build
from mypy.options import Options
from mypy.server.subexpr import get_subexpressions
from mypy.types import CallableType, Instance, LiteralType, TupleType, UnionType, get_proper_type

OWNERS = {kind: f"causeway.life.{kind}" for kind in (
    "action", "approval", "run", "model", "release", "signin", "custody")}
ENUMS = {"causeway.life.run.RunStatus", "causeway.life.approval.Standing",
         "causeway.life.action.ActionStatus", "causeway.contracts.action.ResultClass"}
STORES = {"causeway.contracts.store.Store", "causeway.stores._sql.SqlStore"}
FIELDS = {
    "causeway.life.custody.Answer": "state",
    "causeway.sdk.report.ReportLine": "status",
    "causeway.sdk.speech.Said": "status sent verified undone",
    "causeway.life.model.ModelUse": ("pending open_calls calls tokens "
                                     "unmeasured_calls refused_calls refusal_noted"),
    "causeway.life.release.Release": "rules known",
    "causeway.life.run.RunState": "status",
    "causeway.evidence.replay.RunReconstruction": "status",
    "causeway.life.approval.Count": "standing votes",
    "causeway.life.approval.Tally": "standing deciders expired_yes",
    "causeway.contracts.human.ApprovalItem": "after_the_fact expires_at",
    "causeway.contracts.human.Vote": "outcome expires_at decided_at stands bars live_yes",
    "causeway.life.action.Verdict": "verified unchecked",
    "causeway.gateway.transaction_guard.Attempt": "verified unchecked",
    "causeway.contracts.store.ActionRecord":
        "status facts delivery checking settled_by_person settlers lookup_abandoned redacted "
        "receipt pending_fields reason_code verification_pending landed_unverified "
        "accepted_by_person unanswered_delivery",
    "causeway.life.action.State":
        "phase status delivery check reported disputed absent claimed abandoned settled erased "
        "yes_seen",
    "causeway.contracts.store.ActionSummary": "status verification_pending",
    "causeway.contracts.action.ExecutionReceipt": "result_class verified",
}
SQL = re.compile(
    r"\b(?:from|update|join|on|into)\s+actions\b.*?\b(?:status|redacted|verification_pending)"
    r"\s*(?:[=<>!]|(?:not )?in\b|is\b)", re.I | re.S,
)


def names(raw):
    t = get_proper_type(raw)
    if isinstance(t, LiteralType):
        return names(t.fallback)
    if isinstance(t, TupleType):
        return names(t.partial_fallback) | set().union(*(names(i) for i in t.items))
    if isinstance(t, UnionType):
        return set().union(*(names(i) for i in t.items))
    return {t.type.fullname} if isinstance(t, Instance) else set()


def single_state(node):
    """Refuse predicates which only test a record or label against one state."""
    body = [s for s in node.body if not (isinstance(s, ast.Expr)
            and isinstance(s.value, ast.Constant))]
    if len(body) != 1 or not isinstance(body[0], ast.Return):
        return False
    expr = body[0].value
    if isinstance(expr, ast.BoolOp) and isinstance(expr.op, ast.And):
        # A nullable record guard does not make this a second question.
        rest = [v for v in expr.values if not (
            isinstance(v, ast.Compare) and len(v.ops) == 1 and isinstance(v.ops[0], ast.IsNot)
            and isinstance(v.comparators[0], ast.Constant) and v.comparators[0].value is None
        )]
        if len(rest) == 1:
            expr = rest[0]
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
        expr = expr.operand
    if not isinstance(expr, ast.Compare) or len(expr.ops) != 1:
        return False
    if isinstance(expr.ops[0], ast.In | ast.NotIn):
        choices = expr.comparators[0]
        if not isinstance(choices, ast.Tuple | ast.Set | ast.List) or len(choices.elts) != 1:
            return False
    return any(isinstance(n, ast.Attribute) and (n.attr in ("status", "result_class", "phase")
               or ast.unparse(n.value) in ("S", "ActionStatus", "ResultClass"))
               for n in ast.walk(expr)) or any(
        arg.annotation and ast.unparse(arg.annotation) in ("S", "ActionStatus", "ResultClass")
        for arg in node.args.args
    )


def allowed_import(node):
    if not isinstance(node, ast.Import | ast.ImportFrom):
        return True
    pure = {"__future__", "collections.abc", "dataclasses", "datetime", "enum", "typing"}
    if isinstance(node, ast.Import):
        return all(n.name in pure for n in node.names)
    if node.level == 1:
        return not node.module and all(a.name in {"Row", "checked"} for a in node.names)
    mod = node.module or ""
    if node.level == 2:
        return mod == "errors" or (mod.startswith("contracts.") and not any(
            a.name in {"Store", "*"} for a in node.names
        ))
    return not node.level and mod in pure


def owner_checks(tree):
    hits = set()
    for node in ast.walk(tree):
        if not allowed_import(node):
            hits.add(node.lineno)
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if single_state(node):
            hits.add(node.lineno)
    return hits


def usage(root=Path("src/causeway")):
    """Count references too, so passing a predicate to map cannot hide a question."""
    owner = root / "life/action.py"
    functions = {n.name: n for n in ast.parse(owner.read_text()).body
                 if isinstance(n, ast.FunctionDef)}
    uses = defaultdict(list)
    for path in root.rglob("*.py"):
        if path == owner:
            continue
        tree = ast.parse(path.read_text())
        aliases, direct = set(), {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                for alias in node.names:
                    if node.module.endswith("life") and alias.name == "action":
                        aliases.add(alias.asname or alias.name)
                    if node.module.endswith("life.action"):
                        direct[alias.asname or alias.name] = alias.name
            elif isinstance(node, ast.Import):
                aliases.update(a.asname or a.name for a in node.names
                               if a.name.endswith("life.action"))
        for node in ast.walk(tree):
            name = None
            if isinstance(node, ast.Attribute) and ast.unparse(node.value) in aliases:
                name = node.attr
            elif isinstance(node, ast.Name):
                name = direct.get(node.id)
            if name in functions:
                uses[name].append(f"{path.relative_to(root)}:{node.lineno}")
    questions = {name: calls for name, calls in uses.items()
                 if isinstance(functions[name].returns, ast.Name)
                 and functions[name].returns.id == "bool"}
    if not uses:
        raise RuntimeError("action: no callers found: check the source directory")
    return uses, questions


def counts():
    uses, questions = usage()
    print(f"action: {len(uses)} functions called from outside, "
          f"{sum(map(len, questions.values()))} yes/no calls")
    return questions


EVENTS = {"DISCLOSURE_RECORDED", "PLATFORM_STARTED", "APPROVAL_REQUESTED",
          "SETTLEMENT", "REPLY_OBSERVED"}
REFLECTION = {"builtins.getattr", "builtins.hasattr", "builtins.setattr", "builtins.delattr",
              "builtins.vars", "dataclasses.asdict", "dataclasses.astuple"}
API = {"causeway.contracts.store": {"actions", "overview", "make_receipt"},
       "causeway.gateway.transaction_guard": {"actions_of"},
       "causeway.stores._sql": {"actions", "overview", "_selection"}}


def advice_writes(tree: ast.AST) -> set[int]:
    def field(node: ast.AST | None) -> bool:
        return isinstance(node, ast.Constant) and node.value == "next"

    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
            if field(node.slice):
                found.add(node.lineno)
        elif (
            (isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Attribute) and t.attr == "next_step" for t in node.targets))
            or (isinstance(node, ast.Dict) and any(map(field, node.keys)))
            or (isinstance(node, ast.keyword) and node.arg == "next")
            or (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("setdefault", "__setitem__") and node.args
                and field(node.args[0]))
            or (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and re.search(r"(?:^|[.!?] |, )(?:please )?(repeat|retry|submit|ask again|"
                              r"try again)\b.{0,80}\b(new|another|same) (key|part)\b"
                              r"|ask a person to settle|settle the earlier action"
                              r"|sign in again, then resume|do not call the tool again",
                              node.value, re.I))
        ):
            found.add(node.lineno)
    return found


def scan(module, source, result):
    owner = module in OWNERS.values()
    tree = ast.parse(source)
    hits = set() if module == OWNERS["action"] else advice_writes(tree)
    # The conformance kit is an outside reader. The codec preserves the public wire form.
    if module.startswith("causeway.conformance") or module == "causeway.stores.codec":
        return hits

    def span(n):
        return n.lineno, n.col_offset, n.end_lineno, n.end_col_offset

    types, calls, symbols = defaultdict(set), {}, {}
    snapshots = set()
    for x in get_subexpressions(result.graph[module].tree):
        if x not in result.types:
            continue
        key = x.line, x.column, x.end_line, x.end_column
        t = get_proper_type(result.types[x])
        types[key].update(names(t))
        if (isinstance(t, TupleType) and len(t.items) == 3
                and "causeway.contracts.human.ApprovalItem" in names(t.items[0])):
            snapshots.add(key)
        target = getattr(x, "fullname", "") or getattr(getattr(t, "definition", None),
                                                       "fullname", "")
        if target:
            symbols[key] = target
        if isinstance(t, CallableType):
            calls[key] = (t.is_type_obj(), t.arg_names)

    def bound(n, field):
        return any(field in FIELDS[t].split() for t in types[span(n)] & FIELDS.keys())

    nodes = list(ast.walk(tree))
    if owner:
        hits.update(owner_checks(tree))
    drafts, permitted = set(), set()
    if owner:
        # Owning one life never grants access to the other one.
        for node in nodes:
            if not isinstance(node, ast.Attribute) or not bound(node.value, node.attr):
                continue
            for cls in types[span(node.value)] & FIELDS.keys():
                kind = next((k for k, owner in OWNERS.items() if cls.startswith(owner + ".")), None)
                if not kind:
                    kind = ("approval" if cls.startswith("causeway.contracts.human.") else
                            "run" if cls.startswith("causeway.evidence.replay.") else "action")
                if OWNERS[kind] != module:
                    hits.add(node.lineno)
        return hits
    labels = {"ActionStatus", "ResultClass", "Standing", "RunStatus"}
    labels.update(a.asname for n in nodes if isinstance(n, ast.ImportFrom)
                  for a in n.names if a.asname and a.name in labels)
    for fn in nodes:
        if isinstance(fn, ast.Call):
            name = getattr(fn.func, "attr", getattr(fn.func, "id", ""))
            if name in {"_event", "EventDraft"}:
                drafts.update(fn.args[1:2])
                drafts.update(k.value for k in fn.keywords if k.arg == "event_type")
        if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if module == "causeway.contracts.human" and fn.name in {"signed_body", "__post_init__"}:
            permitted.update(n for n in ast.walk(fn) if isinstance(n, ast.Attribute)
                             and ast.unparse(n.value) == "self")
        if module == "causeway.contracts.store" and fn.name in {
            "status", "delivery", "lookup_abandoned", "redacted", "settled_by_person",
            "unanswered_delivery",
        }:
            permitted.update(n for n in ast.walk(fn) if isinstance(n, ast.Attribute)
                             and ast.unparse(n).startswith("self.facts"))
        if module == "causeway.stores._sql" and fn.name in {"create_action", "_save_action"}:
            permitted.update(n for n in ast.walk(fn) if isinstance(n, ast.Attribute)
                             and n.attr in {"status", "verification_pending"})
        if module == "causeway.contracts.store" and fn.name in {"queued", "report"}:
            permitted.update(n for n in ast.walk(fn) if isinstance(n, ast.Call)
                             and isinstance(n.func, ast.Attribute)
                             and n.func.attr in {"observe", "overview"})
        if fn.name in API.get(module, set()):
            permitted.update(n for n in ast.walk(fn) if isinstance(n, ast.Name))
        elif any(getattr(n, "id", getattr(n, "attr", None)) in labels for arg in
                 (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs) if arg.annotation
                 for n in ast.walk(arg.annotation) if isinstance(n, ast.Name | ast.Attribute)):
            hits.add(fn.lineno)

    raw = {t.id for a in nodes if isinstance(a, ast.Assign) and "load_run(" in ast.unparse(a.value)
           for t in a.targets if isinstance(t, ast.Name)}
    for n in nodes:
        if isinstance(n, ast.Subscript):
            key = n.slice
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.args and (
            n.func.attr in ("get", "pop", "setdefault", "__getitem__")
        ):
            key = n.args[0]
        else:
            key = None
        if isinstance(key, ast.Constant) and key.value in {
            "status", "allowed", "session", "pending", "refusal_noted", "unmeasured_calls",
            "refused_calls", "reserved_tokens", "charged_tokens",
        }:
            obj = n.value if isinstance(n, ast.Subscript) else n.func.value
            if (key.value == "session" or "load_run(" in ast.unparse(obj)
                    or "typing.Mapping" in types[span(obj)]
                    or "collections.abc.Mapping" in types[span(obj)]
                    or (isinstance(obj, ast.Name) and obj.id in raw)):
                hits.add(n.lineno)
        if isinstance(n, ast.Assign) and span(n.value) in snapshots:
            for target in n.targets:
                if isinstance(target, ast.Tuple | ast.List) and (
                    len(target.elts) != 3 or ast.unparse(target.elts[2]) != "_"
                ):
                    hits.add(n.lineno)
        if isinstance(n, ast.Subscript) and span(n.value) in snapshots and not (
            isinstance(n.slice, ast.Constant) and n.slice.value in (0, 1)
        ):
            hits.add(n.lineno)
        if isinstance(n, ast.MatchClass):
            fields = FIELDS.get(symbols.get(span(n.cls)), "").split()
            if fields and (n.patterns or set(n.kwd_attrs).intersection(fields)):
                hits.add(n.lineno)
        if n in permitted or not isinstance(n, ast.expr):
            continue
        if isinstance(n, ast.Attribute) and bound(n.value, n.attr):
            hits.add(n.lineno)
        if (isinstance(n, ast.Name | ast.Attribute) and isinstance(n.ctx, ast.Load)
                and types[span(n)] & ENUMS):
            hits.add(n.lineno)
        if module != "causeway.evidence.events" and n not in drafts:
            event = symbols.get(span(n), "").partition("causeway.evidence.events.")[2]
            if module == "causeway.stores._sql" and event == "PLATFORM_STARTED":
                continue  # The SQL query selects the ordered prefix for the release fold.
            if event.startswith(("ACTION_", "RUN_", "MODEL_")) or event in EVENTS or (
                isinstance(n, ast.Constant) and isinstance(n.value, str) and
                (n.value.startswith(("tool.action_", "run.", "model.")) or n.value in {
                    "platform.started", "disclosure.recorded", "human.approval_requested",
                    "human.settlement", "tool.reply_observed"})
            ):
                hits.add(n.lineno)
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        name = getattr(f, "attr", getattr(f, "id", ""))
        constructor, args = calls.get(span(f), (False, ()))
        target = symbols.get(span(f), "")
        if target in REFLECTION and any(types[span(v)] & FIELDS.keys()
                                        for v in [*n.args, *(k.value for k in n.keywords)]):
            hits.add(n.lineno)
        if constructor or target == "dataclasses.replace":
            hits.update(k.lineno for k in n.keywords if bound(n, k.arg))
            if constructor and (any(bound(n, arg) for arg in args[:len(n.args)])
                                or "causeway.life.action.State" in types[span(n)]):
                hits.add(n.lineno)
        if isinstance(f, ast.Attribute) and types[span(f.value)] & STORES and (
            name == "observe" or (name == "overview" and not (
                n.args and isinstance(n.args[0], ast.Tuple | ast.List | ast.Set)
                and not n.args[0].elts
            ))
        ):
            hits.add(n.lineno)
        if name in ("execute", "executemany") and n.args and SQL.search(ast.unparse(n.args[0])):
            hits.add(n.lineno)
    return hits


# Count actual writes, not definitions of methods bearing particular names.
WRITERS = {
    "switches": "stores._sql.set_switch",
    "settings": "stores._sql._set",
    "holds": "stores._sql.set_hold",
    "marks": "stores._sql._mark",
    "backup": "stores.sqlite._mark_backup",
    "pages": "knowledge.retrieval.ingest",
    "withdrawal": "knowledge.retrieval.withdraw",
    "notes": "knowledge.memory._change",
    "vaults": "gateway.transaction_guard._change_vault",
    "keys": "authority.signer._install",
}
MAPS = {"_entries": "notes", "_pages": "pages", "_chunks": "pages", "_vaults": "vaults",
        "_keys": "keys", "_active_key_id": "keys"}
WRITE = re.compile(r"\b(?:insert(?: or \w+)? into|replace into|update|delete from)\s+"
                   r"(switches|settings|holds|run_classes|run_labels)\b", re.I)


def writers(module, tree):
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        site = module.removeprefix("causeway.") + "." + fn.name
        for n in ast.walk(fn):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
                if n.func.attr in ("execute", "executemany") and n.args:
                    sql = ast.unparse(n.args[0])
                    if match := WRITE.search(sql):
                        table = match[1].lower()
                        yield ("marks" if table.startswith("run_") else table), site
                    if "PRAGMA application_id =" in sql and fn.name != "_create_schema":
                        yield "backup", site
                if n.func.attr in {"pop", "popitem", "append", "update", "clear", "extend",
                                   "setdefault", "remove", "__setitem__", "__delitem__"}:
                    n = n.func.value
                else:
                    continue
            elif not (isinstance(n, ast.Subscript | ast.Attribute)
                      and isinstance(n.ctx, ast.Store | ast.Del) and fn.name != "__init__"):
                continue
            for attr in ast.walk(n):
                if isinstance(attr, ast.Attribute) and attr.attr in MAPS:
                    if module == "causeway.protect.vault" and attr.attr == "_entries":
                        continue  # The tokens inside one vault are not working notes.
                    yield MAPS[attr.attr], site
        for n in ast.walk(fn):
            if isinstance(n, ast.keyword) and n.arg == "event_type" and getattr(
                n.value, "attr", None
            ) == "RETRIEVAL_WITHDRAWN":
                yield "withdrawal", site


def check_writers(sources):
    sites = defaultdict(set)
    for module, build_source in sources.items():
        tree = ast.parse(Path(build_source.path).read_text())
        for kind, site in writers(module, tree):
            sites[kind].add(site)
    for kind, expected in WRITERS.items():
        if sites[kind] != {expected}:
            raise RuntimeError(f"{kind}: writers {sorted(sites[kind])}: use only {expected}")


def check(probe=None):
    root = Path("src/causeway")
    sources = {'.'.join(p.relative_to("src").with_suffix("").parts).removesuffix(".__init__"):
               BuildSource(str(p), None, None) for p in sorted(root.rglob("*.py"))}
    if probe:
        sources = {"outside": BuildSource(None, "outside", probe)}
    if not sources or (not probe and not set(OWNERS.values()) <= sources.keys()):
        raise RuntimeError("status: no owner found: run from the repository root")
    if not probe:
        check_writers(sources)
    options = Options()
    options.incremental = False
    options.export_types = options.preserve_asts = options.check_untyped_defs = True
    options.cache_dir = "/dev/null"
    options.mypy_path = ["src"]
    options.python_version = (3, 11)
    result = build([BuildSource(b.path, m, b.text) for m, b in sources.items()], options=options)
    if not result.types or (result.errors and not probe):
        raise RuntimeError("\n".join(result.errors[:10]) or "status: missing types: check mypy")
    findings = {m: hits for m, b in sources.items()
                if (hits := scan(m, b.text or Path(b.path).read_text(), result))}
    # A probe may also have a type error on the forbidden read itself.
    for error in result.errors:
        where = re.match(r"<string>:(\d+):", error)
        if not where or int(where[1]) not in findings.get("outside", ()):
            raise RuntimeError(error)
    return findings


if __name__ == "__main__":
    findings = check()
    counts()
    for module, lines in findings.items():
        print(module, sorted(lines))
    if findings:
        raise SystemExit("status: read outside owner: ask the life module")
    print("action boundary passed")

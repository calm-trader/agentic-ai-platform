"""Keep verdicts in assessment and test outcomes in a single reader."""
from __future__ import annotations

import ast
from pathlib import Path

import causeway

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path(causeway.__file__).resolve().parents[1]
DECISIONS = {"ok", "failed", "passed", "exit_code", "totals", "total"}
READER = "src/causeway/conformance/_results.py"
PLUGIN = "src/causeway/conformance/_pytest_proof.py"


def _literal_code(node):
    return isinstance(node, ast.Constant) and type(node.value) is int and node.value in range(4)


def _audit(path, source):
    if path == "src/causeway/conformance/assessment.py":
        return
    # Store, model and runtime arithmetic has no bearing on a review.
    if path.startswith("src/") and not any(
        folder in path for folder in ("/cli/", "/conformance/", "/lint/", "/failures/")
    ):
        names = DECISIONS - {"total", "totals"}
    elif Path(path).name in {"_store_basics.py", "_store_watching.py", "proof.py"}:
        names = DECISIONS - {"total"}
    else:
        names = DECISIONS
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name in names or (
                node.name in {"_ok", "_passed", "_failed", "_exit_code", "_totals"}
                and not path.endswith("/gateway/model_gateway.py")
            ):
                returns = [n.value for n in ast.walk(node) if isinstance(n, ast.Return)]
                if not returns or any(not isinstance(r, ast.Attribute) or r.attr != node.name
                                      for r in returns):
                    yield node.lineno, node.name
            if node.name in {"main", "run", "finish", "report", "_could_not_run"}:
                for r in ast.walk(node):
                    if isinstance(r, ast.Return) and r.value and any(
                        _literal_code(v) for v in ast.walk(r.value)
                    ) and isinstance(r.value, (ast.Constant, ast.IfExp)):
                        yield r.lineno, "exit"
        if isinstance(node, ast.keyword) and node.arg in names and not (
            isinstance(node.value, ast.Attribute) and node.value.attr == node.arg
        ):
            yield node.lineno, node.arg
        if (isinstance(node, ast.Return) and isinstance(node.value, ast.IfExp)
                and _literal_code(node.value.body) and _literal_code(node.value.orelse)):
            yield node.lineno, "exit"
        if isinstance(node, (ast.AnnAssign, ast.Assign, ast.NamedExpr, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                name = ast.unparse(target)
                if isinstance(target, ast.Attribute):
                    name = target.attr
                if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant):
                    name = target.slice.value
                if name in names and node.value:
                    if name == "failed" and ast.unparse(node.value) in {"exc", "again", "None"}:
                        continue  # a caught exception
                    if isinstance(node.value, ast.Attribute) and node.value.attr == name:
                        continue
                    yield node.lineno, name
        if isinstance(node, ast.Dict):
            # Only the action owner decodes stored verdicts.
            if path == "src/causeway/life/action.py" and ast.unparse(node) == (
                "{'failed': False, 'passed': True}"
            ):
                continue
            for key, val in zip(node.keys, node.values, strict=True):
                if (isinstance(key, ast.Constant) and key.value in names
                        and (not isinstance(val, ast.Attribute) or val.attr != key.value)):
                    yield node.lineno, key.value
        if (isinstance(node, ast.Call) and node.args
                and ast.unparse(node.func) in {"Outcome", "sys.exit", "SystemExit"}
                and (isinstance(node.args[0], ast.IfExp) or _literal_code(node.args[0]))):
            yield node.lineno, "exit"
        if path not in {READER, PLUGIN}:
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and (
                node.value in {"pytest", "--proof-report", "pytest.main"}
                or "--proof-report=" in node.value
                or " -m pytest " in node.value
                or node.value.startswith("pytest -")
            ):
                yield node.lineno, "pytest"
            if isinstance(node, ast.Attribute) and ast.unparse(node) in {
                "pytest.main", "pytest.console_main",
            }:
                yield node.lineno, "pytest"


def test_only_one_decision_and_reader():
    bad = []
    trees = (("src", SOURCE), ("tools", ROOT / "tools"), ("skills", ROOT / "skills"))
    for folder, source in trees:
        for script in source.rglob("*.py"):
            name = f"{folder}/{script.relative_to(source).as_posix()}"
            bad.extend((name, line, why) for line, why in _audit(name, script.read_bytes()))
    assert not bad, bad


def test_another_decision_is_caught():
    for snippet in ('def _failed(): return bool(errors)', 'dict(ok=True)', 'total += 1',
                    'def _code(): return 0 if ran else 2', 'subprocess.run("pytest -q")',
                    'ok = not errors', 'def passed(): return True', 'dict_ = {"failed": False}',
                    'def main(): return 0 if checked else 1', 'total = sum(items)',
                    'subprocess.run(["python", "-m", "pytest"])', 'pytest.main(args)'):
        assert list(_audit("skills/other.py", snippet)), snippet

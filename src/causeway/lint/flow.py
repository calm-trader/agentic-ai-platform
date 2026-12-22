"""How a block of statements can end. Just enough to judge an ``except`` clause."""

from __future__ import annotations

import ast
from collections.abc import Iterator, Sequence

_LOGGING = ("debug", "info", "warning", "warn", "error", "critical", "exception", "log")


def wraps(node: ast.AST) -> Iterator[ast.AST]:
    """Walk ``node`` without entering nested functions or classes."""
    yield node
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
        return
    for child in ast.iter_child_nodes(node):
        yield from wraps(child)


def exits(body: Sequence[ast.stmt]) -> set[str]:
    """The ways control can leave ``body``: raise, return, break, continue or fall."""
    ways: set[str] = set()
    for statement in body:
        here = _exits(statement)
        ways |= here - {"fall"}
        if "fall" not in here:
            return ways
    return ways | {"fall"}


def _exits(node: ast.stmt) -> set[str]:
    match node:
        case ast.Raise():
            return {"raise"}
        case ast.Return():
            return {"return"}
        case ast.Break():
            return {"break"}
        case ast.Continue():
            return {"continue"}
        case ast.Expr(value=ast.Call(func=ast.Attribute(value=ast.Name(id="sys"), attr="exit"))):
            return {"raise"}
        case ast.If():
            return exits(node.body) | exits(node.orelse)
        case ast.With() | ast.AsyncWith():
            return exits(node.body)
        case ast.For() | ast.AsyncFor() | ast.While():
            inner = exits(node.body) - {"break", "continue"}
            return inner | exits(node.orelse) | {"fall"}
        case ast.Match():
            return {"fall"}.union(*(exits(case.body) for case in node.cases))
        case ast.Try() | ast.TryStar():
            last = exits(node.finalbody)
            if "fall" not in last:
                return last
            ways = exits(node.body)
            if "fall" in ways:
                ways = (ways - {"fall"}) | exits(node.orelse)
            if node.handlers:
                ways -= {"raise"}
            return ways.union(*(exits(h.body) for h in node.handlers)) | (last - {"fall"})
    return {"fall"}


def handles(body: Sequence[ast.stmt], name: str) -> bool:
    """Whether the caught exception ``name`` is used for more than a log line."""
    for top in body:
        for node in wraps(top):
            if isinstance(node, ast.Call) and _is_log(node):
                continue
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.Name) and child.id == name and not _under_log(body, child):
                    return True
    return False


def _is_log(call: ast.Call) -> bool:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id == "print"
    return isinstance(func, ast.Attribute) and func.attr in _LOGGING


def _under_log(body: Sequence[ast.stmt], target: ast.AST) -> bool:
    for top in body:
        for node in wraps(top):
            if (
                isinstance(node, ast.Call)
                and _is_log(node)
                and any(inner is target for inner in ast.walk(node))
            ):
                return True
    return False

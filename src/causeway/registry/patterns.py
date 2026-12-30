"""Read the syntax of an id before trying any example values against it."""

import re
from functools import lru_cache
from re import _parser  # type: ignore[attr-defined]
from typing import Any

# All the spaces recognised by str.isspace(), including the line separators.
_SPACES = "\t\n\v\f\r\x1c\x1d\x1e\x1f \x85\xa0\u1680\u2028\u2029\u202f\u205f\u3000"
_SPACES += "".join(map(chr, range(0x2000, 0x200b)))


EXAMPLES = r". Examples: [a-z]{1,32}, PT-\d{1,12}."
_LETTERS = "pattern has unbounded letters"
MAX_ADDRESS = 254
"""The longest mail address that can be delivered."""


def _contains(op: str, value: Any, char: str, ascii_only: bool) -> bool:
    if op == "LITERAL":
        return bool(ord(char) == value)
    if op == "RANGE":
        return bool(value[0] <= ord(char) <= value[1])
    if op == "CATEGORY":
        category = str(value).removeprefix("CATEGORY_")
        positive = category.removeprefix("NOT_")
        matches = {"SPACE": char.isspace(), "DIGIT": char.isdecimal(),
                   "WORD": char.isalnum() or char == "_"}[positive]
        if ascii_only and positive != "SPACE":
            matches &= char.isascii() and char not in "\x1c\x1d\x1e\x1f"
        return matches == (category == positive)
    raise ValueError("unsupported character class")


def _characters(op: str, value: Any, ascii_only: bool) -> tuple[bool, bool]:
    """Can the atom consume a space, or a letter?"""
    if op in ("ANY", "NOT_LITERAL"):
        return True, True
    terms = value if op == "IN" else [(op, value)]
    negative = str(terms[0][0]) == "NEGATE"
    if negative:
        terms = terms[1:]
    space = any(
        any(_contains(str(k), v, char, ascii_only) for k, v in terms) != negative
        for char in _SPACES
    )
    # A complement may take letters unless it excludes the word class.
    if negative:
        return space, ascii_only or not any(str(v) == "CATEGORY_WORD" for _, v in terms)
    for key, arg in terms:
        if str(key) == "LITERAL" and chr(arg).isalpha():
            return space, True
        if str(key) == "RANGE" and any(chr(i).isalpha() for i in range(arg[0], arg[1] + 1)):
            return space, True
        if str(key) == "CATEGORY" and str(arg) in {
            "CATEGORY_WORD", "CATEGORY_NOT_DIGIT", "CATEGORY_NOT_SPACE",
        }:
            return space, True
    return space, False


def _read(
    tree: Any, flags: int, *, repeated: bool = False, slot: bool = False
) -> tuple[bool, bool, bool]:
    """Return whether space, unlimited letters or unlimited length are possible."""
    space = letters = open_end = False
    for key, arg in tree:
        op = str(key)
        if op in {"AT", "ASSERT", "ASSERT_NOT"}:
            continue  # Zero width. Only the consuming atoms count.
        if op in {"LITERAL", "NOT_LITERAL", "ANY", "IN"}:
            spaces, alpha = _characters(op, arg, bool(flags & re.ASCII))
            space |= spaces
            letters |= repeated and alpha
            continue
        children = [arg]
        child_flags = flags
        loop = repeated
        if op.endswith("_REPEAT"):
            _, high, body = arg
            if not high:
                continue
            if high == _parser.MAXREPEAT or (slot and high > 80):
                loop = open_end = True
            children = [body]
        elif op == "SUBPATTERN":
            _, add, remove, body = arg
            child_flags = (flags | add) & ~remove
            children = [body]
        elif op == "BRANCH":
            children = arg[1]
        elif op != "ATOMIC_GROUP":
            raise ValueError("pattern uses a back reference or condition")
        for child in children:
            spaces, alpha, unlimited = _read(child, child_flags, repeated=loop, slot=slot)
            if slot and loop and spaces and alpha:
                raise ValueError("accepts a sentence")
            space |= spaces
            letters |= alpha
            open_end |= unlimited
    return space, letters, open_end


def _digits(tree: Any) -> bool:
    """Every consuming atom must be a decimal digit, including in alternatives."""
    for key, arg in tree:
        op = str(key)
        if op in {"ASSERT", "ASSERT_NOT", "AT"}:
            continue
        if op == "LITERAL" and chr(arg).isdecimal():
            continue
        if op == "CATEGORY" and str(arg) == "CATEGORY_DIGIT":
            continue
        if op == "RANGE" and all(chr(i).isdecimal() for i in range(arg[0], arg[1] + 1)):
            continue
        if op in {"IN", "ATOMIC_GROUP"} and _digits(arg):
            continue
        if op == "BRANCH" and all(_digits(branch) for branch in arg[1]):
            continue
        if (op.endswith("_REPEAT") or op == "SUBPATTERN") and _digits(arg[-1]):
            continue
        return False
    return True


@lru_cache(maxsize=512)
def digits_only(pattern: str, any_script: bool) -> bool:
    return _digits(_parser.parse(pattern, 0 if any_script else re.ASCII))


def _bounded_ahead(tree: Any, flags: int) -> bool:
    """Only a leading positive assertion through the end bounds every match."""
    if tree and str(tree[0][0]) == "AT":
        tree = tree[1:]  # A start anchor consumes nothing.
    if not tree or str(tree[0][0]) != "ASSERT":
        return False
    direction, body = tree[0][1]
    if direction != 1 or not body or str(body[-1][0]) != "AT":
        return False
    end = str(body[-1][1])
    anchored = end == "AT_END_STRING" or (end == "AT_END" and not flags & re.MULTILINE)
    return anchored and body.getwidth()[1] <= 128


@lru_cache(maxsize=512)
def _shape(pattern: str, any_script: bool) -> tuple[str | None, int]:
    # The standard library exposes no public syntax tree. Keep its parser here.
    try:
        flags = 0 if any_script else re.ASCII
        compiled = re.compile(pattern, flags)
        tree = _parser.parse(pattern, flags)
    except (re.error, ValueError, OverflowError, RecursionError):
        return "invalid pattern", 64
    try:
        space, letters, unlimited = _read(tree, compiled.flags)
    except ValueError as exc:
        return str(exc), 64
    if space:
        return "pattern admits white space", 64
    if _bounded_ahead(tree, compiled.flags):
        return None, 128
    if letters:
        return _LETTERS, 64
    return None, 64 if unlimited else 128


def accepts_prose(
    pattern: str, max_length: int | None = None, *, any_script: bool = False,
    address: bool = False,
) -> str | None:
    """A separate length limit does not make the pattern an id."""
    problem = _shape(pattern, any_script)[0]
    if problem != _LETTERS or not address:
        return problem
    # The letters of an address have no end, but its "@" or "://" keeps out joined words.
    words = "approve-this-request-now", "approve_this_request_now", "approve.this.request.now"
    if any(re.fullmatch(pattern, text) for text in words):
        return "pattern has unbounded letters without an address"
    return None


def minimum_width(pattern: object, any_script: bool) -> int | None:
    """Check even prose patterns at startup, before they reach a request."""
    if not isinstance(pattern, str):
        return None
    try:
        flags = 0 if any_script else re.ASCII
        re.compile(pattern, flags)
        return int(_parser.parse(pattern, flags).getwidth()[0])
    except (TypeError, re.error, ValueError, OverflowError, RecursionError):
        return None


def id_limit(pattern: str, any_script: bool, address: bool = False) -> int:
    return MAX_ADDRESS if address else _shape(pattern, any_script)[1]


def slot_matches(pattern: str, value: str) -> bool:
    """Keep ASCII ids while giving space the same meaning as at registration."""
    if re.fullmatch(pattern, value, re.ASCII) is None:
        return False
    if any(char.isspace() and not char.isascii() for char in value):
        space, _, _ = _read(_parser.parse(pattern, re.ASCII), re.ASCII, slot=True)
        return space
    return True


def slot_problem(pattern: str) -> str | None:
    """Output fields may contain a name. Refuse a catch-all in place of a form."""
    try:
        _read(_parser.parse(pattern, re.ASCII), re.ASCII, slot=True)
    except ValueError as exc:
        return str(exc)
    return None

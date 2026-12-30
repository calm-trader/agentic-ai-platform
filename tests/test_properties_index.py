"""One list for checking names and selecting all reproductions."""

import subprocess
import sys
import unittest
from pathlib import Path

from tools.change import _test_problem

TABLE = Path(__file__).with_name("reproductions.md")
# The third ledger has gaps because its numbers are grouped by cause.
ROWS = {
    *(f"R{i:03}" for i in range(1, 225)),
    *(f"V{i:03}" for i in range(1, 130)),
    *(f"W{i:02}" for start, end in (
        (1, 8), (10, 14), (20, 22), (30, 42), (50, 53), (55, 57), (60, 63),
        (70, 73), (75, 81), (85, 93), (95, 102), (105, 108), (110, 119),
    ) for i in range(start, end + 1)),
    *(f"D{i}" for i in range(1, 8)),
    "X01", "X02", "N1", "N2", "N3", "N4", "N5", "N6",
}


def selection(text):
    seen = set()
    cases = {}
    for line in text.splitlines():
        if not line.startswith("| ") or line.startswith("| Row "):
            continue
        _, key, sentence, names, _ = map(str.strip, line.split("|"))
        if key in seen or key not in ROWS or not sentence:
            raise ValueError(f"reproductions: invalid row: check {line}")
        seen.add(key)
        if not names:
            raise ValueError(f"{key}: missing test: check the ledger")
        for name in names.split():
            node = "tests/" + name.strip("`")
            if problem := _test_problem(node):
                raise ValueError(f"{key}: {problem}: name an existing test")
            cases[node] = None
    if seen != ROWS:
        raise ValueError(f"reproductions: missing rows: restore {sorted(ROWS - seen)}")
    return list(cases)


class TestIndex(unittest.TestCase):
    def test_ledger(self):
        self.assertTrue(selection(TABLE.read_text(encoding="utf-8")))

    def test_missing(self):
        with self.assertRaisesRegex(ValueError, "R001: there is no test"):
            selection("| R001 | A case. | test_gone.py::test_gone |")

    def test_empty(self):
        with self.assertRaisesRegex(ValueError, "missing rows"):
            selection("")


if __name__ == "__main__":
    nodes = selection(TABLE.read_text(encoding="utf-8"))
    sys.exit(subprocess.call([sys.executable, "-m", "pytest", "-q", *sys.argv[1:], *nodes]))

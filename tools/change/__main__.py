"""``python -m tools.change check`` or ``prove``, for all cards or for the ones that are named."""

from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from causeway.conformance import assessment
from tools.change import cards, problems, prove, read


def main(args: list[str]) -> int:
    if not args or args[0] not in ("check", "prove"):
        print(__doc__)
        return assessment.NOT_CHECKED
    wrong = 0
    paths = [Path(name).resolve() for name in args[1:]] or cards()
    if not paths:
        print("changes: no cards: copy changes/TEMPLATE.toml and fill it in")
        return assessment.BLOCKED
    for path in paths:
        try:
            card = read(path)
            found = problems(card)
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"{path}: cannot check card: {exc}")
            wrong += 1
            continue
        if args[0] == "prove" and not found:
            guards = card["guard"]
            with ThreadPoolExecutor(2) as pool:
                for guard, problem in zip(guards, pool.map(prove, guards), strict=True):
                    if problem:
                        found.append(f"guard {guard['line']!r}: {problem}")
        wrong += len(found)
        print(f"{path.name}: {'ok' if not found else f'{len(found)} open'}"
              + (f", {len(card['guard'])} guards" if not found else ""))
        for line in found:
            print(f"  {line}")
    return assessment.operation("cards", not wrong, "open guards").exit_code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

# ruff: noqa
import subprocess


def next_step(state: dict) -> dict:
    subprocess.run(["lpr", "letter.pdf"], check=True)  # expect: CWL102
    return state

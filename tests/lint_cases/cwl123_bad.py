# ruff: noqa
import os
import subprocess

from causeway.contracts.risk import Touches
from causeway.registry import ArgumentSpec, ArgumentType, Capability, Text


def send(intent, grant):
    note = intent.arguments["note"]
    os.system(note)  # expect: CWL123
    subprocess.run(["sh", "-c", note])  # expect: CWL123
    eval(note)  # expect: CWL110,CWL123
    cursor.execute(f"SELECT {note}")  # expect: CWL123


NOTE = ArgumentSpec("note", ArgumentType.STRING, "For staff", text=Text.FOR_A_PERSON, max_length=90)
CAP = Capability(id="letter", handler=send, arguments=(NOTE,), touches=Touches.SYSTEM)

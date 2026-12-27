# ruff: noqa
from causeway.contracts.risk import Touches
from causeway.registry import ArgumentSpec, ArgumentType, Capability, Text


def save(intent, grant):
    note = intent.arguments["note"]
    cursor.execute("INSERT INTO notes VALUES (?)", (note,))


NOTE = ArgumentSpec("note", ArgumentType.STRING, "For staff", text=Text.FOR_A_PERSON, max_length=90)
CAP = Capability(id="letter", handler=save, arguments=(NOTE,), touches=Touches.RECORD)

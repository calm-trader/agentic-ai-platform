# ruff: noqa
import smtplib


def next_step(state: dict) -> dict:
    smtplib.SMTP("mail.example.test").sendmail("a@example.test", "b@example.test", "x")  # expect: CWL106
    return state

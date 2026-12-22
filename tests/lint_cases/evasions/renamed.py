# ruff: noqa
import requests as r
from requests import post as deliver, Session
from subprocess import run as tidy

send = r.post
chosen = getattr(r, "po" + "st")


def step(url):
    deliver(url)  # expect: CWL101
    send(url)  # expect: CWL101
    chosen(url)  # expect: CWL101
    getattr(r, "put")(url)  # expect: CWL101
    tidy(["ls"])  # expect: CWL102
    with Session() as s:  # expect: CWL101
        s.post(url)  # expect: CWL101

# ruff: noqa
from requests import *  # expect: CWL101
from causeway.contracts import *


def step(url):
    post(url)  # expect: CWL101
    PolicyDecision(decision_id="d")  # expect: CWL113

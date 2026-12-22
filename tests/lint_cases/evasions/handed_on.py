# ruff: noqa
import functools

import requests
from causeway.contracts import PolicyDecision

TABLE = {"send": requests.post}  # expect: CWL101


def step(pool, url, rows):
    pool.submit(requests.post, url)  # expect: CWL101
    list(map(requests.delete, rows))  # expect: CWL101
    functools.partial(requests.post, url)()  # expect: CWL101
    make = functools.partial(PolicyDecision, effect="allow")  # expect: CWL113
    return make  # expect: CWL113


def default(url, send=requests.post):  # expect: CWL101
    return send(url)  # expect: CWL101


class Forged(PolicyDecision):  # expect: CWL113
    pass

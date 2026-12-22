# ruff: noqa
import operator
import threading

try:
    import requests
except ImportError:
    requests = None

import os

e = eval
NAME: str = "SIGNING_KEY"
PLAIN: str = "REGION"


class Box:
    send = requests.post


def step(url, rows, d):
    [p(url) for p in (requests.post,)]  # expect: CWL101
    for q in [requests.put]:  # expect: CWL101
        q(url)  # expect: CWL101
    operator.methodcaller("post", url)(requests)  # expect: CWL101
    threading.Thread(target=requests.post, args=(url,)).start()  # expect: CWL101
    Box().send(url)  # expect: CWL101
    (z := requests.post)(url)  # expect: CWL101
    e("1")  # expect: CWL110
    d["k"] = requests.post  # expect: CWL101
    (requests or None).post(url)  # expect: CWL101
    go = lambda u: requests.post(u)  # expect: CWL101
    os.getenv("API" + "_TOKEN")  # expect: CWL108
    os.getenv(NAME)  # expect: CWL108
    os.getenv(PLAIN)
    yield requests.post  # expect: CWL101
    if requests is None or not requests:
        raise requests.HTTPError("x")
    try:
        pass
    except (requests.Timeout, requests.ConnectionError):
        pass


async def later(url):
    import aiohttp

    async with aiohttp.ClientSession() as s:  # expect: CWL101
        async with s.post(url) as reply:  # expect: CWL101
            return await reply.json()

# ruff: noqa
import shared
from shared import get_client, http


def step(url):
    http.post(url)  # expect: CWL101
    shared.http.put(url)  # expect: CWL101
    get_client().post(url)  # expect: CWL101
    shared.passes_through(http.post)(url)  # expect: CWL101

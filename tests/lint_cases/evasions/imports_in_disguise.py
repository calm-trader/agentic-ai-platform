# ruff: noqa
import importlib
import sys


def step(url, name):
    __import__("requests").post(url)  # expect: CWL101, CWL109
    http = importlib.import_module("httpx")  # expect: CWL109
    http.post(url)  # expect: CWL101
    sys.modules["requests"].post(url)  # expect: CWL101
    getattr(importlib, name)("os")  # expect: CWL110
    __builtins__["exec"]("x = 1")  # expect: CWL110

# ruff: noqa
import requests


def deliver(url):
    return requests.post(url)


def quiet(url):
    return requests.post(url)  # expect: CWL101

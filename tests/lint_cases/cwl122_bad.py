# ruff: noqa
from causeway.gateway import ModelReply


def show(run, client):
    reply = run.complete("writer", client, [])
    words = reply.text
    print(f"Here: {words}")  # expect: CWL122
    client.send(words)  # expect: CWL122


def endpoint(reply: ModelReply):
    return Response(reply.text)  # expect: CWL122

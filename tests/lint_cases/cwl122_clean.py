# ruff: noqa
def show(run, client):
    reply = run.complete("writer", client, [])
    print(reply.input_tokens)
    print(run.say("receipt").text)
    print(run.report().text())

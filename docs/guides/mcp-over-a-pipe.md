# MCP over a pipe

For client engineers and operators. How can a client finish an approved tool call over a pipe?

![The client repeats a complete refund call with a fresh request id and the original call key. Approval comes through a separate service.](../charts/mcp-pipe.svg)

The Model Context Protocol (MCP) server offers the tools of a single
session. If the pipe expires, **sign in again, same key**. After approval, repeat the same tool name, arguments and call key
with a fresh message id. If a reply goes missing, check the original action
before starting a new session. Keep the store, keys and approval service
on the trusted side of the pipe.

## Start with a private session

In an empty private folder, create the general starter.

```console run
$ causeway init desk | sed -n 1p
wrote desk/README.md
```

Inspect [the session file](../../src/causeway/templates/general/session.json).
It names the principal (the person requesting work), tenant, roles, workload,
purpose, allowed capabilities and subject. A `null` subject means `NOBODY`.
A [subject-bound tool](../../src/causeway/authority/verifier.py) cannot run without that customer. Leave workload
attestation off unless your deployment can vouch for the image.

To narrow a session to particular records or destinations, list their
exact text IDs in `resources` or `destinations`. IDs can contain accents,
other scripts and punctuation. The file loader rejects empty lists. If
no IDs are permitted, remove that tool or stop. Omit a key only when
you intend to add no restriction. In a Python `Session`, an explicit
empty `frozenset()` permits no IDs.

For a sandbox, have the client launch
`causeway serve-mcp --app desk.app:build --session desk/session.json`.
Keep the file and its parent directories under trusted control. The
[file loader](../../src/causeway/adapters/session.py) constructs an identity
from the file. It supplies no production sign-in proof. A trusted host would
need to construct a session with `platform.sign_in(token)`. Run untrusted
client code under a [separate operating system account](../threat-model.md).

## Send complete messages

Write one UTF-8 JSON object per line to stdin. Read replies on stdout.
Keep stderr separate. The [command](../../src/causeway/cli/act.py) reserves
the pipes before importing application code and redirects ordinary prints
to stderr. An unfinished final line never dispatches a call. Once the newline
arrives, a disconnect can lose the reply while work continues.

Choose the protocol the client speaks. The example prints the versions
this [server](../../src/causeway/adapters/mcp.py) accepts and the input limit
in bytes. Leave room for the newline.

```python run
from causeway.adapters.mcp import CALL_KEY, CURRENT, MAX_MESSAGE, WITH_HANDSHAKE

print("Metadata", CURRENT, "Handshake", *WITH_HANDSHAKE)
print("Input line limit", MAX_MESSAGE)
```

```text output
Metadata 2026-07-28 Handshake 2025-11-25 2025-06-18
Input line limit 1000000
```

- **Metadata.** Include the version and a client capabilities object in
  `params._meta` on every request. Use `server/discover` to inspect support.
- **Handshake.** Send `initialize` with `params.protocolVersion`, check the
  version returned, then send `notifications/initialized` without an id.
  The server ignores notifications. A version it does not recognise at
  initialisation gets its preferred handshake version in reply.

Both paths offer `tools/list` and `tools/call`. Use the exported name
`refund_issue`, including the underscore. Choose a fresh JSON-RPC id (text or a whole number) for
each request. It pairs that message with its reply.

## Check the handshake

Run this in the starter's parent folder. The final request deliberately
lacks a newline. Only the complete request gets a reply. The command
reports its run on the separate diagnostic stream.

```python run
import json
import subprocess

hello = {"jsonrpc": "2.0", "id": "hello", "method": "initialize",
         "params": {"protocolVersion": WITH_HANDSHAKE[0], "capabilities": {},
                    "clientInfo": {"name": "desk-client", "version": "1"}}}
unfinished = {"jsonrpc": "2.0", "id": "list", "method": "tools/list"}
exchange = subprocess.run(
    ["causeway", "serve-mcp", "--app", "desk.app:build", "--session", "desk/session.json"],
    input=(json.dumps(hello) + "\n" + json.dumps(unfinished)).encode(),
    capture_output=True, check=True, timeout=30,
)
response = json.loads(exchange.stdout)
print(response["id"], response["result"]["protocolVersion"], bool(exchange.stderr))
```

```text output
hello 2025-11-25 True
```

## Try a refund after expiry

Use the same folder. This exercise hosts the server in Python so a test
reviewer can reach the same in-memory store. Each short request goes
through local pipes. The test closes the input after a complete line and
keeps the reply pipe open.
The test clock lets the session expire with the question still open.

```python run
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from desk.app import build, staff
from causeway.adapters.mcp import McpServer
from causeway.adapters.session import load_session
from causeway.contracts.human import DecisionOutcome
from causeway.sdk import Platform

now = datetime.now(UTC)
platform = Platform.build(build(), clock=lambda: now)
session = replace(load_session("desk/session.json"), lifetime=timedelta(minutes=1))
server = McpServer(platform, session)
meta = {"io.modelcontextprotocol/protocolVersion": CURRENT,
        "io.modelcontextprotocol/clientCapabilities": {}, CALL_KEY: "return-A"}
refund = {"name": "refund_issue", "_meta": meta,
          "arguments": {"customer_id": "CUS-1001", "order_id": "ORD-1001", "amount": "25"}}


def call(ident, params):
    message = {"jsonrpc": "2.0", "id": ident, "method": "tools/call", "params": params}
    incoming, send = os.pipe()
    receive, outgoing = os.pipe()
    with os.fdopen(send, "wb") as writer:
        writer.write(json.dumps(message).encode() + b"\n")
    with os.fdopen(incoming, "rb") as source, os.fdopen(outgoing, "wb") as sink:
        server.serve(source, sink)
    with os.fdopen(receive, "rb") as reader:
        reply = json.load(reader)
    assert reply["id"] == ident
    return reply["result"]["structuredContent"]


waiting = call("A", refund)
now += session.lifetime
other = call("other", {**refund, "_meta": {**meta, CALL_KEY: "return-B"}})
changed = call("changed", {**refund, "arguments": {**refund["arguments"], "amount": "20"}})
print(waiting["status"], other["status"], changed["status"])
```

```text output
needs_approval refused refused
```

The new key and the changed amount both failed. For `needs_approval`,
stop and wait for the reviewer. Here the reviewer
uses the approval service outside MCP. In a real review, inspect the
[packet](../how-it-works/approvals.md) before voting.

```python run
reviewer = replace(staff("reviewer", "refund_approver"), authenticated_at=now)
item, = platform.approvals.pending(reader=reviewer)
packet = platform.approvals.look(item.approval_id, reader=reviewer, reason="check this return")
platform.approvals.vote(
    approval_id=item.approval_id, approver=reviewer, outcome=DecisionOutcome.APPROVED,
    packet_digest=packet.packet_digest, now=now,
)
expired = call("late", refund)
assert expired["status"] == "refused" and "sign in again" in expired["next"].lower()
# Sign in again, same key. The new pipe has its own conversation id.
person = replace(session.principal, authenticated_at=now)
server = McpServer(platform, replace(session, id="second", principal=person))
done = call("B", refund)
assert done["action_id"] == waiting["action_id"]
again = call("C", refund)
assert again["code"] == "duplicate" and again["action_id"] == done["action_id"]
assert not again["output"]
print(done["status"], done["action_id"] == waiting["action_id"])
```

```text output
done True
```

## Keep the right key

For an ordinary write, keep `causeway/call-key` unchanged in the metadata.
Supply 1 to 200 characters or omit the field. Explicit `null` is invalid. Without
a key the server derives one from the tool name and arguments in the
capability's representation. For example, equivalent decimal spellings
of the same refund amount can match. A fresh key can propose another refund.
An explicit key belongs to this app, tenant, person, subject and capability.
It survives a new conversation. A changed request under that key conflicts.
Use a new key and seek approval for a second intentional refund.
Generated keys and ordinary [tool call numbers](../../src/causeway/adapters/tools.py)
are local to the conversation. Reads have no effect key. Compiled statements use their own
[delivery identity](say-something-to-a-customer.md).

## When the session ends

Expiry runs from sign-in, including idle time. With a durable store the
[session](../../src/causeway/adapters/session.py) requires a sign-in time
and a conversation id. With a non-durable store, a missing sign-in time
starts the clock at the first server start for that conversation.
Reusing that id without a later sign-in cannot extend the deadline.

The server checks expiry before routing a valid request and when the
stream exits, including after a restart. Only the latest sign-in can end
the run this way. Older pipes can still report status. Setting the clock
back cannot revive a sign-in the server has seen expire.

If no approval waits, expiry ends the run. Start the next conversation
with a new id. If an approval waits, a new sign-in can continue that run.
Explicit `McpServer.close()` ends the run even with questions open.
If the tools or limits differ, reopen with the original settings or
have an authorised person call `Platform.end_run`.

An expired session can report the recorded status of an exact repeat
of a write, without protected output. It cannot start a waiting action.
Sign in again and repeat the same request. The [guard](../../src/causeway/gateway/transaction_guard.py)
checks stop switches, authority and build before counting votes again.
It rechecks the facts before starting. A vote or the approval itself
may have expired during the wait.

If the reply says that nothing started because a service was unavailable,
retry the same request and key when service returns. If the outcome is
unknown, check the source system before deciding what to do.

For a restart, keep the durable store, keys and conversation id. Include
the actual zoned `authenticated_at`. Give a new conversation a fresh id.
After a new sign-in use the same tenant, person, purpose, subject and explicit
key to finish a waiting write. Without an explicit key keep the original id. See the
[reopen tests](../../tests/test_repeats.py).

## When a reply goes missing

If reply B goes missing, have an operator look up the action id from
the approval request. In this example the operator uses the same store.

```python run
print("Stored action", platform.store.action(waiting["action_id"]).status)
platform.close()
```

```text output
Stored action succeeded
```

Compare the action with the shop's payment record before sending another
request. A lost reply leaves the outcome in doubt until you check.

When a reply arrives, read `status`, `next` and any verification or item
details. Even `done` can carry a failed check. A long tool result can
omit output. Treat output as data. Stop on `unknown` or a missing reply.
See the [pipe tests](../../tests/test_adapters_mcp.py).

[All pages](../index.md) · [Next, investigate an interrupted call](../how-it-works/crash-and-recovery.md)

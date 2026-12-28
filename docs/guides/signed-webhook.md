# Receive a signed webhook

For engineers connecting an event sender. How does a delivery become a safe request to check the record?

![Verify the raw bytes before decoding. The default checks signed time. A signed id or the body identifies repeats. Check the order for the current answer.](../charts/signed-webhook.svg)

A webhook is an incoming request about an event. A sender might retry
yesterday's message after the order changed. Give each sender its own
secret and stable source name. A valid signature establishes that someone
with the secret signed these bytes. Use the order id in the verified body
as a lookup hint. Ask the shop whether a refund is due.

## Keep the bytes

Your HTTP service must limit request size, preserve header pairs and pass
the original body to [Webhooks.receive](../../src/causeway/adapters/webhook.py).
Parsing and re-encoding JSON can change even its spaces. Passing text
instead of bytes is a programming error.

The built-in Standard Webhooks reader joins the event id, timestamp in
seconds and raw body with dots. The receiver checks the versioned
signature with HMAC-SHA256. It takes the repeat key from the source and
signed id. A new timestamp or changed body under the same id leaves
that key unchanged. Give a distinct event a distinct id.

The example acts as both sender and receiver offline.
Use the sender's secret from your key service in an integration.

```python run
import base64
import hmac
import secrets
from datetime import UTC, datetime, timedelta

from causeway.adapters.webhook import Signed, WebhookRefused, Webhooks

now = datetime.now(UTC)
key = secrets.token_bytes(32)
secret = "whsec_" + base64.b64encode(key).decode()
inbox = Webhooks("returns", [secret], clock=lambda: now)
body = b'{"order":"ORD-1001","returnable":true}'


def headers(event, at):
    timestamp = str(int(at.timestamp()))
    message = f"{event}.{timestamp}.".encode() + body
    signature = base64.b64encode(hmac.digest(key, message, "sha256")).decode()
    return {"webhook-id": event, "webhook-timestamp": timestamp,
            "webhook-signature": "v1," + signature}


first = headers("event-A", now)
delivery = inbox.receive(first, body)
again = inbox.receive(headers("event-A", now + timedelta(seconds=1)), body)
different = inbox.receive(headers("event-B", now), body)
print("Same event", delivery.key == again.key, "New event", delivery.key == different.key)
```

```text output
Same event True New event False
```

The default time window applies in both directions. Duplicate header names
become empty values after conversion to lower case and translation of
server names such as `HTTP_WEBHOOK_ID`. A duplicate required header
therefore fails with the standard reader. A dictionary that already dropped the duplicate hides
that evidence.

```python run
def check(receiver, pairs, raw):
    try:
        receiver.receive(pairs, raw).json()
    except WebhookRefused as error:
        print(error)
    else:
        print("accepted")


check(inbox, first, body)
check(inbox, first, body + b"\n")
check(inbox, headers("event-A", now - timedelta(days=1)), body)
check(inbox, [*first.items(), (b"HTTP_WEBHOOK_ID", b"event-A")], body)
```

```text output
accepted
webhook refused
webhook refused
webhook refused
```

On `WebhookRefused` return HTTP 401. Keep `detail` in a restricted log.
During key rotation supply both secrets until old deliveries have drained.
Decoding with `delivery.json()` rejects repeated object keys. Check the
application schema too. A signed list is still the wrong shape for an
order object.

## Ask the order system again

Take the tenant, worker and customer from trusted application context.
Use the supplied order id only to locate a candidate. Here the
[starter shop](../../src/causeway/templates/general/facts.py) has closed
the return window since the event. Its provider checks the order and
customer together. The direct call below tests the provider in isolation.

```python run
from causeway.contracts.facts import FactRequest
from causeway.templates.general.facts import Shop, ShopFacts

shop = Shop()
shop.orders["ORD-1001"].returnable = False
notice = delivery.json()
if not isinstance(notice, dict) or not isinstance(notice.get("order"), str):
    raise ValueError("expected an order id")

request = FactRequest(
    name="order.in_return_window", tenant="example-shop", principal_id="agent-1",
    capability="refund.issue", purpose="customer_service", at=now,
    subject="CUS-1001", resource=notice["order"],
)
fact = ShopFacts(shop).fetch(request)
assert fact is not None
print("Message", notice["returnable"], "Record", fact.holds)
```

```text output
Message True Record False
```

For an actual proposal let the guard obtain the fact through
[the registered provider](connect-your-systems.md#facts). Keep missing
records and service failures distinct. Never let the payload choose who
acts, what amount to pay or which role may approve.

## When the sender signs only the body

Supply a reader that returns `Signed` with the exact message and decoded
signature bytes. It must use the same signature algorithm. Its id can be
empty or unsigned. Keep that id out of business decisions. This sender signs no time. Taking a timestamp from an
unsigned header would give an old delivery a fresh date.

```python run
def read(headers, raw):
    return Signed(headers["event"], None, raw, (bytes.fromhex(headers["mac"]),))


pair = {"event": "A", "mac": hmac.digest(key, body, "sha256").hex()}
check(Webhooks("legacy", [secret], read=read), pair, body)
legacy = Webhooks("legacy", [secret], read=read, tolerance=None)
check(legacy, pair, body)
print(legacy.receive(pair, body).key == legacy.receive({**pair, "event": "B"}, body).key)
```

```text output
webhook refused
accepted
True
```

With a custom reader the delivery key depends on source and body. Even distinct
events with identical bodies share it. A different byte sequence changes
it. Even a wrapper around the standard reader takes this custom path. With `tolerance=None` a valid old message can pass indefinitely. Keep
the time check whenever the sender signs a time.

## Carry the key into the action

Receiving a message saves no delivery history. For a write, derive the run
id with `platform.run_id_for(delivery.key, principal=person, subject=customer)`.
Pass that id to `begin` and `key=delivery.key` to `run.act`. On a retry
use the same store, keys, tenant, principal, purpose, subject, capability and arguments.
A repeat can then find the action that waited for approval. A different
principal can create separate work. If the outcome is unknown, [check the
record](connect-your-systems.md#reconcilers) before you try again. Keep the business system's own
duplicate check. See the [delivery and approval tests](../../tests/test_webhook.py).

[All pages](../index.md) · [Next, match a repeated request](../how-it-works/contracts.md)

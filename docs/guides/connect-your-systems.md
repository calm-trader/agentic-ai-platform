# Connect your systems

| You connect | Protocol | What is here | What you will need |
|---|---|---|---|
| Sign-in | [`SignInVerifier`](../../src/causeway/contracts/identity.py) | Invented people in the starters | A verifier for your identity service |
| Facts | [`FactProvider`](../../src/causeway/contracts/facts.py) | Examples in each app | One for each system of record |
| State | [`Store`](../../src/causeway/contracts/store.py) | `MemoryStore`, `SqliteStore` | Your own for more than one machine |
| Keys | [`Signer`](../../src/causeway/authority/signer.py) | `HmacSigner`, `EcdsaSigner` | One in front of your key service |
| Credentials | [`CredentialBroker`](../../src/causeway/gateway/credentials.py) | `LocalCredentialBroker`, which holds no secrets | One in front of your secret store |
| Judge model | [`SystemOne`](../../src/causeway/contracts/judgment.py) | An offline stand-in, `HostedSystemOne` | A validated model and its card |
| The agent | Python, or the Model Context Protocol | `run.act`, `export_tools` and the sandbox server | A trusted process that starts each run |

In production call `platform.sign_in(token)` for the requester and
each reviewer. Pass that result to `begin` or the approval service.
A hand-built `Principal` has no valid proof. The platform seals the
identity your verifier returns. A verifier that believes a caller's
choice of role puts that lie inside the seal.
[What sign-in must check](take-it-to-production.md#verify-the-person).

**Never give a customer the tenant name `platform`.** It is kept for the people who run the platform.
`platform.begin` refuses it, but the calls that read evidence do not: whoever signs in under that name reads
the events that belong to no tenant, such as the reason for a switch. That reason can be about any of your
tenants. So let your sign-in give this name to operators only, and refuse it where customers choose a name.

## Facts

Start with [the permit lookup](build-a-capability.md#5-answer-the-fact).
The provider's `names` says which questions it answers. Return `None`
for no record. Raise when the system cannot answer. Set `Fact.holds`
to `True` or `False`. Text and numbers raise `ContractViolation` when
constructing the fact. A provider that raises gives no usable answer.

- Use `request.subject` and `request.counterparty`. Consent to tell a cardiologist is not consent to tell an
  employer.
- For an item lookup, `request.resource` is the item. Check it with
  `request.subject` and any `request.parent_resource`.
- `ref` must be something a person can look up later.
- Do not cache longer than the shortest `max_age` that your rules use.
- After a wait the guard checks again. Check ownership and authority in the transaction that makes the change.
- A read must return the actual subject when bound, and the tenant for a multi-tenant app. Copying the request into the result defeats this check. A mismatch on a write can be detected only after the effect.

## Reconcilers

After a timeout, look up the exact key in the system that did the work.
For a list, look up the one item the guard asks about. Never resend it.

| Return | What the guard learns |
|---|---|
| The recovered `CapabilityResult` | The call landed. The result can supply the reference, actual subject, tenant, output and disclosed fields |
| `True` | It landed. The checks get only what was saved |
| `False` | It certainly made no change. A missing entry in a delayed feed cannot establish this |
| `None` | The system cannot tell yet. The key stays held |

Prefer the record. After a timeout the verifier can only confirm what it
can find. Compare the recorded recipient and amount with the request.
A verifier that can look up the key itself may work with `True`.
A bare yes cannot supply a missing reference. Never copy missing fields
from the request.

If the reply arrived but verification timed out, the next check gets the
original `external_ref`, also for a list item. An integer stays an integer,
including zero. Text keeps leading zeros. A yes or no is no reference.
A UUID becomes text, so compare it with text. For other types such as
`Decimal`, use `str()` or `int()` if the conversion preserves the id.
Keep the id within 4,300 characters. Python can set a lower limit for integers.

If the guard cannot keep an id, the verifier sees `None`. It can still
confirm delivery by key. A no stays open until a lookup supplies a usable
id, even across a restart. Fix the handler or lookup and reconcile the
original action. Never resend it. If the handler supplied no id at all,
the verifier's no still stands.

Each pending check asks the reconciler again, even after a person
confirms delivery or the store learns the id. Return every field the
verifier needs. The guard adds the recovered fields to the saved reply.
It reads the pending reply again after the lookup to pick up fields
another check saved while it waited.
An id alone preserves the released output, subject, tenant and disclosure
details. A different id cannot replace the first one. A timeout keeps
the partial reply and leaves the verified count alone. A no from the
verifier with a usable id is final.
Receipts show masked text. Disposal removes the original too.

If a lookup identifies the fields sent, return them in `disclosed`.
The guard records a correction even if delivery was already confirmed.
Leave `disclosed` empty if the system only returns an acknowledgement.
The earlier list stays in force. A reply field can be a receipt number
that the recipient never saw.

If an undo uses a new id, return it on lookup too. A bare `True` can leave
the [undo unclear](../how-it-works/states.md#what-an-undo-changes).

The guard checks a recovered result and verifies the effect before
claiming success. A previous failed check stands. A call known to have
landed can stay [unverified](../how-it-works/states.md#getting-out-of-unknown).
Send that case to an operator.

## The store

Run the examples in a private, empty directory. Keep one Python session.

`SqliteStore(path)` survives restarts, works for several processes on one machine, and makes its file
readable by its owner only. It is not encrypted. Put it on an encrypted disk.

When you move time in a test, give the store and platform the same clock.
The store dates evidence and checks the minimum age for deletion.

This drill uses the bundled shop and a disposable key. Use a fresh directory each time.

```python run
import secrets
from datetime import UTC, datetime

from causeway.authority.signer import HmacSigner
from causeway.sdk import Platform
from causeway.stores import SqliteStore
from causeway.templates.general.app import build

def clock():
    return datetime.now(UTC)

signer = HmacSigner({"drill": secrets.token_bytes(32)}, "drill")
store = SqliteStore("drill.db", clock=clock)
with Platform.build(build(), store=store, signer=signer, clock=clock) as drill:
    drill.store.verify()

```

Give the gate a built platform to check for different clocks.
An app declaration alone cannot show which clock a store uses.

For [more than one machine](../decisions/0018-one-machine.md) you need your own store. `begin_action`
must change everything in one transaction or nothing. It checks the build, votes, switches, end of the run, conflicting
steps, limits and expiry times, including the end of a waiver.
Use the same checks before approval or delivery and in that transaction.
`check_payment` looks for a payment still in doubt. `action_history` finds
[an undo of a cited action](../how-it-works/states.md#what-an-undo-changes)
or a later retry. At proposal store `intent.party` and `subject_tag`.
Index the tenant and the keyed subject tag together. Use `party_key`
from `causeway.contracts.identity` for incoming ids.
Let `actions` filter by `run_id` for reports and by `subject` for open outcomes.
Use the same `address_warnings` check for the packet and the start.
Check that reviewers saw every warning and that nobody behind a warning
approved. Follow the [72 hour rule](build-a-capability.md#which-values-need-protection).
At each write, save the subject, resource and values marked `names_party=True`.
Keep all items of a declared list. The write may later count as an undo.
On a payment, compare every possible id unless marked `names_party=False`.
Use the declarations in the stored intent.
Keep the original start for limits. Record each later list item with
`start_item` before dispatch. Save a count as well as the time. A clock
can give the same reading twice. Bind the list starts to the packet and
check them again when the payment starts. Compare the refusal history
apart from the address warnings.

Return the address flags and both directions of undo declarations from
`address_links(tenants)` at startup. Return one group per served tenant.
For `None`, include all tenants and keep their groups separate.
Include actions with neither flag. A return
can be the only link to its own undo. Pass the tenant's links to
`address_undos` at review and again at start.
Keep these links after disposal. Only the handler can check who owns a
record in another system. It must refuse an undo unless the record belongs
to the bound subject.
Check withdrawals before starting a quotation.
A retry can use the same key for another subject or a new key for the same request.
Check both current and former names.
Keep the order of proposals, including ones that never started. Match returns
before applying the window to [net totals](../how-it-works/decision.md#money-over-time).
Spend the approval, record the start and add its event. Keep the start sequence on
the action. Put everyone whose yes was good at the start into `approvers`, because
a letter may name them. The store cannot lock a record in another system.

A vote against a waiting action closes it in the vote transaction. Implement
`refusal` for repeats in the run and `denials` for the reviewer's history.
Check [earlier noes and the limit](../how-it-works/states.md#after-a-person-says-no)
in the transaction that opens an approval. After a no, two workers acting
for one person cannot both open a request in that scope. Only a vote counts as a no.
Use the signer's `tag` function passed to `use_default_retention` to match records
after disposal. Keep the key outside the store.

Check [name changes](operate-and-handle-incidents.md#renaming-or-retiring-a-capability)
in the start transaction. Reserve the keys in `former_tags` with the current key.
Keep these tags, `request_tag`, `subject_tag` and `undoes` through disposal.
Include former names in limit and review queries. Pass `StartConditions.undo_names`
to `action_history` at start. Use `undo_states` on the related actions.
A principal or tenant limit counts all subjects in scope.
For [settlement](../how-it-works/states.md#getting-out-of-unknown), store the votes
and outcome with their events. Start retention even if the check failed.
Count verified items only. Read the current check in the write transaction.
Once a worker saves a no, a late answer cannot reopen the check or add the item.
In `verify_settled`, a list reply must give the index in the receipt's
`items_done`. A pending check can save its id without changing the count.

Record one `tool.item_done` per action and index. If an append loses its
reply, retry with the same event and reply fields. Return the original
chain link. Refuse a different event or reply for that item.
The built-in stores keep a salted digest in the protected detail to
compare replies after the next item starts. Older events can lack that
digest. If a retry is refused, check the original evidence before acting.

`add_vote` refuses a second yes while the first stands. A no always stands, and so
does the answer to a review after an emergency. A yes stands until it runs out, and its person can take it
back with a no before that. The new vote is added beside the old one, and `approval` returns both.
`Vote.bars` says whether an old vote is in the way. Look at the old votes in the transaction that writes the
new one. A unique key on person and approval is too strict. With `cast_before`, also refuse a vote whose
person has voted since the caller looked.

What a run has read may only grow: `add_run_labels` and `raise_run_class` lose nothing when two processes
write at the same moment, and each sees what the other wrote.

For ordinary outgoing text the guard checks labels and the highest permitted data
class for the destination. A channel name alone means public.
Grant access to each label separately. A higher class alone does not
grant access to all labels. The guard
also checks recent reads by the same person in the same tenant over
24 hours for the same subject. A run about nobody matches either side.
Opening a new run does not clear that history.

Keep working notes local to a task. For a case note or user preference,
`run.remember` uses `memory.keep`. Allow the memory domain explicitly,
limit which runs can use it and require a fact or a vote. The reference
memory holds notes in one process, even with a durable store. Ask that
process to run `memory.forget`. After a restart, keeping the same words
is a new request under today's rules, with a new vote if required. The action history
cannot restore a forgotten note. A pending write can still resume on another worker.

A preference written before a read or after reading only shared pages
can follow the user. After a run reads a subject or resource page,
an action output or a masked value, its notes stay with the run's subject.
This applies even to an unlabelled output.
A parent and its helpers share that restriction.

**Test it before you use it.** Write one function that takes a name and opens the store of that name:
empty the first time, the same data every time after. `run_store_contract` attacks what it opens. It
breaks one condition at a time, and lets two connections do things at the same moment.

```python run
from causeway.conformance import run_store_contract
from causeway.stores import SqliteStore


def open_test_store(name):
    return SqliteStore(f"{name}.db")  # yours: PostgresStore(TEST_DATABASE, schema=name)


print(run_store_contract(open_test_store).as_text())
```

```text output
Store contract of SqliteStore
========================================
25 promises tested, 0 broken.
Not tested: power loss, rows edited behind the store's back, what stays on the disk
after disposal, more than one machine, and other settings than the ones used here.

ok   CW-STO-01  an action, its events and its envelope are stored together or not at all
ok   CW-STO-02  an idempotency key has one holder until it is certain nothing happened
ok   CW-STO-03  an action moves only from the state the caller saw
ok   CW-STO-04  a vote counts once, for exactly what was shown
ok   CW-STO-05  all connections write one chain of events
ok   CW-STO-06  protected detail is kept apart, and each read of it is an event
ok   CW-STO-07  a switch and a run's labels are seen by every connection
ok   CW-STO-08  everything is still there after a restart
ok   CW-STO-09  a start moves the action, spends its approval and adds its event, or does nothing
ok   CW-STO-10  an approval starts the one action it was given for, once
ok   CW-STO-11  a start needs enough votes that are good now, and nobody who says no
ok   CW-STO-12  a switch or the end of the run stops a start, up to the last moment
ok   CW-STO-13  a start is refused when the envelope, a fact or the credential has run out
ok   CW-STO-14  nobody behind a conflicting step on the same resource starts or approves
ok   CW-STO-15  a limit is counted exactly, at the start, over every connection
ok   CW-STO-16  a run that has ended stays ended
ok   CW-STO-17  an approval is open for as long as its action can use it
ok   CW-STO-18  a platform does not start on rules or keys that contradict the evidence
ok   CW-STO-19  disposal removes what is due, keeps what is not, and leaves its trace
ok   CW-STO-20  lists are complete and oldest first, and an unknown id is an error
ok   CW-STO-21  of two that save from one checkpoint of a run, one is told to load it again
ok   CW-STO-22  a yes can be taken back, or renewed once it lapsed, and nothing else
ok   CW-STO-23  no action changes its state without the one event that says so
ok   CW-STO-24  whoever reads the events page by page sees each one once, in order
ok   CW-STO-25  what is open can be listed, with its age, and who else is there is known
```

Use a test database. The names begin with `cw_`, and nothing is cleaned up. The text under each
`FAIL` says what your store let through. What each method promises, and which error it raises, is in
[`contracts/store.py`](../../src/causeway/contracts/store.py).

Pass `--open-store` with the module and function name to conformance.

Let `--app` return the `Platform` that you start. The check `CW-APP-02` accepts your store only if
its class is the one that was tested in this run, and it kept every promise. The release gate takes
`--open-store` too.

**What this does not show.** It cannot cut the power, edit rows behind the store's back, or see what
stays on the disk or in a backup after disposal. Two connections are not two machines. The class is
compared and its settings are not, so open the test store with the same settings as the real one,
above all the isolation level. A race that happens once a year can still get past it.

## Keys

Use `EcdsaSigner` where whoever checks a signature must not be able to make one. It needs the
crypto extra from this repository. The package called `causeway` on PyPI is another project.
For keys that must stay in a hardware
module or key service, supply a `Signer` that calls the service.

Keep `tag_key` secret and stable for the entire life of the store,
including signing key rotations. It protects references to people and
tags the keys that recognise a repeated request. Changing it would
make repeats look new. A durable store refuses a different tag key.

A store is stamped for its app and environment. Give the sandbox its
own file. Use `shares_store_with` only for deliberate sharing between
apps in the same environment.

## Credentials

The guard asks the broker for a credential when every check has passed, just before the start is written.
The grant is for one capability and one record, and lives for two minutes by default. Your handler receives
it. The agent never does.

Implement `mint` on your own broker. Set `sandbox = False` only for the
site implementation. The grant must match the audience, environment,
resource and request key. Give exactly the capability's invoke scope,
no extra fields and an expiry within 15 minutes. The guard rejects a
mismatch before the handler sees it. A broker with `sandbox = False` starts only with
`environment="production"`, because a sandbox skips checks that real records need.

Do not read passwords from the environment in a handler. The linter reports it as `CWL108`, because
then the capability works even when the guard said no.

## Start the production configuration in a test

This is a **startup test only**. Run it in a private empty folder with
the crypto extra installed. It writes a disposable store. The example
verifier knows one test session. The broker and judge deliberately
refuse every call. A successful start does not show those services work.

```console run
$ causeway init desk | sed -n 1p
wrote desk/README.md
$ causeway gate --app desk.app:build --skip policy --skip evidence --proof release.json > gate.txt

$ sed -n 1,2p gate.txt
PASS desk: declarations and guard; handlers not run
  profile general; left out: policy, evidence
```

Start Python in the folder containing `desk`. Keep this session for the remaining examples. First see what is missing.

```python run
from desk.app import build, staff
from causeway.errors import ProfileViolation
from causeway.sdk import Platform

try:
    Platform.build(build(), environment="production")
except ProfileViolation as problems:
    print(problems)
```

```text output
desk cannot start under general:
- production: in production a person comes from a sign-in: pass sign_in=YourVerifier()
- production: a release proof is missing: run `causeway gate --app ... --proof release.json` on this build and pass release='release.json'
- production: a site credential broker is required: implement Broker.mint in production.py from `causeway init` and pass credentials=YourBroker()
- the store does not survive a restart; use SqliteStore or your own
- the offline judge is a test stand-in, whatever name it is given; pass judge= and name a validated judge model
```

Use the factory that the starter wrote. It passes the services and
the proof to `Platform.build`. In a deployment load persistent keys
from your key service. Never generate replacements on restart.

```python run
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

from desk.production import Broker, production
from causeway.authority.ecdsa import EcdsaSigner
from causeway.registry.models import ModelCard, ModelCatalog, Validation
from causeway.stores import SqliteStore

now = datetime.now(UTC)
token = secrets.token_urlsafe()
caller = staff("agent-1", "care_agent")


class TestLogin:
    def verify(self, supplied, *, now):
        if supplied != token or now >= caller.authenticated_at + timedelta(minutes=5):
            raise ValueError("unknown or expired test session")
        return caller


class DisconnectedBroker(Broker):
    def mint(self, **request):
        raise RuntimeError("no test credential service")


class DisconnectedJudge:
    model_id = "review"
    def ask(self, state, questions):
        raise RuntimeError("no test judge")


card = ModelCard(
    id="review", version="1", provider="internal",
    serves=frozenset({"review-1"}), max_call_tokens=20000,
    validation=Validation("example-digest", 100, "Review team", now.date(), now.date()),
)
private, public = EcdsaSigner.generate()
platform = production(
    build(), store=SqliteStore("desk.db"),
    signer=EcdsaSigner(active_key_id="one", private_key=private, tag_key=secrets.token_bytes(32)),
    credentials=DisconnectedBroker(), sign_in=TestLogin(),
    judge=DisconnectedJudge(), judge_model_id=card.id, catalog=ModelCatalog([card]),
    release=Path("release.json"),
)
print(platform.environment, platform.sign_in(token).id)
```

```text output
production agent-1
```

The validation here is invented. The platform checks the fields and
dates. It does not fetch a report. Have a reviewer compare its digest,
sample size and results to the card. Check what data the provider
may receive, where and under which agreements.

## The judge model

Give the client a token ceiling and pass it through to the provider.
Return the actual serving name in `ModelReply.served_by`, or in
`JudgmentResult.model` for the judge. A name outside `serves` causes
`model_changed` and the answer is dropped. A provider that changes
behaviour under the same name still needs independent monitoring.

### When a provider fails

Name a stand-in on the card, for example `fallbacks=("writer-b",)`. If the first model times out, raises an
error or gives something that is not a reply, the next one is asked. It has to meet the
same bar: kind, region, agreements, data and validation. The start is refused if it does not.

Your client gets the id of the model that was chosen, so it can call the right provider. Choose a
stand-in from **another** provider, or one outage takes both. Set a timeout in the client.

The first model and each stand-in need a call left in the run. The reservation must fit both
the run and the person's remaining tokens for the UTC day. Without `max_call_tokens` the
reservation is all the run has left. Causeway skips a model that costs too much and tries
the next eligible one.

Each attempt is checked, masked and paid as a call of its own. A failed one costs its whole
reservation, because nobody knows what it used. So after three failures in a row a model is
passed over for a minute, for that tenant and type of client. If all of them are down, a call pays for one failure and not for each model. `instead_of` on `model.called` shows each use of a stand-in.
If the provider answers under a name that the card does not list, nothing else is asked: that is a change
to look at, and not an outage. The judge has no stand-in. Without it the guard refuses.

### What a run may use

Calls reserve tokens before sending. Unknown usage keeps the reservation.
Raise `causeway.errors.NotSent` only when you know no attempt sent the
request. That releases the tokens for the run and the day. The call
still counts. `HostedSystemOne` needs that explicit promise from the client.
A refused connection or a failed name lookup may be the last of several
attempts. An earlier one may have reached the provider.
Count retries and judge calls. A run budget limits one run. The default
`AppSpec.daily` also limits each person in a tenant to 200 runs and
5,000,000 model tokens per UTC day. Set `Daily` explicitly for a service
identity shared by a queue. Set monetary budgets separately.

## Take in a webhook

A webhook is a request from outside that anybody can send. Check its signature on the raw bytes,
before you parse them. The default form is the open Standard Webhooks one.

```python run
import base64, hashlib, hmac, time

from causeway.adapters.webhook import WebhookRefused, Webhooks

secret = "whsec_" + base64.b64encode(bytes(range(32))).decode()  # from the sender, in your key service
billing = Webhooks("billing", [secret])

body = b'{"order": "ORD-1001", "state": "paid"}'  # what the sender does:
sent = str(int(time.time()))
mac = hmac.new(bytes(range(32)), f"evt_1.{sent}.".encode() + body, hashlib.sha256).digest()
headers = {
    "webhook-id": "evt_1", "webhook-timestamp": sent,
    "webhook-signature": "v1," + base64.b64encode(mac).decode(),
}

delivery = billing.receive(headers, body)
print(delivery.json()["order"], len(delivery.key))
try:
    billing.receive(headers, body.replace(b"paid", b"open"))
except WebhookRefused as refused:
    print(refused)
```

```text output
ORD-1001 71
webhook refused
```

- **Pass `key=delivery.key` to `run.act`.** Senders repeat a delivery until you answer. The guard then acts once.
  Open the run with `run_id=platform.run_id_for(delivery.key, principal=..., subject=...)`. A repeat after
  an approval then finds the request that waited.
- **A signature shows who sent it, and not that it is true.** If it says "paid", ask the payment system.
- **The body is text from outside.** Give a model only the fields it needs, with their labels.
- **Answer 401 without a reason.** `refused.detail` is for your log.
- **Give two secrets** while you change from one to the next.
- **A sender with another form** needs `read=`, a function that finds the time, the signed bytes and
  the signatures. The key then comes from the body, because many senders do not sign the id. Two events with the
  very same body count as one. Take the time from the signed bytes. If the sender signs none, say `tolerance=None`. Then only the key stops a repeat.

## Your agent

Export only the tools this run may use. The schema helps the model form
a proposal. The guard still checks each request.

```python run
from causeway.adapters.tools import export_tools

for tool in export_tools([platform.registry.get("order.read")]):
    print(tool.name, sorted(tool.schema["properties"]))
```

```text output
order_read ['customer_id', 'order_id']
```

For a bound list, the schema gives the minimum and maximum length
and requires unique ids. The guard also catches different spellings of
the same id. Integer bounds are numeric. Exact decimals travel as strings,
so read their bounds in the description.

Use `dispatch` for a tool call. It gives the agent a public refusal
or protected result. A result with status `unknown` and code
`outcome_unknown` may have taken effect. Check it before any further action.
For a statement, both the tool adapter and MCP
ignore the tool call id when deciding whether to deliver again.
[Choose a separate reply for the customer](say-something-to-a-customer.md).

### Connect an MCP client

For a sandbox over the Model Context Protocol, examine the generated
`session.json`. It names the person, purpose, workload, capabilities
and subject. A literal `null` subject means `NOBODY`. It cannot call
a tool that binds a subject. Keep the session file and its folder
private. A durable store also needs a stable conversation id and the
actual sign-in time in `authenticated_at`.

Start the server from the folder above the general starter app.

```console
causeway serve-mcp --app starter_app.app:build --session starter_app/session.json
```

Connect the client's pipes to stdin and stdout. Keep stderr separate.
Send one UTF-8 JSON message per line. End each line with a newline.
The server discards an unfinished last line. Once a complete request
has arrived, closing the pipe does not cancel the work.

With protocol version `2025-11-25`, send `initialize`, wait for the
reply and send `notifications/initialized`. Then use `tools/list` and
`tools/call`. With `2026-07-28`, send the version and client capabilities
in `_meta` on each request. Use `server/discover` to see what is available.

Use a fresh JSON-RPC id for each request. If you supply
`_meta["causeway/call-key"]`, use the same text for each attempt at
one action. Omit the key if you have none. A literal `null` is invalid.
Without a key, the same tool and arguments identify the action within
the session. For `needs_approval`, wait for approval and repeat the call.

The starter keeps its store in memory. To recognise repeats after a
restart, keep the same durable store, signing key and session.
If the process stops during delivery, the record can still say `started`.
Treat a lost reply as uncertain. [Check the record](operate-and-handle-incidents.md#unknown-outcomes)
before asking for more work. A long reply may omit the output. Follow
the advice in `next`.

A disconnect leaves a live session open. Its lifetime runs from sign-in,
even while the client is silent. With an in-memory store and no sign-in time,
it runs from session start. Only [working time](../how-it-works/delegation.md#the-wait-is-longer-than-the-envelope)
uses the run's time budget.

After expiry, the server refuses tool calls. It checks expiry on a request
and when the stream closes. It ends the run then if no action is `waiting`.
For a new conversation, sign in again with a new session id. To finish a
waiting request, sign in again and reopen the same conversation with its
original id. An explicit `McpServer.close()` ends the run even with approvals
waiting. For a run nobody returns to, see [how to end an abandoned run](operate-and-handle-incidents.md#end-an-abandoned-run).

The file loader constructs a principal. It cannot supply production
sign-in proof. Integrate sign-in in trusted server code before starting
a production run. Run untrusted agent code under a different operating
system account.

## Run a workflow

Use the general starter from the startup test above, this time in a
sandbox. Give each step only the capabilities it needs. Here the first
step reads the order. Only the action id passes to the last step.

```python run
from desk.app import build
from causeway.contracts.identity import WorkloadIdentity
from causeway.sdk import Platform, RunStatus, Step, StepOutcome, Workflow, WorkflowRunner

spec = build()
sample = spec.samples[0]


def lookup(run, state):
    receipt = run.act("order.read", sample.arguments)
    return StepOutcome.go("finish", action=receipt.action_id)


def finish(run, state):
    return StepOutcome.finish(checked=bool(state["action"]))


flow = Workflow("check_order", "1", "lookup", (
    Step("lookup", lookup, edges=frozenset({"finish"}), capabilities=frozenset({"order.read"})),
    Step("finish", finish, terminal=True),
))
with Platform.build(spec) as sandbox:
    run = sandbox.begin(
        principal=sample.principal, purpose=sample.purpose, subject=sample.subject,
        workload=WorkloadIdentity("desk", "1", "sandbox"), capabilities=flow.capabilities,
    )
    result = WorkflowRunner(flow).start(run)
    print(result.status == RunStatus.COMPLETED, result.history)
```

```text output
True ['lookup', 'finish']
```

A step can run again after a wait. Give each effect a stable key.
After approval call `resume(run)` on the same runner. If a statement
needs a protected field from an ended run, read it again in this run
and cite the new action.

## Check each connection

- Turn the fact source off. The action must be refused as `unavailable`, and work later.
- Make the handler time out after the effect. Run it again with the same key. Look in the other system:
  once.
- Turn the judge off. Actions that require its answer must stop. Compiled statements can still work.
- Kill the process in the middle. Start it, run `recover`, then `reconcile`. Send the same call again, and
  look in the other system: once.

[Take it to production](take-it-to-production.md) · [All pages](../index.md)

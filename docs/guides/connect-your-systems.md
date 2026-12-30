# Connect your systems

For application engineers. How do I connect and test the services around one application?

![Identity, order records, keys, grants, model replies and durable state reach different checks. Local defaults leave the site integrations untested.](../charts/site-wiring.svg)

Register the shop's rules and record lookups on the application.
Pass the identity service, signer, credential broker, judge and store to
`Platform.build`. Test each connection with an invented order before you let
a handler, the function that issues the refund, touch real records.

Use the general starter to trace a refund. The shop answers whether the
order is returnable. The reviewer decides whether to approve. The shop
records each refund and can find it later by key.
The examples below run locally.

Use the crypto extra from this repository for the startup exercise.
**The package called `causeway` on PyPI is another project.**

## Establish who is asking

Give [Platform.build](../../src/causeway/sdk/platform.py) a
[SignInVerifier](../../src/causeway/contracts/identity.py). Its
`verify(token, now=...)` checks your session at the supplied time and
returns a `Principal`, the person or service asking to act. Obtain the permanent id, tenant, roles, entitlements,
strength and actual authentication time from your identity service.
Reject expired sessions. A verifier that accepts a role from the request
lets the caller choose who may vote.

Pass the permanent id in [its canonical form](../how-it-works/doors.md).
Use composed Unicode, single spaces between words, ordinary hyphens and
straight apostrophes. Access uses the exact spelling. When counting voters
or separating duties, Causeway folds case and treats Turkish I, i, İ and ı
as one letter. Your directory must keep lookalikes in different alphabets
apart. They remain distinct ids.

In a production configuration use `platform.sign_in(token)` for both
requester and reviewer. Give the result to `begin` or the approval service.
The platform seals the returned identity with a key local to that instance.
Sign in again after a restart. A principal constructed by hand, or one
with an edited role, fails the [proof check](../../tests/test_platform_start.py).

**Never give a customer the tenant name `platform`.** Reserve it for
operators when provisioning tenants and in your verifier. `begin` refuses
it. Evidence for the platform itself can include reasons for switches
affecting other tenants. A reader under that name can reach platform
events. Check [evidence access](../how-it-works/evidence.md) separately.

Have the host supply `WorkloadIdentity` for the service running the agent.
Only set `attested` when the deployment has checked the image. At `begin`
name the purpose, subject and allowed capabilities. Use `NOBODY` only for
work about no particular person. See [delegation](../how-it-works/delegation.md).

## Facts

Register a [FactProvider](../../src/causeway/contracts/facts.py) in
`AppSpec.fact_providers`. Start with the
[permit lookup](build-a-capability.md#5-answer-the-fact).
Give each fact name one owner. Let the provider read the record for the
tenant and subject in the request. Check the counterparty and requested
fields whenever permission depends on them. An ordinary fact concerns
the action's resource. When the guard [resolves an argument](../../src/causeway/gateway/transaction_guard.py)
with `resolves`, `request.resource` identifies the individual reference. Check its relationship to
`request.parent_resource` when supplied.

| What the source says | What `fetch` returns |
|---|---|
| The order exists and is eligible | A `Fact` with `holds=True` and a reference staff can follow |
| Its return window closed | A `Fact` with `holds=False` |
| No such record | `None` |
| The source timed out | Raise an exception so the caller can distinguish an outage |

Use [answer](../../src/causeway/gateway/facts.py) for a current observation.
It binds the answer to the question and uses `request.at`. For cached
data preserve the original observation time. A future observation cannot meet the condition.
Set `max_age` on the condition or `expires_at` on the fact if old answers
must lapse. Without either, [the freshness check](../../src/causeway/contracts/facts.py)
sets no age limit. The guard asks again before using an approval.
Check ownership and the remaining balance inside the transaction that changes
the order. A fresh fact cannot lock the shop's database.

Declare general questions separately. A tenant-wide permission says
nothing about this order. List a fact in `covers_amount` only if the
provider checks the requested amount. See the
[extension reference](../reference/extensions.md) for the checks to run.

## Reconcilers

A reconciler looks up an earlier operation. If the shop accepts the refund
and the reply is lost, look up the **same key** in the shop. Use the key
the handler received on the intent (the checked request). The guard turns
the caller's key into a tag before passing it to the handler.
Never issue a second refund to find out.

| Reconciler answer | What the guard learns |
|---|---|
| A recovered `CapabilityResult` | Delivery and the fields you could recover |
| `True` | Delivery alone. The verifier may still need to look up the key. |
| `False` | The source confirms no effect. Return this only if the answer is final. A delayed feed cannot establish it. |
| `None` | The lookup adds no evidence. An existing reply can still let the verifier settle the check. |

These answers describe the lookup. A negative lookup after an earlier
reply can leave a conflict for a person to resolve. A verifier checks
whether the recorded effect matches the request. [Result recovery tests](../../tests/test_guard_results.py)
show how it can settle a pending check even when the lookup has no answer.

Compare the recorded order, recipient and amount with the intent. Never
fill a missing field from the request. For a read, a bound subject must
come from the record. A multi-tenant application must also return the
record's tenant. A mismatch can stop disclosure. On a write the change
may already have happened.

### When the verifier timed out

Return the reference and all fields the verifier needs on every lookup.
The [guard](../../src/causeway/gateway/transaction_guard.py) can ask again
even after a person confirmed delivery. The first valid reply is saved before
the verifier runs. The verifier sees that reply again, and never a mix of
two. The saved output may already be masked. A lookup supplies the fields only
if no reply was kept. After that it is separate evidence, and a different id or a
different list of sent fields
[holds the action for a person](../how-it-works/states.md#getting-out-of-unknown).

Use a short `external_ref`. In [CapabilityResult](../../src/causeway/registry/capability.py)
an integer keeps its type, including zero. Text keeps leading zeros.
A UUID becomes text. A Boolean is unusable. The receipt returns a screened
text reference or `None`, even when the verifier saw an integer.
If the guard loses an invalid reference, the verifier receives `None`.
A negative answer then leaves the check open for a lookup to supply
the missing id, as long as the lost reply left no output or report either. If the handler gave no reference at all, a negative check stands.
An unanswered check and a failed check need different
[follow-up](../how-it-works/states.md#getting-out-of-unknown).

Use `disclosed` for fields actually sent. Leave it empty on lookup if
the system only acknowledges delivery. The first report then
stands, also if it left something out. Give `disclosed` as a tuple of names.
A single text is no report. If an undo created a new id, return it too. A bare confirmation
can leave [the undo unclear](../how-it-works/states.md#what-an-undo-changes).

## The store

Use a private empty folder. The default `MemoryStore` disappears when
closed. [SqliteStore](../../src/causeway/stores/sqlite.py) keeps a local
file that processes on one machine can share. It contains sensitive
arguments and packets. Use an encrypted volume. Give a simulated clock
to both store and platform.

This sandbox drill creates a disposable file. Discard it after the drill.
The keys here live only in this Python session.

```python run
import secrets
from datetime import UTC, datetime

from causeway.authority.signer import HmacSigner
from causeway.sdk import Platform
from causeway.stores import SqliteStore
from causeway.templates.general.app import build

def clock():
    return datetime.now(UTC)

signer = HmacSigner({"drill": secrets.token_bytes(32)}, "drill", tag_key=secrets.token_bytes(32))
store = SqliteStore("drill.db", clock=clock)
with Platform.build(build(), store=store, signer=signer, clock=clock) as drill:
    drill.store.verify()

```

Give the gate a built platform so it can compare clocks. A declaration
alone tells it nothing about the store in use. Separate sandbox and
production stores. For deliberate sharing within an environment, name the
original application in `shares_store_with`.

For more than one machine, supply a [Store](../reference/store.md) backed
by a database with the required transactions. A start must check the
conditions, spend approval, reserve limits and record the start together.
Test a replacement with `run_store_contract` and a factory that opens fresh
connections to the same data for each name. Use disposable databases.
Pass that factory with `--open-store`. The [contract tests](../../tests/test_conformance_stores.py)
compare classes. Match the deployment's isolation settings yourself.
Exercise [backup and restore](backup.md) separately.

## Keys

Use [EcdsaSigner](../../src/causeway/authority/ecdsa.py) to separate the
ability to check signatures from the ability to make them. Supply a
[Signer](../../src/causeway/authority/signer.py) backed by your key service
if private keys must stay there.

Load the same secret `tag_key` on every start for the life of the store.
It protects subject references and identifies repeated requests. Changing
it could make old work appear new. A durable store refuses the mismatch.
When rotating signing keys, retain verification keys for older signatures.
See the [rotation tests](../../tests/test_signer.py).

## Credentials

Implement [CredentialBroker.mint](../../src/causeway/gateway/credentials.py).
Use `sandbox=False` for the site broker. The sandbox refuses such a broker.
The local broker creates references without holding real secrets.

A grant gives the handler permission to call one operation. The guard
requests it before committing the start. Issue a grant
with a secret reference and an expiry within 15 minutes. Match
the requested audience, environment, record and idempotency key. Give
only the capability's invoke scope. You may narrow the fields. A wider
grant or one already expired fails before the handler sees it. Raise if
your service cannot supply a grant. The grant check does not establish
whether `secret_ref` points to a usable credential. Test resolution in
the handler.

Have the external service enforce that scope. A handler that reads a
standing password can act outside these checks. The
[source linter](../../src/causeway/lint/source.py) flags some such reads
as `CWL108`. Review client libraries and process permissions too.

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

Start Python in the folder containing `desk`. Keep this session open.
First see what is missing.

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
- production: missing review queue reader rule: pass can_read_packet=site_rule accepting reader, queue and tenant
- production: in production a person comes from a sign-in: pass sign_in=YourVerifier()
- production: a release proof is missing: run `causeway gate --app ... --proof release.json` on this build and pass release='release.json'
- production: a site credential broker is required: implement Broker.mint in production.py from `causeway init` and pass credentials=YourBroker()
- the store does not survive a restart; use SqliteStore or your own
- the offline judge is a test stand-in, whatever name it is given; pass judge= and name a validated judge model
```

Use the [factory](../../src/causeway/templates/production.py) that the starter wrote. It passes the services and
the proof to `Platform.build`. In a deployment, load persistent keys
from your key service. Never generate replacements on restart.

```python run
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

from desk.production import Broker, production
from causeway.authority.ecdsa import EcdsaSigner
from causeway.registry.models import ModelCard, ModelCatalog, ModelKind, Validation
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
    id="review", version="1", provider="internal", kind=ModelKind.SYSTEM_ONE,
    serves=frozenset({"review-1"}), max_call_tokens=20000,
    validation=Validation("example-digest", 100, "Review team", now.date(), now.date()),
)
private, public = EcdsaSigner.generate()
platform = production(
    build(), store=SqliteStore("desk.db"),
    signer=EcdsaSigner(active_key_id="one", private_key=private, tag_key=secrets.token_bytes(32)),
    credentials=DisconnectedBroker(), sign_in=TestLogin(),
    can_read_packet=lambda reader, queue, tenant: False,
    judge=DisconnectedJudge(), judge_model_id=card.id, catalog=ModelCatalog([card]),
    release=Path("release.json"),
)
print(platform.environment, platform.sign_in(token).id)
try:
    platform.sign_in("wrong-session")
except ValueError as error:
    print(error)

```

```text output
production agent-1
unknown or expired test session
```

The validation here is invented. The platform checks the fields and
dates. It does not fetch a report. Have a reviewer compare its digest,
sample size and results to the card. Check what data the provider
may receive, where and under which agreements.

The [proof check](../../src/causeway/sdk/release.py) accepts some skipped
parts. This exercise skipped policy comparison and evidence checks.
It also left handlers untested. Keep the unsigned proof with the reviewed
build and record what you tested separately.

## The judge model

Give the judge a catalogue entry and return the actual serving name in
`JudgmentResult.model`. An ordinary completion client gets the chosen
model id and token ceiling. Enforce that ceiling and report the serving
name in `ModelReply.served_by`. If an otherwise valid reply reports a name
outside the card's `serves` list, the [gateway](../../src/causeway/gateway/model_gateway.py)
discards it with `model_changed`. The request has already
left the gateway. See [judgment](../how-it-works/judgment.md).

### When a provider fails

Set timeouts in the client. A completion can try a declared stand-in
after an outage. A serving-name mismatch stops that path. The judge has
no automatic stand-in. Test a request that requires its answer with the
judge disconnected. See the [fallback tests](../../tests/test_model_fallback.py).

### What a run may use

Set limits on calls and on tokens (units of model input and output).
Unknown usage keeps the reservation. Raise [`NotSent`](../../src/causeway/errors.py)
only when you know no attempt left the client, including retries.
That releases the tokens but still costs a call.
Check [how the gateway charges for timeouts](../how-it-works/model-budget.md)
before choosing a shared queue identity. All its runs draw on the same
daily allowance within the tenant.

## Take in a webhook

Keep the raw bytes. A verified message can prompt a fresh lookup.
Give retries the same delivery key. Try the
[signed webhook exercise](signed-webhook.md) with a stale claim.

## Your agent

Export just the tools the run may use. Continue in the startup session.

```python run
from causeway.adapters.tools import export_tools

for tool in export_tools([platform.registry.get("order.read")]):
    print(tool.name, sorted(tool.schema["properties"]))

platform.close()
```

```text output
order_read ['customer_id', 'order_id']
```

Pass the tool name, arguments and stable call key to
[dispatch](../../src/causeway/adapters/tools.py). The schema helps a
client construct a request. The guard validates the arguments against
the capability. Dispatch keeps a tool call number local to its run.
Reusing the same call key in another run can create a new refund. A result marked
`unknown` may have changed the outside system. Stop and investigate.
Keep customer wording in a [statement](say-something-to-a-customer.md).

### Connect an MCP client

Use the [Model Context Protocol (MCP) pipe guide](mcp-over-a-pipe.md) to separate JSON-RPC message
ids from call keys and finish a waiting request after approval.

## Run a workflow

Give each step just the capabilities it needs. Use a stable key for
each write because a step may run again. The
[workflow exercise](../how-it-works/runtime.md) pauses for review and
resumes with a fresh handle.

## Check each connection

- Try a valid order, a different customer's order and a fact service
  outage. Only the valid order should reach review.
- Withhold the grant after approval. Confirm that the handler never ran.
- Lose a reply after a write. Check the outside key, reconcile the
  original action and compare the shop's total with the expected refund.
- Stop a worker mid-call. Follow [recovery](../how-it-works/crash-and-recovery.md)
  and check the open actions before letting another worker continue.

[All pages](../index.md) · [Next, test the release](take-it-to-production.md)

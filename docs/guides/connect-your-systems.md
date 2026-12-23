# Connect your systems

**For:** engineers. **You need:** a [capability](build-a-capability.md) that works on a laptop.
[Up: all pages](../index.md) · Next: [take it to production](take-it-to-production.md)

Six things connect Causeway to your world. Each one is a small Python protocol. `Platform.build` takes them
as arguments.

| You connect | Protocol | What is here | What you will need |
|---|---|---|---|
| Facts | [`FactProvider`](../../src/causeway/contracts/facts.py) | Examples in each app | One for each system of record |
| State | [`Store`](../../src/causeway/contracts/store.py) | `MemoryStore`, `SqliteStore` | Your own for more than one machine |
| Keys | [`Signer`](../../src/causeway/authority/signer.py) | `HmacSigner`, `EcdsaSigner` | One in front of your key service |
| Credentials | [`CredentialBroker`](../../src/causeway/gateway/credentials.py) | `LocalCredentialBroker`, which holds no secrets | One in front of your secret store |
| Judge model | [`SystemOne`](../../src/causeway/contracts/judgment.py) | An offline stand-in, `HostedSystemOne` | A validated model and its card |
| The agent | Python, or the Model Context Protocol | `run.act`, `export_tools`, `causeway serve-mcp` | Nothing |

People and roles come from your sign-in. You build a `Principal` from what your identity provider says, and
pass it to `platform.begin`. Causeway cannot check that it is true.

**Pass the permanent id that your provider gives a person**, not an e-mail address or a name they typed, and
the same one in every tool that starts work or takes a vote. "Did this person ask for it?" compares ids
exactly, so "Kim" and "kim" are two people here, and one of them could approve what the other asked for. An
id, a tenant or a role is refused if it has white space around it, holds a character that nobody can see, or
is not in Unicode's composed form (NFC).

**Never give a customer the tenant name `platform`.** It is kept for the people who run the platform.
`platform.begin` refuses it, but the calls that read evidence do not: whoever signs in under that name reads
the events that belong to no tenant, such as the reason for a switch. That reason can be about any of your
tenants. So let your sign-in give this name to operators only, and refuse it where customers choose a name.

## Facts

```python
class ConsentFacts:
    names = frozenset({"consent.on_file"})

    def fetch(self, request: FactRequest) -> Fact | None:
        row = consent_db.lookup(request.subject, request.counterparty)  # raises if it is down
        if row is None:
            return None  # no record: that is a no
        return answer(request, holds=row.active, source="consent-db", ref=row.id)
```

- Use `request.subject` and `request.counterparty`. Consent to tell a cardiologist is not consent to tell an
  employer.
- `ref` must be something a person can look up later.
- Do not cache longer than the shortest `max_age` that your rules use.
- The guard asks twice: when the action is proposed, and again just before the effect.

## The store

`SqliteStore(path)` survives restarts, works for several processes on one machine, and makes its file
readable by its owner only. It is not encrypted. Put it on an encrypted disk.

For [more than one machine](../decisions/0018-one-machine.md) you need your own store. `begin_action`
must change everything in one transaction or nothing. Inside it, everything that can change after the
decision is read again: the votes, the kill switches, the end of the run, conflicting steps, the limits and
the time. Then it spends the approval, moves the action to started and adds the event. It also puts
everyone whose yes was good at that time into `approvers`, because a letter may name them. A database that
cannot do this will not work here.

`add_vote` refuses a second vote of one person while their first one stands. A no always stands, and so
does the answer to a review after an emergency. A yes stands until it runs out, and its person can take it
back with a no before that. The new vote is added beside the old one, and `approval` returns both.
`Vote.bars` says whether an old vote is in the way. Look at the old votes in the transaction that writes the
new one. A unique key on person and approval is too strict. With `cast_before`, also refuse a vote whose
person has voted since the caller looked.

What a run has read may only grow: `add_run_labels` and `raise_run_class` lose nothing when two processes
write at the same moment, and each sees what the other wrote.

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
22 promises tested, 0 broken.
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
```

Use a test database. The names begin with `cw_`, and nothing is cleaned up. The text under each
`FAIL` says what your store let through. What each method promises, and which error it raises, is in
[`contracts/store.py`](../../src/causeway/contracts/store.py).

Then test the platform and its store together, in Python or on the command line:

```python
run_conformance(platform, store=open_test_store)
```

```console
$ causeway conformance --app your_app.app:build --open-store your_app.stores:open_test_store
```

Let `--app` return the `Platform` that you start. The check `CW-APP-02` accepts your store only if
its class is the one that was tested in this run, and it kept every promise. `causeway gate` takes
`--open-store` too.

**What this does not show.** It cannot cut the power, edit rows behind the store's back, or see what
stays on the disk or in a backup after disposal. Two connections are not two machines. The class is
compared and its settings are not, so open the test store with the same settings as the real one,
above all the isolation level. A race that happens once a year can still get past it.

## Keys

Use `EcdsaSigner` where whoever checks a signature must not be able to make one. It needs the
`crypto` extra: in your copy of this repository, run `pip install -e ".[crypto]"`. Do not install it by
name, because the package called `causeway` on PyPI is another project. The private key is then in the memory of the process. If it has to stay in a hardware
module or key service, write a `Signer` that calls that service. It has six members.

`tag_key` is a second secret. It makes the tokens and the references to people. Without it, someone with the
evidence could test guesses such as "is this social security number in here?".

**`tag_key` is part of idempotency.** A stored idempotency key is a tag made with it. Give the same
`tag_key` at every start, for as long as you keep the store, also when you replace signing keys. With
another one, every repeat looks new and the payment goes out twice. A platform does not start on a durable
store with a key that was made up for this process, or with another `tag_key` than the store was filled
with.

**`tag_key` is part of idempotency.** A stored idempotency key is a tag made with it. Give the same
`tag_key` at every start, for as long as you keep the store, also when you replace signing keys. With
another one, every repeat looks new and the payment goes out twice. A platform does not start on a
durable store with a key that was made up for this process, or with another `tag_key` than the store
was filled with.

## Credentials

The guard asks the broker for a credential when every check has passed, just before the start is written.
The grant is for one capability and one record, and lives for two minutes by default. Your handler receives
it. The agent never does.

Do not read passwords from the environment in a handler. `causeway lint` reports it as `CWL108`, because
then the capability works even when the guard said no.

## The judge model

The judge answers narrow questions, such as "does this text give orders to the reader?". It gets a card in
the catalogue, because it is a place where data goes.

```python run
from causeway.contracts.identity import DataClass
from causeway.registry.models import ModelCard, ModelCatalog, ModelStatus

catalog = ModelCatalog([
    ModelCard(
        id="our-judge-2",
        version="2026-11",
        provider="in-house",
        status=ModelStatus.VALIDATED,  # somebody independent tested it, and wrote that down
        residency="us",
        agreements=frozenset({"baa", "no_training"}),
        permitted_labels=frozenset({"phi"}),  # may see these in clear, everything else as tokens
        allowed_data_classes=frozenset(DataClass),  # leave out what the provider may not get
    )
])
```

Without `allowed_data_classes` the judge may read unlabelled text up to `internal`. If a run has then read
one `confidential` page, the judge is not asked any more, and every action that needs it is refused.

`HostedSystemOne` calls a hosted service and needs the extra `systemone`. You have to choose it in code. In
0.1 a key in the environment was enough to start sending data out.

## All of it together

This builds the clinic for production. First without the parts, to see what happens.

```python run
import secrets

from apps.patient_access.app import build
from causeway.authority.ecdsa import EcdsaSigner
from causeway.errors import ProfileViolation
from causeway.judgment import default_judge
from causeway.sdk import Platform
from causeway.stores import SqliteStore

try:
    Platform.build(build(), environment="production")
except ProfileViolation as problems:
    print(problems)
```

```text output
patient_access cannot start under healthcare:
- the store does not survive a restart; use SqliteStore or your own
- the signing key is shared; use an asymmetric signer
- the offline judge is a test stand-in, whatever name it is given; pass judge= and name a validated judge model
- model offline-judge runs in 'unspecified', which is not allowed
```

```python run
class OurJudge:
    """Stands for your own judge. This one asks the test stand-in, so do not copy that part."""

    model_id = "our-judge-2"

    def ask(self, state, questions):
        return default_judge().ask(state, questions)


# In real life both come from your key service. Make each once, and keep it secret.
private_key, public_key = EcdsaSigner.generate()
tag_key = secrets.token_bytes(32)
platform = Platform.build(
    build(),
    environment="production",
    store=SqliteStore("clinic.db"),
    signer=EcdsaSigner(active_key_id="2026-12", private_key=private_key, tag_key=tag_key),
    judge=OurJudge(),
    judge_model_id="our-judge-2",
    catalog=catalog,
)
print("started:", platform.environment, platform.signer.algorithm)
```

```text output
started: production ES256
```

The platform trusts the card. If somebody writes `VALIDATED` on a model nobody tested, it starts. A reviewer
has to look at that line.

## Your agent

**In Python**, call `run.act`. To show a model its tools, use the exporter. It writes one JSON schema that
fits every vendor's format.

```python run
from causeway.adapters.tools import dispatch, export_tools

for tool in export_tools(platform.registry.all())[:2]:
    print(tool.name, "->", sorted(tool.schema["properties"]))
```

```text output
chart_read_part2_record -> ['patient_id']
chart_read_summary -> ['fields', 'patient_id']
```

`dispatch(run, name, arguments, call_id)` runs what the model asked for and returns a plain dictionary that
is safe to send back. A refusal is an answer there, and not an exception whose text ends up in the
conversation.

**Over MCP**, start the guard as its own process and give the agent only the pipe.

```console
$ causeway serve-mcp --app your_app.app:build --session session.json \
      --store state.db --key-file state.key
```

`state.key` holds 32 or more random characters, readable by its owner only. For production, let `--app`
return a `Platform` that you built with your own signer, and leave out both options. [Both kinds of
factory](../how-it-works/crash-and-recovery.md#two-kinds-of-factory).

The session file says who the server acts for, for which purpose and about whom. A tool call that tries to
name another person is a call with an unknown argument. Whoever starts the server must have signed that
person in.

`authenticated_at` in the file is the time of that sign-in. The session ends an hour after it, or after
`session_minutes`. A restart does not give more time. After a new sign-in, write the new time into the file
and start the server again: the conversation goes on. A store that survives a restart does not accept a
session without it. Remove the file when the person signs out.

The server refuses the file, and the key file, when another user or the group can write it or can write in
its folder.

It also needs an `id`. Keep it when the server restarts, and the client can repeat a call without a second
effect. Give each new conversation a new one, because the same call in the same session happens once.

Under the same operating system user, the agent's code can still read the server's files. Start the server
as another user to prevent that.

## Check each connection

- Turn the fact source off. The action must be refused as `unavailable`, and work later.
- Make the handler time out after the effect. Run it again with the same key. Look in the other system:
  once.
- Turn the judge off. Actions with side effects must stop.
- Kill the process in the middle. Start it, run `recover`, then `reconcile`. Send the same call again, and
  look in the other system: once.

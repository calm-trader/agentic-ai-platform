# Level 4: crash and recovery

**Level 4 of 4.** One part of [one action](3-one-action.md), in full.
[Up: all pages](../index.md)

![A timeline with four points where the process can die. Before the start is written, nothing happened. Between start and outcome, the action is unknown and the other system is asked. After the outcome, it happened once.](../charts/l4-crash.svg)

## The rule behind it

**"Started" is written before the effect, in the same transaction that spends the approval and takes the
limit.**

If the process dies at A, there is no "started", so nothing happened. If it dies at B or C, there is a
"started" and no end. The guard cannot tell B from C, so it calls the outcome unknown.

## After a restart

```python
platform.guard.recover()  # once, before you take new work
for status in (ActionStatus.UNKNOWN, ActionStatus.UNVERIFIED):
    for record in platform.store.actions(status=status):
        try:
            platform.guard.reconcile(record.intent.action_id)
        except NotExecuted:
            ...  # certain: it did not happen
        except OutcomeUnknown:
            ...  # still open: a person has to look in the other system
```

What `recover` does depends on where the action stood:

| It was | After `recover` | Why |
|---|---|---|
| `proposed` | `denied`, and the key is free | It never started, so nothing happened |
| `waiting` | `waiting` | The approval is in the store. A person can still decide |
| `started` | `unknown`, and the key stays taken | The handler may have finished its work |
| `unverified`, `unknown` | The same | Only the other system knows. That is what `reconcile` is for |
| Ended | The same | |

Call it once, when no other process is running actions. Otherwise it would call a running action unknown.

`reconcile` asks your system: did you see this key? [What the answers do](states.md#getting-out-of-unknown).

## Two kinds of factory

On the command line, `causeway reconcile` does the loop above. `--app` names a function, and there are two
kinds:

| The function returns | You write | Good for |
|---|---|---|
| An `AppSpec`, by custom `build` | `causeway reconcile --app your_app.app:build --store state.db --key-file state.key --recover` | A laptop. The command makes a platform around it, with the store and the key that you name |
| A `Platform`, by custom `live` | `causeway reconcile --app your_app.app:live --recover` | Everything real. It brings its own store and keys. `--store` and `--key-file` are then an error |

The idempotency key that reaches the store and your payment system is made with the signer's secret,
`tag_key`. If that changed with a restart, the same request would look new and could run a second time. So a
platform does not start on a durable store with a key that was made up for this process. `openssl rand -hex
32 > state.key && chmod 600 state.key` makes one for a laptop.

Real systems need `live`:

```python
def live() -> Platform:
    return Platform.build(
        build(),
        environment="production",
        store=SqliteStore("state.db"),
        signer=EcdsaSigner(
            active_key_id="2026-12", private_key=key_service.private(), tag_key=key_service.tag()
        ),
        ...
    )
```

You may rotate the signing key. Keep `tag_key` the same for as long as a request could be repeated.

A run's budget is stored before each piece of work is charged, so a restart does not refill it. Two tool servers on
one session file share one budget, because each adds what it used to the number in the store. A workflow has
one worker. If a second one resumes it, the first one stops at the next thing it is charged for, and gets back
what is on file. A workflow does not finish while something a helper started is `unknown`. It is `blocked`
until you `reconcile` that action. A workflow
step that is run again must ask for the action it was waiting for. If it does not, the run fails with
`left_waiting` and the action is closed.

## Try it

This handler sends a payment, and then the connection breaks.

```python run
from datetime import UTC, date, datetime

from causeway.contracts.identity import (
    AuthStrength,
    Principal,
    PrincipalKind,
    WorkloadIdentity,
)
from causeway.contracts.risk import RiskTier
from causeway.errors import OutcomeUnknown, PolicyDenied
from causeway.policy.pack import PackKind, PolicyPack, Rule, RuleEffect
from causeway.profiles import load_profile
from causeway.registry.capability import (
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
)
from causeway.sdk import AppSpec, Platform, UseCase

bank: dict[str, str] = {}  # what the bank has really received, by key


def send(intent, grant):
    bank[intent.idempotency_key] = intent.resource
    raise TimeoutError("sent, and then the line broke")


pay = Capability(
    id="invoice.pay",
    version="1",
    owner="Accounts",
    domain="accounts",
    summary="Pay one invoice",
    risk_tier=RiskTier.R2_REVERSIBLE_WRITE,
    arguments=(ArgumentSpec("invoice", ArgumentType.STRING, "Invoice", pattern=r"INV-\d+"),),
    bindings=ArgumentBindings(resource="invoice"),
    handler=send,
    irreversible=True,
    verifier=lambda intent, result: intent.idempotency_key in bank,
    reconciler=lambda intent, key: key in bank,
)
app = AppSpec(
    name="accounts",
    profile=load_profile("general"),
    use_case=UseCase("AI-7", "Pay invoices", "Head of Accounts", "standard", date(2099, 1, 1)),
    capabilities=(pay,),
    domain_packs=(
        PolicyPack(
            name="accounts",
            version="1",
            kind=PackKind.DOMAIN,
            owns_domains=frozenset({"accounts"}),
            rules=(
                Rule(id="pay", effect=RuleEffect.ALLOW, capabilities=frozenset({"invoice.pay"})),
            ),
        ),
    ),
)
platform = Platform.build(app)
clerk = Principal(
    "clerk-1",
    PrincipalKind.HUMAN,
    "example-firm",
    frozenset({"clerk"}),
    auth_strength=AuthStrength.MULTI_FACTOR,
    authenticated_at=datetime.now(UTC),
)
run = platform.begin(
    principal=clerk, workload=WorkloadIdentity("accounts", "1", "laptop"), purpose="internal_operations"
)

for attempt in (1, 2):
    try:
        run.act("invoice.pay", {"invoice": "INV-7"}, key="INV-7")
    except (OutcomeUnknown, PolicyDenied) as problem:
        action_id = problem.action_id
        print(f"attempt {attempt}: {problem}. The bank has {len(bank)} payment")

receipt = platform.guard.reconcile(action_id)
print("after asking the bank:", platform.store.action(action_id).status, receipt.result_class)
```

```text output
attempt 1: outcome_unknown. The bank has 1 payment
attempt 2: outcome_unknown. The bank has 1 payment
after asking the bank: succeeded success
```

The second attempt did not pay again, although nobody knew yet whether the first one had worked.

## What is tested

A test starts a real process, kills it after the effect and before the receipt, opens the store again and
finds one effect: [`test_store_processes.py`](../../tests/test_store_processes.py) and
[`test_guard_crash.py`](../../tests/test_guard_crash.py).

## What you must bring

- A `reconciler` that asks the other system by key. Without one, an unknown action stays unknown until a
  person settles it with that system, and `reconcile` cannot close it.
- A target system that remembers the key. If it cannot, search for the effect by its content, and answer
  `None` when you are not sure.

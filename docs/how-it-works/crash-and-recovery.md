# Level 4: crash and recovery

**Level 4 of 4.** One part of [one action](3-one-action.md), in full.
[Up: all pages](../index.md)

![A timeline with four points where the process can die. Before the start is written, nothing happened. Between start and outcome, the action is unknown and the other system is asked. After the outcome, it happened once.](../charts/l4-crash.svg)

## One rule makes it work

**Write "started" before the effect, in the same transaction that spends the approval and takes
the limit.** Everything else on the chart follows from that.

If the process dies at A, there is no "started", so nothing happened. If it dies at B or C, there
is a "started" and no end. From the inside, B and C look the same, and guessing would be wrong half
the time. So the guard does not guess.

## After a restart

```python
platform.guard.recover()          # once, before you take new work
for record in platform.store.actions(status=ActionStatus.UNKNOWN):
    platform.guard.reconcile(record.intent.action_id)
```

`recover` turns every action that was left at "started" into `unknown`, and closes the ones that
never started. Call it once, when no other process is running actions. Otherwise it would call a
running action unknown.

`reconcile` asks your system: did you see this key? [What the answers do](states.md#getting-out-of-unknown).

On the command line: `causeway reconcile --app your_app.app:build --store FILE --key-file FILE --recover`.

The key has to last as long as the store. A run's budget is stored before each piece of work is
charged, so a restart does not refill it. A workflow step that is run again must ask for the action it
was waiting for. If it does not, the run fails with `left_waiting` and the action is closed.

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

A test starts a real process, kills it after the effect and before the receipt, opens the store
again and finds one effect:
[`test_store_processes.py`](../../tests/test_store_processes.py) and
[`test_guard_crash.py`](../../tests/test_guard_crash.py).

## What you must bring

- A `reconciler` that asks the other system by key. Without one, an unknown action stays unknown
  until a person settles it with that system, and `reconcile` cannot close it.
- A target system that remembers the key. If it cannot, search for the effect by its content, and
  answer `None` when you are not sure.

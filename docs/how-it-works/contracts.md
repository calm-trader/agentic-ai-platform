# What identifies an action

For builders and auditors. What has to stay the same for a vote, repeat or receipt to match?

The key finds an earlier request. A vote covers the exact proposal and
what the reviewer saw. The receipt identifies the decision used at start.

![A scoped key locates a request and a tag tests the submitted values. A vote covers the action and packet, while a receipt names the decision used at start.](../charts/action-identity.svg)

A clerk asks for the full fee back on a withdrawn permit. The network
drops the reply. The clerk needs to find the original payment. A
supervisor needs to know whether their vote covers that payment.
Those questions use different comparisons.

This page follows the [permit exercise](../guides/build-a-capability.md)
in a sandbox.

## Follow the fee

The clerk submits a permit number, an applicant id and an amount.
A **digest** is a fingerprint of a set of values. It lets a later
check tell whether those values have changed.
The [guard](../../src/causeway/gateway/transaction_guard.py) restores
any tokens, validates the arguments against the capability and derives
an `ActionIntent`. The tool declaration maps each argument to a job. The permit is the
resource to change, the applicant is the person concerned and the
decimal value is the amount. The
capability fixes the currency to USD. There is no separate amount
argument to policy.

| Record | What must match |
|---|---|
| [Fact request](../../src/causeway/contracts/facts.py) | The office answers a specific question about this tenant, requester, purpose, tool, applicant, permit, amount and currency. The digest also covers recipient, fields, labels and any parent resource. Observation time is checked separately. |
| [Policy decision](../../src/causeway/contracts/policy.py) | The engine names the action digest, rules, duties, policy version and its own decision id. The caller cannot submit an allow decision. |
| [Approval](approvals.md) | The supervisor sees the real amount and the fee on file. The signed vote binds the approval id, action digest and packet digest. |
| [Action record](../../src/causeway/contracts/store.py) | The store keeps the intent, signed delegation, normalised submitted form and tags, the values used for comparison. While waiting it also keeps the decision reference, obligations and signals needed for resume. |
| [Receipt](../../src/causeway/contracts/action.py) | Match the action id and digest, build and run. Follow the decision id to the fresh decision at start. The earlier decision that sent the clerk to a supervisor has its own id. |

A fact that the permit exists says little about the fee. The permit
provider checks the applicant, withdrawal, prior refund, currency and
full fee. When paying, the office checks ownership, withdrawal, prior refund
and amount again. The tool fixes the currency.

## Which request holds the key

An **idempotency key** is the caller's stable name for one intended
write. Keep it across retries. The guard makes a keyed tag, a value
that can be compared without exposing the original key. It covers
the key, gateway audience (app and environment), tenant, capability
and requester id. Another
clerk can use the same spelling independently. The office still needs
its own rule against refunding a fee twice.

For an ordinary write the [repeat check](../../src/causeway/gateway/transaction_guard.py)
asks two more questions.

1. Does the **request tag** match? It covers capability name, purpose
   and arguments as submitted through `Capability.as_written`. Equivalent
   amounts can share a spelling. An ordered list keeps its order.
   The [vault](../../src/causeway/protect/vault.py) substitutes keyed
   identities for known tokens. Typing a guess for a hidden value
   cannot confirm it by matching the token.
2. Does the subject match? The guard compares the subject directly
   or uses a saved tag after disposal. It also checks declared former
   capability names. Changing the version alone does not make a new
   request.

These comparisons apply to ordinary submissions. An exact repeat with
[tokens](data.md) can also match the saved form in its own run before
restoring the values. The run can resume a pending call directly by id.

A different request under a held key conflicts. Only the proposing
run can resume its waiting action. For a successful refund, another
run can learn that it happened without receiving the old output.

A read takes no write key. A matching read waiting under the same
run, principal, limits and emergency declaration can resume, but a finished read must be requested
again. See [which states keep a key](states.md).

### Try a repeat and a conflict

Start with the original `permits.py` and `permits.json` in the permit
exercise folder. Use a fresh Python process so the sample office has
no payments yet. The example compares the approval item with the
receipt without printing the applicant's record.

<!-- after: ../guides/build-a-capability.md -->

```python run
from datetime import UTC, datetime
from permits import GOOD, build, office, signed_in
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import WorkloadIdentity
from causeway.errors import ApprovalRequired, PolicyDenied
from causeway.sdk import Platform

app = Platform.build(build())
refund = "permit.refund_fee"
run = app.begin(
    principal=signed_in("clerk-1", "permit_clerk"),
    workload=WorkloadIdentity("permits", "1", "sandbox"),
    purpose="customer_service", subject=GOOD["applicant"],
    capabilities=frozenset({refund}),
)
try:
    run.act(refund, GOOD, key="fee")
except ApprovalRequired as wait:
    reviewer = signed_in("supervisor-1", "permit_supervisor")
    item = app.approvals.look(wait.approval_id, reader=reviewer, reason="check the fee")
    print(item.packet.amount_display)
    app.approvals.vote(
        approval_id=item.approval_id, approver=reviewer, outcome=DecisionOutcome.APPROVED,
        packet_digest=item.packet_digest, now=datetime.now(UTC),
    )

paid = run.act(refund, GOOD, key="fee")
print("Matched approval", paid.action_digest == item.action_digest, "verified", paid.verified)
again = run.act(refund, GOOD | {"amount": "80.00"}, key="fee")
print(again.result_class, "same action", again.action_id == paid.action_id)
try:
    run.act(refund, GOOD | {"amount": "81"}, key="fee")
except PolicyDenied as refusal:
    print("Changed fee", refusal.public_code)
print("Payments", len(office.payments))
```

```text output
80.00 USD
Matched approval True verified True
duplicate same action True
Changed fee invalid_request
Payments 1
```

## Which proposal did the supervisor approve?

The [effect](../../src/causeway/contracts/action.py) includes the
capability and version, validated arguments, purpose, tenant, principal,
bound values, requested fields and declarations about destinations
and named parties. Its unsalted digest could disclose a guessed value.
Keep it out of public evidence.

The **action digest** adds the run id, build and a fresh random value
called a salt. A new proposal can describe the very same effect and
still need a new vote. The packet has its own digest because a change
to what the supervisor sees matters too.
[Tests for moved votes and changed amounts](../../tests/test_action_digest_binding.py)

## Which spelling counts?

[Canonical encoding](../../src/causeway/canonical.py) sorts object keys
and sets, represents decimals as strings and converts timestamps to UTC.
It preserves the exact text being signed. An accent composed
of two characters can look like a single character while producing
different signed bytes.

[Identity comparisons](../../src/causeway/contracts/identity.py) serve
different purposes.

- `one_spelling` joins equivalent Unicode accents for selected keys,
  including the scoped write key. It leaves case intact.
- `same_subject` requires exact equality for access.
- `party_key` groups totals and warnings. Case variants and extra
  leading zeros in digit groups can count together. `person_key` folds
  case and width for reviewer comparisons but keeps leading zeros.
  Neither comparison grants access to a different subject.

## What the handler receives

For a single payment the [broker](../../src/causeway/gateway/credentials.py) issues a
`CredentialGrant` before start. The guard checks audience, environment,
resource, scoped key, permission to invoke just this capability and
an expiry within fifteen minutes. The broker can narrow the allowed
fields. After start the handler receives the intent and grant with the
deciding people and any approved preview. Pass the key downstream.
For a [list](lists.md) the grant before start covers the first item.
Later items get separate grants.

The guard checks subject and tenant when the write returns them.
A mismatch leaves the result unverified. Otherwise the guard calls
the capability's verifier. The permit verifier matches the keyed office payment against
the permit, applicant, amount and external reference. Check the receipt's
result class and `verified` value. An absent receipt can mean an
[interrupted call](crash-and-recovery.md).

## Who may read the reason

A detailed refusal could reveal that a private record exists. The
[public codes](3-one-action.md#what-the-agent-is-told) group failures.
A rule can disclose detail to a direct caller. The [tool adapter](../../src/causeway/adapters/tools.py)
still withholds that explanation from the agent. A changed fee in the
example causes an internal `KeyConflict`. The direct caller gets
`PolicyDenied` with `invalid_request`.

Check the operator's role in your app before calling
[Platform.why](../../src/causeway/sdk/platform.py) with the action id,
reader and reason. The service checks the reader and tenant. It records the protected read. A refusal
can happen before a proposal exists, and a storage failure can leave no recorded
reason. An empty search cannot establish success.

[All pages](../index.md) · [Check a waiting approval](approvals.md) · [Trace the evidence](evidence.md)

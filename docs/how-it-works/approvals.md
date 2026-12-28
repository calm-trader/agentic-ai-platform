# Approval for one build

For builders, operators and auditors. When can the guard spend a vote on this build?

For a refill, the worker must match the build that proposed the action. It needs enough live votes and a fresh check of the order.

![An identical build can use live votes after fresh checks. A worker with changed handler source stops the same waiting action before it can start.](../charts/approval-build.svg)

A build identifies the code and declarations loaded by a worker.
If another worker takes over, compare builds before relying on the
prescriber's vote. **Approval is spent only at a successful start.** These are
[tested cases](../../tests/test_guard_last_moment.py).

## What the reviewer should see

The [guard](../../src/causeway/gateway/transaction_guard.py) asks
for review when policy requires it or an [address warning](parties.md)
applies. Before asking, it checks the run and available limits.
For payments it also checks for conflicting open payments. A favourable check here reserves no money.

The [decision service](../../src/causeway/human/decisions.py) prepares
an `ApprovalItem`. The store saves it together with the move to
`waiting` and the request event. Keep these parts distinct on the screen.

- **Request.** Show the registered summary, capability and version,
  requester, purpose, actual arguments, numeric bounds, destination
  and amount when present. Compare them with the record preview.
  A refill preview includes how many remain.
- **Evidence.** Display the policy explanation, facts and references,
  fields that could leave, rounded model scores, detected link hosts
  and relevant reading history.
  Surface earlier refusals, open outcomes, address changes, emergency
  reasons and skipped facts where present.
- **Agent note.** Treat it as the agent's account. A note that says
  “unchanged” cannot establish that the prescription still matches.

The queue lists requests in the reader's tenant, the organisation
they serve. Each entry includes the requester id. A request can remain
listed after its deadline until the guard closes it. Your application must
restrict who can list requests and who may see the clear values. Call `approvals.look` with the signed-in reader and a
reason. The service checks the tenant and records the look before
returning the packet. That event cannot prove that someone read it.

## Who counts

Use the tool's [ApprovalRequirement](../../src/causeway/contracts/human.py)
for the queue, accepted roles and **quorum**, the number of distinct
people who must agree. Dual control means at least two people must agree. When
review is required and the capability has no requirement of its own,
the [fallback queue](../../src/causeway/human/decisions.py) is `platform-review` and the role is `platform-approver`.

A voter must be a person in the same tenant who holds a required role
and has recent proof of multi-factor authentication. The requester cannot vote.
For an ordinary approval the service excludes people behind conflicting
steps or relevant address changes listed on the request. By default it
also excludes people whose ids occur in the action. A new conflict after
the packet was prepared can still stop the start.

For example, `decider_arguments` can exempt a field naming the manager
meant to decide. It cannot be the subject, resource or destination, or
have a `resolves` check. The same id in the subject still excludes that
manager. Use `named_may_decide` only for accidental overlap between
identifier systems. It leaves the requester and conflict checks intact.
[Which names count](parties.md)

The [store](../../src/causeway/stores/_sql.py) limits yes votes per
person across queues in the tenant. The current requirement sets
`max_per_hour`, which defaults to 60. A no remains possible at the limit.

## What the vote signs

A digest is a fingerprint of the packet contents. Pass the digest
from the packet the reviewer saw to `approvals.vote`.
Use a trusted clock for `now`. The service requires a recorded opening by
that voter since their last vote. It rejects a different packet digest
or, for an ordinary approval, a different build.

The platform signs the [vote body](../../src/causeway/contracts/human.py).
It includes the approval id, [action and packet digests](contracts.md),
outcome, reviewer id, qualifying roles, decision and expiry times and
a salted digest of the reason. The signature is the platform's record
of the vote. The reviewer signs in through your identity service.

## Which clock applies

| Check | Time that matters |
|---|---|
| Requester's [signed delegation](delegation.md) and any required fresh sign-in | The proposal time for a waiting action. The guard checks the original signature again. |
| Reviewer's sign-in | At vote time, within the composed policy's `step_up_max_age_seconds`. |
| Ordinary request | Four hours by default, measured from the guard's proposal time, including time spent preparing the packet. No answer by expiry leaves no usable approval. |
| Ordinary yes | Thirty minutes from the vote by default, capped by the request deadline. All needed votes must be live together. |
| Facts and grant | Facts must hold on recheck. The store checks that the facts and credential are still in date at start. |

The [service defaults](../../src/causeway/human/decisions.py) and
[platform wiring](../../src/causeway/sdk/platform.py) set these clocks.
While the request remains open, reopen the same packet and renew a
lapsed yes. Both votes remain on file. The voter counts once. A voter
can also reopen it and change a yes to a no while the request is live
and unspent. One no ends that request. [Renewal tests](../../tests/test_people.py) ·
[Refusal history](states.md#after-a-person-says-no)

An [emergency review](decision.md#emergencies) judges earlier work.
A reviewer who voted on the original action cannot decide it.
The review can cross builds. It closes on one no or enough yes votes. An answer after the deadline
still counts. The review cannot authorise a start.

## What changed in the deployment

[CodeDigest](../../src/causeway/registry/code.py) combines app and
registry declarations, source files, installed distribution versions
and the Python version. It includes callback names, Python files under
callback roots and `code_roots`, local imports it can follow and files
listed in `prompts`. A change in another part of the app can therefore
invalidate a vote even when the refill arguments are identical.

The digest is computed at platform build time. Keep that deployment
fixed. It cannot describe everything a callback will do. For example,
a closure can read changing data, a dynamic import can escape discovery
and a package version does not establish its file contents. List extra
source roots and prompts explicitly. Production mode requires readable
Python source for callbacks. [Build coverage tests](../../tests/test_code_digest.py)

| Question | Where to check |
|---|---|
| Is this the proposing build? | Compare `intent.build` with `platform.code_digest.all`. A worker with a different build marks the queue entry stale and refuses an ordinary vote. Resuming there can close the action as stale. |
| Can this worker still start effects? | The store checks the [release of the rules](../guides/releases.md). An overlap cannot transfer a vote between builds. |
| What passed before startup? | The [release proof check](../../src/causeway/sdk/release.py) compares the supplied gate results and build details. It grants no permission for a particular request. |

## What can still stop a matching build

After a restart, use the same durable store and keep the [keys](../../src/causeway/authority/signer.py)
needed to verify earlier signatures. Keep the tag key stable. Only the
run that proposed this action can resume it.

On resume the [guard](../../src/causeway/gateway/transaction_guard.py)
checks the capability version and list binding. It verifies vote signatures
and digests and counts live voters. If approval is pending, the action
waits without a fresh fact check. Once approved, the guard checks conflicts.
For an ordinary tool, a change to the fields offered for release or to the preview stops
the request. The [credential broker](contracts.md#what-the-handler-receives) can
still narrow the fields. Compiled statements must
still render the same words.

The guard gathers fresh facts and applies policy with the saved signals.
A new duty, stronger quorum, loss of a previously accepted role from
the approval rule or a newly skipped fact can each stop the action. The
guard does not query the employer's directory for each voter again.

Finally [the store](../../src/causeway/stores/_sql.py) reads its clock
under the lock. It checks the unspent item, live quorum, conflicts,
switches, release, limits and deadlines. A new address warning can
still stop payment. On success it spends the approval and records
the start. The action row holds the ids of the voters whose approvals
counted. The handler must still compare the approved preview at the point of change.

[All pages](../index.md) · [Follow a refill](3-one-action.md) · [Investigate a missing result](crash-and-recovery.md)

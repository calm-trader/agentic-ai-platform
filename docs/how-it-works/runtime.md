# Continue a run

For application engineers and operators. How does a run continue the right step after a wait or restart?

![Running, waiting and blocked runs can re-enter the saved step. Completed, failed and cancelled runs cannot resume, even if an action still needs investigation.](../charts/run-states.svg)

A run groups work for a person or service. An action is a
particular request inside it. A refund can be waiting for approval while
the worker handling the run is gone. Record the **run id** and any
**pending action id**. After checking the action, rejoin the run and resume
the workflow. The runner starts the saved step from the beginning.

## Decide where to resume

| What the run says | What the operator should establish |
|---|---|
| `waiting` | If there is an approval id, check the [review packet and votes](approvals.md). A retryable refusal can also pause the run. Check the failed service before retrying. |
| `blocked` | For an unknown outcome, reconcile the action against the outside record. For an expired [token](data.md), check the pending action first. A new proposal may need another read of the source. |
| `running` | Find the worker. If it died, inspect outstanding actions before restarting. The checkpoint can precede the external change. |
| `completed`, `failed` or `cancelled` | Stop the workflow here. Check any unresolved [action](states.md) separately. |

The [runner](../../src/causeway/runtime/workflow.py) accepts any resumable
state without first proving the problem has cleared. It can pause again.
Your service schedules the next attempt.

## Put the wait inside a step

Use a workflow when the application knows the possible next steps.
A step names the operations (capabilities) it may request. Its outgoing
edges list the steps it may choose next. The graph rejects a missing start, duplicate ids,
unknown targets and unreachable steps. A step with no exits must be
terminal, meaning it can finish the run.

Try this with the [general starter](../../src/causeway/templates/general/app.py).
The example has one refund per run. Its key identifies that refund and stays
the same on each entry, even after a restart. Use a different business key for a distinct
refund. Save the action id so another step can refer to it.

```python run
from dataclasses import replace

from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import WorkloadIdentity
from causeway.errors import ContractViolation
from causeway.sdk import Platform, Step, StepOutcome, Workflow, WorkflowRunner
from causeway.templates.general.app import build, staff
from causeway.templates.general.facts import Shop

shop = Shop()
spec = build(shop)
order = next(s for s in spec.samples if s.capability == "refund.issue")


def refund(run, state):
    receipt = run.act("refund.issue", state["request"], key=state["return_id"])
    return StepOutcome.go("finish", action=receipt.action_id, verified=receipt.verified)


def finish(run, state):
    return StepOutcome.finish(needs_check=state["verified"] is not True)


flow = Workflow("returns", "1", "refund", (
    Step("refund", refund, edges=frozenset({"finish"}), capabilities=frozenset({"refund.issue"})),
    Step("finish", finish, terminal=True),
))
platform = Platform.build(replace(spec, workflows=(flow,)))
worker = WorkloadIdentity("returns", "1", "sandbox")
run = platform.begin(
    principal=order.principal, purpose=order.purpose, subject=order.subject,
    workload=worker, capabilities=flow.capabilities,
)
paused = WorkflowRunner(flow).start(
    run, initial={"request": order.arguments, "return_id": "return-A"},
)
print(paused.status, paused.history, bool(paused.pending_approval_id), len(shop.refunds))
```

```text output
waiting ['refund'] True 0
```

Keep this Python session open. The store and shop here live in memory.
A reviewer checks the order and amount, then votes on that packet. The
test supplies the vote. A fresh handle on this same platform takes up the run.
A separate process would need shared records.

```python run
reviewer = staff("reviewer", "refund_approver")
item = platform.approvals.look(
    paused.pending_approval_id, reader=reviewer, reason="check the refund amount",
)
platform.approvals.vote(
    approval_id=item.approval_id, approver=reviewer, outcome=DecisionOutcome.APPROVED,
    packet_digest=item.packet_digest, now=platform.clock(),
)
handle = platform.rejoin(
    paused.run_id, principal=staff("agent-1", "care_agent"), workload=worker,
)
done = WorkflowRunner(flow).resume(handle)
print(done.status, done.history, len(shop.refunds))
print(done.data["action"] == paused.pending_action_id, done.data["needs_check"])

try:
    WorkflowRunner(flow).resume(handle)
except ContractViolation:
    print("Cannot resume a completed run")
platform.close()
```

```text output
completed ['refund', 'refund', 'finish'] 1
True False
Cannot resume a completed run
```

History counts entries. The refund step ran again from its first line.
The two Boolean values show that the action id matched and the verifier
confirmed the refund. A vote alone does not run the handler. The guard still checks the
[conditions for using that vote](approvals.md).

## What a checkpoint saves

A checkpoint is the state the next worker can load. Before the step body runs,
the [runner](../../src/causeway/runtime/workflow.py) charges the step and saves
its id, history, data, budget and owner. The owner includes tenant, principal id,
purpose, subject, capabilities and constraints. Keep data small and
serialisable. Prefer references over customer details. Return updates
through `StepOutcome`. Local variables and the position inside a function
do not survive.

On a wait the runner also saves pending work if there is any.
[AgentRun](../../src/causeway/sdk/run.py) remembers the action id, a digest
of the capability, arguments and key, and digests of earlier successful calls
in the same step.
These fingerprints let the run match a repeat to its pending action and
resume by id. They contain no saved replies.

A step may repeat earlier work on the way there. While the step has a
pending request, it can still read. It cannot introduce an unrelated write.

A crash can happen before the wait is saved. Give every ordinary write
a stable key even when the step looks short. Never send an extra
notification directly from the step. Re-entry could send it again.

## When a worker disappears

Use a [durable store and stable keys](../guides/connect-your-systems.md#the-store).
Check whether the old worker can still finish. Follow
[crash recovery](crash-and-recovery.md) for actions left at `started`.
Once the worker is gone, recovery can mark the outcome unknown.
Reconciliation asks the outside system what happened. Resuming the
graph cannot answer that question. See the
[killed worker test](../../tests/test_guard_crash.py).

Rebuild the application. Have the original caller sign in again.
`Platform.rejoin` uses the saved scope with fresh authority and a
workload supplied by the host. An emergency declaration does not return.
`WorkflowRunner.resume` checks the owner and workflow id and version,
then restores pending work. Keep the matching graph available. Change
its version when you change what a step means. The runner compares version
strings, so reusing a version can conceal changed behaviour.

Each checkpoint replaces only the record that worker last saw. A worker
that loses this race stops at a checkpoint and may return the winner's
`running` state. This is no lock around arbitrary Python or an outside
transaction. See the [concurrent worker tests](../../tests/test_repeats.py).

## What the run can spend

[BudgetLedger](../../src/causeway/runtime/budgets.py) shares counts for
steps, tool proposals, helpers and retrieved chunks through the store.
Re-entry costs another step. A refused proposal can cost a call.
The runner measures active work and pauses the clock during the wait.
A time check cannot interrupt a stuck network call. Set client timeouts.
Use a deadline outside the runner when elapsed time matters.

A tighter ceiling survives a rejoin. The [model budget](model-budget.md)
accounts separately for calls and tokens. Neither gives a price in money.
A helper created by `run.spawn` shares the run id and budget. Inside a
step it also inherits the step restriction. At finish the runner checks
for unresolved helper effects. A helper's uncertain delivery can block
completion even when the parent saw no exception. The runner checks for
`started`, `unknown` and `unverified` helper actions unless a person has
accepted the result.

## Rejoin a manual run

For work without a graph, call `run.keep_budget()` immediately after
`begin` if you will need to rejoin. Keep the run id, business key and next
task in your application. After `rejoin` call `keep_budget()` on the new
handle to keep saving snapshots. No step or pending call is restored for
you. If the store records the start but no checkpoint, rejoin tells the original
caller how many actions wait or remain open and refuses.
Inspect those actions first.

## When a workflow ends

An undeclared edge fails a workflow with `undeclared_edge`. Finishing
from a nonterminal step gives `ended_early`. Do not catch an approval
request and move on. Leaving it open can fail the run with `left_waiting`.

`WorkflowRunner.cancel` calls `run.end`. It cancels a live workflow and
closes waiting approvals. Ending a manual run marks it completed. Work
already started can finish or need reconciliation. Any undo requires its
own action. See the [run tests](../../tests/test_guard_run.py).

[All pages](../index.md) · [Next, handle an abandoned run](../guides/operate-and-handle-incidents.md#end-an-abandoned-run)

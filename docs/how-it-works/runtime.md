# Continue a run

For application engineers and operators. How does a run continue the right step after a wait or restart?

![Waiting and blocked runs can resume. Close a crashed run and begin a new one for the case. Completed, failed and cancelled runs cannot resume, even if an action still needs investigation.](../charts/run-states.svg)

A run groups work for a person or service. An action is a
particular request inside it. A refund can be waiting for approval while
its workflow is paused. Record the **run id** and any
**pending action id**. After a saved pause, check the action, rejoin the run and
resume the workflow. The runner starts the saved step from the beginning.

## Decide where to resume

| What the run says | What the operator should establish |
|---|---|
| `waiting` | If there is an approval id, check the [review packet and votes](approvals.md). A retryable refusal can also pause the run. Check the failed service before retrying. |
| `blocked` | For an unknown outcome, reconcile the action against the outside record. For an expired [token](data.md), check the pending action first. A new proposal may need another read of the source. |
| `running` | Wait for the runner or [close the run after a crash](#when-a-worker-disappears). |
| `completed`, `failed` or `cancelled` | Stop the workflow here. Check any unresolved [action](states.md) separately. |

The [runner](../../src/causeway/runtime/workflow.py) can pause again if the
problem remains. Your service schedules the next attempt. Workers can serve
different runs at the same time. Only one can enter a given checkpoint.

## Put the wait inside a step

Use a workflow when the application knows the possible next steps.
A step names the operations (capabilities) it may request. Its outgoing
edges list the steps it may choose next. The graph rejects a missing start, duplicate ids,
unknown targets and unreachable steps. A step with no exits must be
terminal, meaning it can finish the run. Give each step a collection even
for one choice, such as `edges=frozenset({"finish"})`. A bare string
in `edges` or `capabilities` stops the declaration.

If one part asks for approval, return control to the runner by letting
`ApprovalRequired` pass through. Another new part in the same attempt
hears “one part waits: return from the step”. On resume, an earlier
completed part can still return its receipt.

Try this with the [general starter](../../src/causeway/templates/general/app.py).
The example has one refund per return. Supply its stable return id in the initial data.
Give each distinct refund its own return id. The next step reads the order through its own permission, even on the first run.

```python run
from dataclasses import replace

from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import WorkloadIdentity
from causeway.errors import ContractViolation
from causeway.sdk import Case, Platform, Step, StepOutcome, Workflow, WorkflowRunner
from causeway.templates.general.app import build, staff
from causeway.templates.general.facts import Shop

shop = Shop()
spec = build(shop)
order = next(s for s in spec.samples if s.capability == "refund.issue")


def refund(run, state):
    receipt = run.act("refund.issue", state["request"], part="payment")
    return StepOutcome.go("finish", action=receipt.action_id)


def finish(run, state):
    order_ids = {name: state["request"][name] for name in ("order_id", "customer_id")}
    order = run.act("order.read", order_ids)
    return StepOutcome.finish(paid=order.output["paid"])


flow = Workflow("returns", "1", "refund", (
    Step("refund", refund, edges=frozenset({"finish"}), capabilities=frozenset({"refund.issue"})),
    Step("finish", finish, terminal=True, capabilities=frozenset({"order.read"})),
), case=Case("return", "return_id", "return-@"))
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
print(done.data["action"] == paused.pending_action_id, "paid" in done.data)

try:
    WorkflowRunner(flow).resume(handle)
except ContractViolation:
    print("Cannot resume a completed run")
platform.close()
```

```text output
completed ['refund', 'refund', 'finish'] 1
True True
Cannot resume a completed run
```

History counts entries. The refund step ran again from its first line.
The two Boolean values show that the action id matched and the new order read
returned the amount paid. A vote alone does not run the handler. The guard still checks the
[conditions for using that vote](approvals.md).

## What a checkpoint saves

A checkpoint is the state the next worker can load. Before the step body runs,
the [runner](../../src/causeway/runtime/workflow.py) charges the step and saves
its id, allowed tools, history, data, budget and owner. Every handle on that
run must use only the active step's tools, even on another thread or worker.
When the workflow pauses, that step is no longer active. Outside a workflow,
a manual `run.limited_to(...)` block binds that handle and the current
Python context. Use a workflow to bind workers on other handles.
The owner includes
tenant, principal id, purpose, subject, capabilities and constraints. Keep data small and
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
a stable part even when the step looks short. Never send an extra
notification directly from the step. Re-entry could send it again.

## When a worker disappears

A slow runner looks like a dead one. No second runner can enter a
`running` checkpoint. The requester can call
`WorkflowRunner(flow).cancel(run, reason="request withdrawn")`. An authorised
operator can call `platform.end_run(run_id, person=operator, reason=reason)`.
The same transaction ends the run and closes unstarted requests. No handle,
helper or saved delegation can start work under it. Already started calls
can still deliver late answers. [Investigate uncertain actions](crash-and-recovery.md).

Begin a **new run** with the same
[durable store and stable keys](../guides/connect-your-systems.md#the-store).
A colleague can take over. The tenant, app audience, case kind and exact number
identify the case. Two workflows share work only when the kind and number agree.
An order and a repair can both be number 17. The first effect binds the subject.
A start or read alone leaves the number free. An effect known to have done nothing
also leaves it free. While an effect holds it, keep the original subject.

Every workflow that can change a record declares a case. For example,
`case=Case("request", "request_id", "REQ-#+")` accepts `REQ-12` and rejects
`req-12`, `REQ-012` and extra spaces. Supply the number from the owning system
in `initial["request_id"]`. A `#` matches one ASCII digit, `@` one ASCII capital,
and `#+` a number without a leading zero. Other characters stand for themselves.
Use `D-####` for fixed width numbers such as `D-0012`. Give each kind one form.
The app checks its workflows together. The store remembers the form at the first
start, even if the run only reads. A new form needs a new kind. Keep existing
cases under their original kind to preserve their history.

| What happens again | What the new run does |
|---|---|
| Python, reads, model calls and notes | Start at the first step. Reads ask again. Keep effects behind capabilities. |
| A finished effect | Return status and an id to the requester or a colleague who may read the approval packet. Others learn only that the part is taken and whom to ask. |
| A started or uncertain effect | Block the matching request. Ask the owner to check it if the action id is private. Reconcile before resuming. |
| A review still open in another run | Wait for that run to finish or close. A colleague cannot spend its vote. |
| A closed approval for work that never started | Ask again with fresh checks and approval. |

**After an effect, read the record from its owner.** Give the step a read
capability for just the fields it needs. Call it on the first run and every
new run. The bank example uses `dispute.read` for the amount and dates. Never
pass private effect output or a previous run’s tokens to the next step.

Before the first step, `state.earlier` lists only the prior effect ids this
caller may see. The live key lookup decides each request. It still protects an effect
after disposal of the old checkpoint. A different request under a held key conflicts.

**Keep the case, step id and part stable.** For an effect use
`run.act(..., part="payment")`. List the model’s read tools in the step’s
`tools` and `capabilities`. The model may propose a payment as data. Step code
checks the proposal and calls the named part. A model call id can change at
every retry. The adapter refuses effects in a workflow. Direct calls outside
workflows keep their personal keys.

Inside a step, use `run.spawn` for a helper or call a named part. Starting
another run, opening a new MCP session or driving another workflow there is
refused. Helpers share the run’s time limit. It also applies to direct writes
through `platform.memory.write`.

A step cannot finish the run while an effect it requested remains open or
uncertain, even if it caught the pause. The run stays blocked. For a conflict
check the original request with the case owner. A person’s no covers the part, arguments and
text shown. Correcting the letter under the same id sends it back for review
with the earlier no. Someone without access hears only that the part is taken
and should ask the case owner, whatever amount or text they try.
New work still needs the current worker’s rights, fresh votes and the usual
separation of duties. Changing a step id or part can create a new payment. Settle and account for old keys before
such a migration, including keys from versions that used the run id.

For a saved pause, rejoin with the original owner and matching graph.
`resume` checks the workflow id, version and graph fingerprint. A change
to a bound deadline can change the fingerprint. The winning conditional
save enters the step. See the [runner tests](../../tests/test_workflow_place.py).

## What the run can spend

[BudgetLedger](../../src/causeway/runtime/budgets.py) shares counts for
steps, tool proposals, helpers and retrieved chunks through the store.
Re-entry costs another step. A refused proposal can cost a call.
Calling the guard directly spends the same allowance. Each proposal and
each attempt to finish a waiting action costs one call. Asking by id about
a finished action costs no call. With no calls or working time left, the
caller can still get the status and id, without protected output.
The runner measures active work and pauses the clock during the wait.
When a worker dies, the run pays through its last time update. On
reopening the run alone, the next worker removes abandoned timers.
A second handle leaves a live worker's timer alone. Ending the run
closes any remaining timers without charging for the wait.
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
from a nonterminal step gives `ended_early`. After catching a pause, a step may go on to a step that
reads the record, tells someone or asks for a decision. Another effect on the
same record in this case waits for settlement. A new run lists visible earlier
actions in `earlier` at entry. Open work blocks completion with `work_open`.
After settlement, resume at the blocked step. Its Python code can run again.

`WorkflowRunner.cancel` calls `run.end`. It cancels a live workflow and
closes waiting approvals. Ending a manual run marks it completed. Work
already started can finish or need reconciliation. Any undo requires its
own action. See the [run tests](../../tests/test_guard_run.py).

[All pages](../index.md) · [Next, handle an abandoned run](../guides/operate-and-handle-incidents.md#end-an-abandoned-run)

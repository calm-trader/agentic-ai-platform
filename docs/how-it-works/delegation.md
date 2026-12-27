# Level 4: delegation

![Four boxes inside each other: what a nurse may do, what this run may do, what a helper agent may do, and one action. Each is smaller than the one around it.](../charts/l4-delegation.svg)

A **delegation** is a signed description of what a run may ask for. A helper can ask for less.
It cannot use that delegation to give itself more.

## The envelope

In production, start with a principal from `platform.sign_in`. The platform checks the sign-in
proof and whether the app serves the tenant. The app lists its tenants or chooses `MANY`.

Give `platform.begin` the workload, principal, purpose, set of capabilities and subject. The
platform signs those limits into the run's envelope. Its default lifetime is ten minutes.
Changing a field invalidates the signature.

For a tool session, `session.json` also needs `capabilities` and `subject`. An explicit `null`
there means `NOBODY`. Omitting the field is an error.

## It only shrinks

For each proposal the platform makes a smaller envelope for one capability, once. In the sample
clinic the helper can narrow the purpose. It cannot add the right to request medication.

```python run
from apps.patient_access.app import PHYSICIAN, WORKLOAD, build
from causeway.errors import AttenuationViolation
from causeway.sdk import Platform

clinic = Platform.build(build())
run = clinic.begin(
    principal=PHYSICIAN,
    workload=WORKLOAD,
    purpose="treatment",
    subject="PT-1001",
    capabilities=frozenset({"chart.read_summary"}),
)
helper = run.spawn(
    capabilities=frozenset({"chart.read_summary"}), purpose="treatment.care_coordination"
)
print("helper works for:", helper.delegation.body.purpose)

for wish in (
    {"capabilities": frozenset({"medication.request_refill"})},
    {"capabilities": frozenset({"chart.read_summary"}), "purpose": "marketing"},
):
    try:
        run.spawn(**wish)
    except AttenuationViolation as no:
        print("refused:", no)
```

```text output
helper works for: treatment.care_coordination
refused: delegation: the parent does not hold 'medication.request_refill' and no policy was asked: if needed, add 'medication.request_refill' to capabilities= in Platform.begin and each parent run.spawn
refused: purpose 'marketing' is not a narrowing of 'treatment'
```

Give `platform.begin` constraints for the resources, destinations and data classes the run
needs. A helper cannot widen them. It shares the run's budget and [data marks](data.md).

## Purposes form a tree

A purpose can narrow to one below it. Treatment may become care coordination. Switching to
payment requires a new run. A narrower purpose still needs its own permission.
[How allow and deny rules use the tree](../guides/write-a-policy-pack.md#a-purpose-reads-differently-for-yes-and-for-no)

A workflow step can also name the capabilities it may use. A helper it starts gets at most those.
A refused delegation is recorded as `delegation.rejected`.

## One run, one person

The **principal** is the person doing the work. The **subject** is the patient, customer or
claimant it concerns. A tool that binds a subject cannot act for another patient in this run.

In a run about a patient, an ordinary write or protected read must identify that patient.
Leaving the protected field out of a request does not remove the check. A count alone can
reveal something. Compiled messages without a subject argument and built-in memory actions
take the run's subject.

Choose `NOBODY` for work about no particular person. Such a run cannot call a tool that binds
a subject. It does not get to choose any patient.

## The wait is longer than the envelope

The envelope must have been valid when the action was proposed. A later vote can carry that
one proposal forward. The guard checks the [build](../decisions/0022-approval-for-one-build.md),
votes, preview, facts and policy again. The store checks expiry, switches and whether the run
is still open as it records the start.

| Clock | Default lifetime | When it runs out |
|---|---|---|
| Approval request | Four hours | Propose again for a new decision |
| One yes | Thirty minutes, at most until the request ends | The vote stops counting. The person may renew it while the request is open |

To renew, open the packet and vote again. Both votes stay on record. The person counts once.
A yes may become a no before the action starts. A [no is final for that request](states.md#after-a-person-says-no). A separate
[emergency review](decision.md#emergencies) closes on one no or enough yes votes.

For a run without a workflow, save its state if you will need to rejoin.
Call `run.keep_budget()` immediately after `begin`. Keep the run id.
After a restart, use the same durable store and signing keys.
The original principal signs in again.

```python
run = platform.begin(principal=person, workload=work, purpose="treatment",
                     subject="PT-1001", capabilities=frozenset({"chart.read_summary"}))
run.keep_budget()
run_id = run.run_id

# Later, with the original person's fresh sign-in.
run = platform.rejoin(run_id, principal=signed_in_again, workload=work)
run.keep_budget()
```

Saving is optional because each saved run needs to end before disposal.
Call `run.end()` when finished. Without saved state, check waiting and
open actions before starting again. The evidence of earlier calls still exists.

`platform.rejoin` restores the
purpose, subject, capabilities and constraints from the store. The store keeps the lowest ceilings and the usage
for steps, tools, subagents, retrieved chunks, model calls, tokens and active time.
Opening the same run in another process draws on the same allowance.
The caller can lower the budget. An emergency does not carry over.

Active time counts time inside a run call or tool adapter, including MCP.
The workflow runner counts time while it runs steps. Waiting between calls
for a reviewer or a client costs no active time. Approval and session lifetimes
still run.

[Back to one action](3-one-action.md) · [Where Python permissions end](../threat-model.md)

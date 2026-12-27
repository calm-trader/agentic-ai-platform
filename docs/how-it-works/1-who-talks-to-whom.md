# Level 1: who talks to whom

![The agent and its model sit in an untrusted zone. They can only propose to Causeway. A member of staff starts the run. Causeway talks to your systems, a reviewer and a model provider, and an auditor reads its evidence.](../charts/l1-context.svg)

The person using the app and the person the work concerns can be different. A coordinator signs in.
The run concerns one patient. The agent may propose a refill. Only a prescriber may approve it in
the [sample clinic](../../apps/patient_access/capabilities.py).

## Who can say what

| Participant | What the guard uses | What remains your responsibility |
|---|---|---|
| Sign-in service | A verified identity, tenant, roles and time of sign-in | Check that the person and roles are right |
| Application | The purpose, subject and set of capabilities for this run | Give it only what this job needs |
| Agent and helpers | A proposal and optional note | Treat prompts, documents and model answers as untrusted |
| System of record | Dated answers to specific questions from the guard | Check the actual record, including who owns it |
| Judge | Signals about a proposal | A warning may be wrong. A low score grants no right |
| Approver | A vote on the packet the guard showed | Give the role to someone who can check the request |
| Credential broker | A short-lived grant for the handler | Make the receiving system enforce those rights |
| Handler | A result, possibly a reference from the other system | Do only the work that was approved |

## How a run gets its rights

In production, `platform.sign_in` calls your verifier. The platform attaches proof to the principal
it returns. A principal assembled from a name and roles alone cannot open a run. After a restart,
sign in again.

`platform.begin` checks the tenant and signs a [delegation](delegation.md). Give the run a subject,
or `NOBODY` for work about no particular person. A helper can narrow the delegation. It cannot
change the patient. Calls by helpers and the judge draw on the run's budget.

## Where data goes

A model normally works with tokens for protected values. If cleared to see a value, it may repeat it
in other words. [The data checks](data.md) limit where the run can send information next.

A message to a person is itself an action. The agent can request registered words, quote a reviewed
source or propose text for review. An auditor can follow the [evidence](evidence.md) from the
request to the outcome.

## Where the box ends

As a library, Causeway shares a Python process with your code. If the agent can execute untrusted
code, give the guard its own operating system identity. Keep credentials and network access to
your systems on that side. A tool server alone does not set those permissions. Code inside the
guard's process still has its rights. See the [threat model](../threat-model.md).

[The idea](0-the-idea.md) · [Next, the parts inside](2-the-parts.md)

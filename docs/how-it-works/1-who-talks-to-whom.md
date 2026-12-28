# Who talks to whom
<a name="level-1-who-talks-to-whom"></a>

For evaluators and builders connecting a team’s systems. Whose word does
the application accept at each boundary?

![Staff sign in, the agent proposes and a reviewer votes. An application run uses different paths for model calls, reference search and actions on outside records. The site controls direct access.](../charts/l1-context.svg)

The site vouches for identity. Records supply facts. An agent can
suggest an action and a reviewer can vote. The guard is the code that
decides if the action may start.

At the [sample clinic](../../apps/patient_access/capabilities.py), a [coordinator](../../apps/patient_access/policy.json)
can ask for a refill. A prescriber must review the request.
In the [clinic scenarios](../../apps/patient_access/scenarios.py) the approved
refill goes through. Even a prescriber’s agent cannot change the dose. The [review service](../../src/causeway/human/decisions.py)
rejects a vote from the requester. Give each person their own identity.

## Who can say what

| Participant | What Causeway uses | What the team must check |
|---|---|---|
| Sign-in service | Who signed in, their organisation (tenant), roles and time of sign-in | Staff records and role changes |
| Application | Which service is running, why, for whom and with which tools | Does the job need each right? |
| Agent or helper | Proposed arguments and an optional note | Treat instructions in documents as untrusted |
| Record provider | Dated fact about this request | Record ownership and freshness |
| [Judge](judgment.md) | Model estimates of risk | A plausible answer may be wrong |
| Reviewer | Vote tied to the request and evidence they opened | Authority, independence and time to check |
| Credential broker | Temporary permission for the handler to call your system | Actual rights at the receiving system |
| Handler | Result and any outside reference | Enforce ownership before making a change |
| Auditor | Comparison of evidence with other records | Keep the [anchor](evidence.md) independently |

## How a run gets its rights

In production, [sign-in](../../src/causeway/sdk/platform.py) calls your verifier
and attaches proof to the identity it returns (the principal). A name and roles alone
cannot open the run. Sign in again on a new platform instance.

`Platform.begin` checks the tenant and signs a [delegation](delegation.md)
that limits what the run can do.
Name the patient, or choose `NOBODY` for work about no particular person.
A helper can take fewer tools. It shares the run’s [budget](model-budget.md)
and cannot substitute another patient.

## Where data goes

Reading through a [registered operation](3-one-action.md) passes through the guard.
An uncleared model can receive a token, a stand-in for a protected value.
[Reference search and note recall](knowledge.md) use separate checks.
Search filters pages before matching and returns permitted passages in clear.
An agent can repeat those words, so the run keeps [marks](data.md)
that limit later sends.

The [model gateway](../../src/causeway/gateway/model_gateway.py) checks the
model’s clearance. A cleared model can receive real values. Rejecting its
answer later cannot take the prompt back.

## Where the box ends

Library calls share a Python process. If the agent runs untrusted code,
separate its file and network rights from the guard’s. A
[Model Context Protocol (MCP) pipe](../guides/mcp-over-a-pipe.md) carries requests. It cannot set
operating system permissions. Compare the [deployment choices](../threat-model.md).

[All pages](../index.md) · [The idea](0-the-idea.md) · [Next, the parts inside](2-the-parts.md)

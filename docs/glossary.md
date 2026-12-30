# Glossary

For anyone reading a request, approval or incident report. Which words
tell me who asked, what could run and what the record proves?

![A run gives an agent scope to propose. An early refusal can leave an event without an action row. A stored action may wait or start. A missing receipt alone cannot tell you whether the handler ran.](charts/request-terms.svg)

## Terms

A **run** groups work under one identity. An **action** tracks one
request. A **receipt** records a result. In the [shop example](../src/causeway/templates/general/test_app.py)
a refund in time waits for approval and can then succeed. An order
outside the return window is refused before anyone votes.

A **reason** explains a decision. The vote field `rationale` holds the
voter’s own words about why they agreed or refused. Keep private details
out of it unless the reviewer needs them.

### People and scope

[Follow a delegation](how-it-works/delegation.md) from sign-in to a handler.

| Word | Meaning |
|---|---|
| **Principal** | The [person or service](../src/causeway/contracts/identity.py) acting through the application |
| **Tenant** | The organisation or division to which the work belongs |
| **Subject** | The person the work concerns. The patient can differ from the clerk |
| **Resource** | The particular record involved, such as an order |
| **Purpose** | The registered reason for acting or reading data |
| **Workload** | The service and version the site says are running |
| **Session** | In the [pipe server](guides/mcp-over-a-pipe.md), the identity and limits supplied for a client. A session can span connections |
| **Run** | Work under a run id for a principal, with a chosen subject or no subject |
| **Delegation** | Signed authority for a purpose, tools and limits. It names the receiving service and expires |
| **Attenuation** | Passing on authority with equal or narrower scope |
| **Step-up** | A requirement for stronger, recent authentication |
| **Workflow** | A [graph of steps](how-it-works/runtime.md) with permitted next steps and endings |

### From proposal to start

The [contracts](how-it-works/contracts.md) distinguish the request as submitted
from the intent a reviewer sees.

| Word | Meaning |
|---|---|
| **Proposal** | A request to use a named capability with arguments |
| **Capability** | A registered operation with typed inputs, declared effects and rules for results |
| **Binding** | Which argument supplies a value such as the amount, resource or destination |
| **Touches** | The kinds of change declared by a capability. A read uses `NOTHING` alone |
| **Effect** | A change such as a payment, message or case update |
| **Risk tier** | A classification of potential harm. Declared changes set a [minimum tier](../src/causeway/contracts/risk.py) |
| **Intent** | The guard’s typed account of the proposed operation and its context |
| **Guard** | Code that checks a proposal, controls the start and records what follows |
| **Action** | A stored request about one record, with a state |
| **Digest** | A fingerprint of specified inputs. The [action digest](../src/causeway/contracts/action.py) includes the build and run. A separate tag compares repeat requests |
| **Idempotency key** | A name for recognising a repeat within a [defined scope](how-it-works/states.md#the-key) |
| **Grant** | Short-lived rights issued by a broker for an invocation |
| **Handler** | Application code called with the intent and grant to do the work |

### Decisions and review

Compare the [policy decision](how-it-works/decision.md) with the [vote](how-it-works/approvals.md).

| Word | Meaning |
|---|---|
| **Guardrail pack** | Rules that a domain pack cannot loosen |
| **Domain pack** | Rules for the areas of work a team owns |
| **Fact** | A dated answer to a specific question from a record provider, with a reference |
| **Unless** | A fresh yes that can replace the fact checks it covers in [one rule](../src/causeway/policy/engine.py) |
| **Obligation** | Something required by the decision, such as a disclosure record |
| **Waiver** | A dated `no_person` exception to default review. Other rules can still require a vote |
| **Packet** | The request, facts and other detail presented for a vote |
| **Approval** | Agreement to a specific action on a specific build. Starting spends the approval |
| **Dual control** | A requirement for agreement from distinct reviewers |
| **Break-glass** | A declared emergency with limited exceptions and separate review |
| **Party** | An identity relevant to an [address warning or voter check](how-it-works/parties.md) |

### Data and models

Read [data handling](how-it-works/data.md) before declaring a field open.
See [knowledge](how-it-works/knowledge.md) for shared material.

| Word | Meaning |
|---|---|
| **Label** | A kind of data with its own handling rules |
| **Class** | A sensitivity level. A destination has a ceiling on what it may receive |
| **Mark** | A label or class recorded for a run to restrict later sends |
| **Token** | A stand-in for a protected value. A model token measures usage instead |
| **OPEN** | An output explicitly declared without a label. Detectors can still apply |
| **INSIDE** | The author declares that text stays inside the organisation |
| **MANY** | The app has no tenant list. [Run startup](../src/causeway/sdk/platform.py) still reserves the name `platform` |
| **NOBODY** | The run concerns no particular subject |
| **SHARED** | Reference material shared across tenants without a label, subject or resource |
| **Model card** | Declared model terms, provider names, data permissions and validation details |
| **Daily** | [Run and model token limits](how-it-works/model-budget.md) per tenant and principal per UTC day |
| **Judge** | A service that answers [typed questions](how-it-works/judgment.md) |
| **Signal** | An assessment that can tighten a decision. It grants no rights |
| **Falsifier** | A [question](guides/write-falsifiers.md) where a yes points to a possible error |
| **Model supervisor** | A reviewer that uses model answers to assess a proposal |
| **Board** | An application’s [set of supervisors](how-it-works/verification.md). Code combines their findings |

### Outcomes and words

Check the [action state](how-it-works/states.md) before choosing a
[statement](guides/say-something-to-a-customer.md).

| Word | Meaning |
|---|---|
| **Receipt** | Recorded result and verification status |
| **Verifier** | A capability check on whether a result confirms the intended effect |
| **Unknown** | An action may have happened. Its key stays held |
| **Unverified** | Delivery may be known even though the check failed or has yet to answer |
| **Stale** | A waiting request that can no longer start |
| **Reconciler** | A lookup of the original request in the outside system without repeating the effect |
| **Settlement** | A [person records a finding](../src/causeway/human/decisions.py) about delivery. The system cannot establish how they checked |
| **Compensation** | A separately checked action intended to undo an earlier change |
| **Statement** | Registered words, fixed or tied to an action and outcome. Returning text does not prove delivery |
| **Slot** | A place in a statement filled from a cited action or its receipt |
| **Quotation** | Exact text from a currently reviewed public passage |
| **Report** | A [run summary](how-it-works/reports.md) based on actions, later outcomes and recorded refusals |

### Release and evidence

| Word | Meaning |
|---|---|
| **AppSpec** | Application declarations used to [build the platform](reference/components.md) |
| **Profile** | Shared purposes, labels, rules, retention and deployment requirements |
| **Build** | Declarations, covered sources and versions identified by the code digest |
| **Conformance** | [Checks](reference/checks.md) against declarations and the guard, normally with substitute services |
| **Gate** | Release checks with a report of what ran and which conditions remain open |
| **Release proof** | An unsigned record checked at [production startup](guides/take-it-to-production.md) |
| **Evidence** | [Linked events](how-it-works/evidence.md) about requests, decisions, starts and observed results |
| **Chain head** | The position and hash of the last event at the time of a check |
| **Tag key** | A secret used to make repeatable references without writing the original values in open events |
| **Anchor** | A [signed chain head](../src/causeway/evidence/anchor.py) and time to keep independently |
| **Tamper-evident** | A change can be detected under stated conditions. An anchor covers only its prefix of events |

[All pages](index.md) · [Next, read a run report](how-it-works/reports.md)

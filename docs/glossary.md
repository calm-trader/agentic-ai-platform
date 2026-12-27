# Glossary

| Follow one request | Terms to look for |
|---|---|
| [Open a run](how-it-works/delegation.md) | Principal, tenant, subject, delegation |
| [Decide](how-it-works/decision.md) | Capability, binding, fact, signal, approval |
| [Act or speak](how-it-works/3-one-action.md) | Guard, grant, handler, statement, receipt |
| [Protect data](how-it-works/data.md) | Label, class, token, mark |
| [Find out what happened](how-it-works/states.md) | Key, partial result, reconciliation, evidence |

## Terms

| Word | Meaning |
|---|---|
| **Action** | One stored request, from proposal to outcome. A list is one action with several calls |
| **Anchor** | A signed record of the length and last hash of the event chain, kept elsewhere |
| **Approval** | Agreement by someone other than the requester to one exact action on one build, spendable once |
| **AppSpec** | The application declaration, including tenants, capabilities, statements, rules, facts and workflows |
| **Attenuation** | Passing on the same or fewer rights in a smaller delegation |
| **Binding** | A declaration of which argument holds a subject, resource, destination, amount, currency, selection of fields or list of items |
| **Board** | Several model supervisors whose answers are combined by code |
| **Break-glass** | A declared emergency. Only named facts can be skipped. A separate review follows |
| **Build** | The declarations, Python source files, package versions and Python version identified by the code digest |
| **Capability** | One registered operation an agent may request, such as reading a chart |
| **Class** | A level of sensitivity. A destination's class sets a ceiling on what it can receive |
| **Compensation** | A separate action intended to undo an earlier one. It has its own checks |
| **Conformance** | Tests of the application's declarations and guard, normally with substitutes for external calls |
| **Daily** | The app's limits on runs and model tokens per tenant and principal per UTC day |
| **Delegation** | A signed envelope naming the principal, purpose, subject, allowed tools, constraints and expiry |
| **Digest** | A fingerprint used to compare two pieces of data |
| **Domain pack** | Rules for the domains the pack owns, including any exceptions to default review |
| **Dual control** | Two different people must agree |
| **Effect** | A change outside the run, including a message to a person or a lasting note |
| **Evidence** | The chain of events recording requests, decisions, starts and observed outcomes |
| **Fact** | A dated answer from a system of record to a specific question, with a reference |
| **Falsifier** | A question about one way a claim could be wrong |
| **Gate** | Release checks whose report says whether real handlers ran on a test system |
| **Grant** | A short-lived credential from a broker for a particular invocation |
| **Guard** | Code that checks a proposal, starts an allowed action and records the result |
| **Guardrail pack** | Rules a domain pack cannot loosen |
| **Handler** | Application code that performs the requested operation |
| **Idempotency key** | A name for a request that lets the guard recognise a repeat within the same app, environment, tenant, principal and capability |
| **INSIDE** | An explicit declaration that text stays in the organisation's own systems |
| **Judge** | A model that answers narrow questions about a proposal |
| **Label** | The kind of data a value contains. Two labels can require the same class and still have different rules |
| **MANY** | Explicit choice to serve any tenant |
| **Mark** | The labels and highest class a run saw in clear. Recent marks also restrict related runs |
| **Model card** | A model's declared terms, provider names, data access and validation evidence |
| **Model supervisor** | A model that critiques a proposal |
| **NOBODY** | A run about no particular subject. Tools that bind a subject are unavailable |
| **Obligation** | Something a decision requires, such as approval or a disclosure record |
| **OPEN** | An explicit choice of no label for an output. Detectors still run |
| **Packet** | The guard's account of a request for a reviewer. A vote is tied to the packet |
| **Part done** | Final state `part_done`. Delivery stopped part way through a list. Check verification before reporting a count |
| **Principal** | The identity acting through the application, such as a signed-in clerk |
| **Profile** | Common purposes, labels, rules, retention periods and sources for an industry |
| **Proposal** | The agent's request. It grants no permission |
| **Purpose** | The declared reason for using data or acting, selected from a registry |
| **Quotation** | The exact text of a reviewed public passage identified by a citation |
| **Receipt** | The stored result of an action, including verification and any list counts |
| **Reconciler** | A function that asks the other system what happened to a key without repeating the effect |
| **Release proof** | An unsigned record of the build, policy, gate results and exceptions checked at production start |
| **Report** | One run's actions with their original summaries, current outcomes and recorded early refusals |
| **Resource** | The particular record or object involved, such as an order |
| **Risk tier** | R0 through R5. What the capability touches sets its minimum |
| **Run** | One piece of work for a principal, a purpose and a declared subject choice |
| **SHARED** | Reference material available across tenants, with no label, subject or resource |
| **Signal** | A model's warning or assessment. It can only make a decision stricter |
| **Slot** | A place in a statement filled from one cited action or its receipt |
| **Stale** | A waiting action that can no longer start |
| **Statement** | Registered words for a person, either fixed or tied to one action and outcome |
| **Step-up** | A fresh, stronger sign-in |
| **Subject** | The person the work concerns, such as the patient whose chart a clinician reads |
| **Tamper-evident** | A change can be found under stated conditions. An anchor protects only the history it covers |
| **Tenant** | An organisation or division whose identity scopes a run and its records |
| **Token** | A stand-in for protected data within a run. A model token is a separate unit of usage |
| **Touches** | The declared kinds of effect. A read uses `NOTHING` alone |
| **Unknown** | The action may have happened. The key stays held |
| **Unless** | One record fact that can lift a single require rule's other facts |
| **Unverified** | A check failed or verification is still pending. Delivery may be known |
| **Verifier** | A check that the returned or recovered result confirms the intended effect |
| **Waiver** | A dated `no_person` exception to the default review for one capability |
| **Workflow** | A graph of steps. Code decides which step comes next |

[All pages](index.md) · [Ten rules and their limits](how-it-works/what-cannot-go-wrong.md)

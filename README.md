# Causeway

For managers and engineers. **Who decides whether an AI agent can move money or send records?**
Your team sets the rules. Causeway is a Python framework that checks requests
you route through it. Its guard can refuse, wait for a reviewer or let your code act.

This early version of Causeway is for trials and pilots with invented
data and is not ready for production. It has never run in production.

An agent asks for a refund. The [sample shop](src/causeway/templates/general/policy.json)
requires an open return window and another person’s approval.
The healthcare, banking and government examples apply their own rules to
medical records, wire transfers and benefit decisions.

Your team defines a [typed capability](docs/guides/build-a-capability.md),
an operation that specifies the type of each input, such as text for the order ID
and a decimal number for the amount.
A signed [delegation](docs/how-it-works/delegation.md) says who the agent acts for
and what it may request. A [policy](docs/how-it-works/decision.md) sets the rules
for when an action may start. Causeway records [an event for every change of an action's state](docs/how-it-works/evidence.md).
The shop’s own records show whether the money moved.

![The guard checks the agent’s request against permissions, records, rules and votes. It records the start before calling your handler. The guard answers the app, which returns a public reply to the agent.](docs/charts/architecture.svg)

[Evaluate the design](docs/how-it-works/0-the-idea.md) ·
[Build an app](docs/guides/quickstart.md) ·
[Handle an incident](docs/guides/operate-and-handle-incidents.md) ·
[Audit a run](docs/guides/hand-evidence-to-an-auditor.md)

## Try a refusal

In the sample clinic, a prescriber can approve a refill. Even a physician’s
agent cannot change the dose. Try both with in-memory records.

Use Python 3.11 or newer. From the repository root, run `pip install -e .`
in a virtual environment and start Python.
The package called `causeway` on PyPI is another project.

```python run
from apps.patient_access.app import COORDINATOR, PHYSICIAN, REFILL
from apps.patient_access.scenarios import Clinic
from causeway.adapters.tools import dispatch

clinic = Clinic()
request = clinic.run(COORDINATOR, "treatment", "PT-1001")
refill = {"patient_id": "PT-1001", "prescription_id": "RX-3001", "pharmacy": "pharmacy-harbor"}
pause = clinic.waits(request, REFILL, refill, "refill-1")
clinic.decide(pause.approval_id, PHYSICIAN)
receipt = request.act(REFILL, refill, key="refill-1")
print("Refills recorded", len(clinic.records.refills))

visit = clinic.run(PHYSICIAN, "treatment", "PT-1001")
dose = {"patient_id": "PT-1001", "prescription_id": "RX-3001", "dose": "1000 mg"}
reply = dispatch(visit, "medication_change_order", dose, "dose-1")
print(reply["code"], reply["next"])
```

```text output
Refills recorded 1
not_permitted Do not try this again, and do not look for another way to do it. Tell the person that you cannot do this.
```

The [clinic](apps/patient_access/capabilities.py) records the refill.
It registers no code to change a dose, so even an approval cannot enable it.
Your team decides who may [look up the refusal](docs/guides/operate-and-handle-incidents.md).

To create the sample shop, run `causeway init first_app --profile general`
in an empty folder. The [quickstart](docs/guides/quickstart.md) walks through a refund vote.

## What happens to a request?
<a name="follow-a-decision"></a>

[The guard checks the proposed refund before passing it to the code that pays.](docs/how-it-works/0-the-idea.md)

![The agent supplies an order and amount. The guard checks permission and records the start before the handler receives the request and grant.](docs/charts/proposal-boundary.svg)

[A signed checkpoint covers events up to that point, so an auditor needs separate evidence of a later payment.](docs/how-it-works/evidence.md)

![The checkpoint covers the proposal and decision. It cannot confirm a later result or the current action record.](docs/charts/l4-evidence.svg)

[Approval after a build change](docs/how-it-works/approvals.md) ·
[Recovery after a lost reply](docs/how-it-works/crash-and-recovery.md) ·
[Questions for a model](docs/guides/write-falsifiers.md) ·
[Run reports](docs/how-it-works/reports.md)

## Why separate the decision from the call?

A patient can withdraw permission after a reviewer approves a release.
The [clinic](apps/patient_access/scenarios.py) checks again before sending.
The [store](src/causeway/stores/_sql.py) spends the approval and records
the start together. If the reply is lost, keep the request key and
check the outside record before trying again.

## How to introduce Causeway in your organisation
<a name="how-to-start"></a>
<a name="what-you-build"></a>

Choose one action and name its owner. Have engineers write the handler,
the code that calls your system. Ask the records team how to check a lost
result. Give reviewers time to inspect requests and operators a way to stop
new work. Rehearse these steps in a test system.

## What a guard can promise

Code with direct access to your system can bypass the
[guard](src/causeway/gateway/transaction_guard.py). Its [checks](docs/how-it-works/what-cannot-go-wrong.md)
depend on accurate records, sound review and handlers that do what they declare.
Read the [threat model](docs/threat-model.md) and [deployment responsibilities](docs/guides/what-stays-your-job.md).

The supplied store runs on [one machine](docs/decisions/0018-one-machine.md).
A [release check](src/causeway/cli/check.py) can pass without running your handlers.
[Check what it covered](docs/guides/take-it-to-production.md).

## Three industries, one engine

| Example app | Decision to trace | Scenes |
|---|---|---|
| [Patient access](apps/patient_access/README.md) | [Can records leave after permission is withdrawn?](docs/industries/healthcare.md) | <!-- fact:scenes.patient_access -->10<!-- /fact --> |
| [Client service](apps/client_service/README.md) | [Which approved wire can start under a shared limit?](docs/industries/financial.md) | <!-- fact:scenes.client_service -->9<!-- /fact --> |
| [Benefits casework](apps/benefits_casework/README.md) | [What must happen after a wage match?](docs/industries/government.md) | <!-- fact:scenes.benefits_casework -->7<!-- /fact --> |

## Check the claims

Of <!-- fact:failures.count -->48<!-- /fact --> [reported failures](docs/known-failures.md),
the project judges that its controls would have stopped
<!-- fact:failures.stopped.count -->15<!-- /fact --> before harm,
<!-- fact:failures.part.count -->26<!-- /fact --> in part and
<!-- fact:failures.rest.count -->7<!-- /fact --> not at all.
Run `causeway failures --app apps.patient_access.app:build` to see which checks
apply to the clinic.

The repository collects <!-- fact:tests.count -->10,109<!-- /fact --> tests.
The [conformance catalogue](docs/reference/checks.md) lists
<!-- fact:checks.count -->68<!-- /fact --> checks. Applicability depends on the app.
The core has <!-- fact:dependencies.count -->no<!-- /fact --> required dependencies
outside the Python standard library.

[Design decisions](docs/decisions/README.md) · [Components](docs/reference/components.md) ·
[Review findings](docs/what-the-security-team-found.md) · [All pages](docs/index.md) ·
[Apache 2.0 licence](LICENSE)

# Causeway

![Four inputs go into the guard: a proposal from the agent, a signal from a second model, a fact from your records, and an approval from a person. The guard allows, waits or refuses.](docs/charts/l0-idea.svg)

Causeway is an open source Python framework for teams building AI agents
in healthcare, banking and government. An agent proposes a named action.
The guard checks the caller, the rules and the records. It can refuse,
wait for a person or start the action and record the result.

It is work in progress and has never run in production.

We took <!-- fact:failures.count -->48<!-- /fact --> failures of AI agents that were reported in public and asked where each would have stopped here:
<!-- fact:failures.stopped.count -->15<!-- /fact --> before the harm, <!-- fact:failures.part.count -->26<!-- /fact --> in part,
<!-- fact:failures.rest.count -->7<!-- /fact --> not at all. [The table](docs/known-failures.md) says why.
After installation, try `causeway failures --app apps.patient_access.app:build`
from the repository root. Replace the clinic factory with your own to check your app.

[Quickstart](docs/guides/quickstart.md) · [What cannot go wrong](docs/how-it-works/what-cannot-go-wrong.md) ·
[Reported failures](docs/known-failures.md) · [Design decisions](docs/decisions/README.md) ·
[What the attacks found](docs/what-the-security-team-found.md) · [All pages](docs/index.md)

## Try a refusal

Use Python 3.11 or newer. In a virtual environment install this checkout
with `pip install -e .` and run Python from the repository root.
The package called `causeway` on PyPI is another project.

In this invented clinic even a physician's agent cannot change a prescription.

```python run
from apps.patient_access.app import PHYSICIAN, WORKLOAD, build
from causeway.sdk import Platform
from causeway.adapters.tools import dispatch
visit = Platform.build(build()).begin(
    principal=PHYSICIAN, workload=WORKLOAD, purpose="treatment",
    subject="PT-1001", capabilities=frozenset({"medication.change_order"}),
)
dose = {"patient_id": "PT-1001", "prescription_id": "RX-3001", "dose": "1000 mg"}
reply = dispatch(visit, "medication_change_order", dose, "dose-1")
print(reply["code"], reply["next"])
```

```text output
not_permitted Do not try this again, and do not look for another way to do it. Tell the person that you cannot do this.
```

The run names the tool. That gives the agent permission to ask.
The clinic registers the action as prohibited, with no handler.
A vote cannot open it. The caller gets a short refusal.
An authorised reviewer can ask for the [recorded reason](docs/guides/operate-and-handle-incidents.md).

To start a project in an empty folder, run `causeway init first_app --profile general`.
The [walkthrough](docs/guides/quickstart.md) takes a request through a vote,
a retry and a verified receipt. It needs no model account.

## What a guard can promise

For an action that goes through Causeway's guard, ask where the mistake stops.

| Point | Example | Check |
|---|---|---|
| Cannot be written | A statement has no argument for a model to invent a refund amount | [Statement tools](tests/test_speech.py) |
| Cannot be written | A closing report takes no text from the agent | [Report against record](tests/test_report.py) |
| Cannot be written | No public memory method can save a lasting note outside the guard | [Memory writes](tests/test_memory_plane.py) |
| Cannot be written | The application's view of the store cannot append a platform event | [Store access](tests/test_true_numbers.py) |
| Refused at registration | Money without a bound amount and a long enough total | [Effect declarations](tests/test_registry_touches.py) |
| Refused at registration | An effect with an unbounded number outside the payment binding | [Number bounds](tests/test_registry_touches.py) |
| Refused before the action starts | A second payment on the same record and currency while the first is in doubt | [Payment checks](tests/test_limits.py) |
| Refused before the action starts | An approval from another build | [Build and approval](tests/test_code_digest.py) |
| Refused before release of data | A personal read returns someone else's record | [Result checks](tests/test_guard_results.py) |
| Only detected in some cases | Application code shows a raw model answer | [Lint rules](docs/reference/lint-rules.md) |

A team can waive the usual vote for one capability with an owner,
a reason of at least four words and an end date. A list without a fact
for each item and a system change with text cannot use this waiver.
A change under that waiver still needs a specific
fact from the records. An unattended payment needs a fact covering the amount.
A [message under a waiver](docs/guides/say-something-to-a-customer.md)
can carry a false claim.

After a timeout, confirming delivery cannot reverse a failed check.
[Reconciliation](docs/how-it-works/states.md#getting-out-of-unknown)
can leave a payment unverified even when the money moved.

Review explicit choices in the gate report. An `OPEN` field, a shared
document, a wide run or a claim that text stays inside can all
be wrong even if they are valid declarations.

The framework relies on truthful declarations, sign-in, fact providers
and handlers. A model can give a wrong answer in the right form.
A person can approve it. A handler can do more than it was asked.

The gate checks declarations and the guard. It runs handlers only
when you ask it to use a [test system](docs/guides/take-it-to-production.md).
Its first line tells you which happened.

Python does not isolate hostile code, credentials on the machine or a
program that uses the agent's rights directly. Runtime settings can change
without changing the build. Read the [threat model](docs/threat-model.md)
before connecting real systems. The supplied durable store runs on
[one machine](docs/decisions/0018-one-machine.md).
An [anchor kept elsewhere](docs/guides/hand-evidence-to-an-auditor.md)
can expose changes to recorded history. It cannot prevent them.
Your organisation remains responsible for meeting its obligations.

## Three industries, one engine

| | Healthcare | Banking | Government |
|---|---|---|---|
| Example | [Patient access](apps/patient_access/README.md) | [Client service](apps/client_service/README.md) | [Benefits casework](apps/benefits_casework/README.md) |
| Hard case it shows | Consent is withdrawn after the approval | Two approved wires race for one limit | A computer match nobody checked |
| Never runs | Changing a medication order | Anything about a restricted case | Stopping a benefit |
| Scenes that run | <!-- fact:scenes.patient_access -->10<!-- /fact --> | <!-- fact:scenes.client_service -->9<!-- /fact --> | <!-- fact:scenes.benefits_casework -->7<!-- /fact --> |
| Rules it starts from | [Healthcare](docs/industries/healthcare.md) | [Financial](docs/industries/financial.md) | [Government](docs/industries/government.md) |

## Check the claims

An early test exposed a payment that timed out after it landed. Retrying paid it again.
Read [what the first version got wrong](docs/what-the-first-version-got-wrong.md),
[what later attacks found](docs/what-the-second-attack-found.md) and
[why unknown is an outcome](docs/decisions/0012-unknown-is-an-outcome.md).
The [public cases](docs/known-failures.md) separate what the guard stops,
what it stops in part and what remains outside it.

The repository has <!-- fact:tests.count -->7,172<!-- /fact --> tests.
The [conformance catalogue](docs/reference/checks.md) has
<!-- fact:checks.count -->69<!-- /fact --> checks. Some do not apply
to a given app. The core has <!-- fact:dependencies.count -->no<!-- /fact -->
required dependencies outside the Python standard library.

[Development cycle](docs/development-cycle.md) · [How this was built](docs/how-this-was-built.md) ·
[Apache 2.0 licence](LICENSE)

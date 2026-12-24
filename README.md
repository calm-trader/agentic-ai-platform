# Causeway

AI agents can now read a chart, move money or send a letter. In a hospital, a bank or an agency, somebody
must be able to say afterwards who allowed it, on what basis, and what happened. An instruction in a prompt
does not settle that, because text can talk a model out of it.

Causeway is a Python framework that puts a gate between the agent and your systems. The agent asks for one
named action. Code checks the rules, asks your records, and stops for a person when a person must decide.
All of it is recorded, and a signed note kept elsewhere lets you find a change to that record.

![Four inputs go into the guard: a proposal from the agent, a signal from a second model, a fact from your records, and an approval from a person. The guard allows, waits or refuses.](docs/charts/l0-idea.svg)

## See it decide

This is a clinic with invented patients. Run `pip install -e .` in this folder, then paste. Install it
only from this repository: the package called `causeway` on PyPI is another project.

```python run
from apps.patient_access.app import (
    PHYSICIAN,
    PRIVACY_OFFICER,
    RELEASE_ARGUMENTS,
    RELEASE_DESK,
    WORKLOAD,
    build,
)
from causeway.errors import ApprovalRequired, PolicyDenied
from causeway.sdk import Platform

clinic = Platform.build(build())
visit = clinic.begin(
    principal=PHYSICIAN, workload=WORKLOAD, purpose="treatment", subject="PT-1001"
)

# Allowed. The agent can use the values. It cannot read them.
chart = visit.act("chart.read_summary", {"patient_id": "PT-1001"})
print("allowed:", chart.output["allergies"], chart.output["medications"])

# Blocked. No role, approval or emergency opens this one.
dose = {"patient_id": "PT-1001", "prescription_id": "RX-3001", "dose": "1000 mg"}
try:
    visit.act("medication.change_order", dose, key="dose-1")
except PolicyDenied as refusal:
    print("blocked:", refusal)
    # The agent hears no more than that. An auditor may ask why, and asking is recorded.
    print("on record:", clinic.why(refusal.action_id, reader=PRIVACY_OFFICER, reason="audit"))

# Waiting. Records leave the clinic only after a privacy officer has seen what will go.
desk = clinic.begin(
    principal=RELEASE_DESK,
    workload=WORKLOAD,
    purpose="authorized_disclosure",
    subject="PT-1001",
)
try:
    desk.act("records.release_to_third_party", RELEASE_ARGUMENTS, key="release-1")
except ApprovalRequired as pause:
    item = clinic.approvals.look(
        pause.approval_id, reader=PRIVACY_OFFICER, reason="to decide the release"
    )
    print("waiting for:", *item.requirement.authority)
    for name, text in item.packet.preview.items():
        print("  the officer sees", name, "=", text)
    print("  and the facts:", *item.packet.facts, sep="\n    ")
```

```text output
allowed: [PHI:ngdcffiknd] [PHI:ocbdcgkboc]
blocked: not_permitted
on record: prohibited_autonomy
waiting for: privacy_officer
  the officer sees medications = Examplin 500 mg, twice a day
  the officer sees patient = Marlowe Fennick
  the officer sees problems = Type 2 diabetes; High blood pressure
  the officer sees recipient = Alder Disability Services
  and the facts:
    authorization.valid: True (consent-registry AUTH-501)
    recipient.verified: True (clinic-records VER-61)
    release.no_part2_content: True (clinic-records source-check/PT-1001)
```

The officer sees the record and the recipient as the clinic's systems hold them. The agent cannot write that
screen.

## Four things go into a decision

| Input | Where it comes from | What it can do |
|---|---|---|
| **Proposal** | The agent | Ask for one registered action. It is trusted for nothing |
| **Signal** | A second model | Make the answer stricter. Never looser |
| **Fact** | Your system of record | Meet a condition a rule names. Missing, old or "no" means no |
| **Approval** | A person who is not the requester | Release this exact action, once |

An agent that is fooled by a hidden instruction can ask for the wrong thing. It cannot supply the fact or
the approval. If no rule allows an action, the answer is no.

## Three industries, one engine

| | Healthcare | Banking | Government |
|---|---|---|---|
| Example | [Patient access](apps/patient_access/README.md) | [Client service](apps/client_service/README.md) | [Benefits casework](apps/benefits_casework/README.md) |
| Hard case it shows | Consent is withdrawn after the approval | Two approved wires race for one limit | A computer match nobody checked |
| Never runs | Changing a medication order | Anything about a restricted case | Stopping a benefit |
| Scenes that run | <!-- fact:scenes.patient_access -->10<!-- /fact --> | <!-- fact:scenes.client_service -->9<!-- /fact --> | <!-- fact:scenes.benefits_casework -->7<!-- /fact --> |
| Rules it starts from | [Healthcare](docs/industries/healthcare.md) | [Financial](docs/industries/financial.md) | [Government](docs/industries/government.md) |

The engine is the same code in all three. An industry is a folder of JSON files: labels, purposes, rules,
retention times, and a list of legal sources that says what the software does and what you must do.

## Proof, and how to run it

| Claim | How to check it |
|---|---|
| The code does what its tests say | `python -m pytest -q` runs <!-- fact:tests.count -->3,883<!-- /fact --> tests |
| Your own app is guarded, and not only the examples | `causeway conformance --app your_app.app:build` attacks it with <!-- fact:checks.count -->61<!-- /fact --> checks. [The list](docs/reference/checks.md) |
| Each step of the guard is needed | A test takes out one step at a time and shows what goes wrong. [The steps](docs/reference/guard-steps.md) |
| The holes of version 0.1 are closed | `make holes` runs the eleven old attacks against 0.1 and against this version |
| The examples are true | `python -m apps.patient_access.scenarios`. Every scene checks its own claim |
| This documentation is current | `python docs/tools/facts.py --check` runs the code on these pages again |

The core has <!-- fact:dependencies.count -->no<!-- /fact --> required dependencies outside the Python
standard library.

## What went wrong so far

Eleven attacks on version 0.1 worked. Three of them:

- The limit on an amount read a number the caller passed on the side. The payment used another.
- A payment timed out after it landed. The same key paid it again.
- A person could approve their own request.

The [full table](docs/what-the-first-version-got-wrong.md) names the cause, the fix and the test for each.

Reviewers then attacked 0.2 before its release, while all tests passed, and found about 30 more holes. After
those were fixed, a third attack found 11 smaller ones. [What these attacks
found](docs/what-the-second-attack-found.md) lists them, and says which kind of hole each layer of checking
cannot see. Last came a security team with models from two vendors. It found about 75 problems, fourteen of
them serious. [What the security team found](docs/what-the-security-team-found.md) says what they were, what
stops them now, and what such a review does not show.

## How this was made

AI agents wrote almost all of the code, the tests and this text in a few days, directed by one person. That
person set the goal, chose the direction and decides what is merged. Agents reviewed the work of other agents,
and a model from a second vendor reviewed it again. No independent person has reviewed the code, and no
lawyer has read the legal sources. [How it was built](docs/how-this-was-built.md) says who checked what.

## Why not something you already have

| You could use | It gives you | What you would still build |
|---|---|---|
| A workflow engine such as Temporal | Work that survives a crash, retries, timers | Who may do it, facts from records, what the approver is shown, labels on data. [Why we did not build on one](docs/decisions/0017-not-on-a-workflow-engine.md) |
| A policy engine such as OPA | Rules as data, and one answer for each question | Fetching the facts, spending an approval once, limits that add up, the record. [Why](docs/decisions/0008-policy-as-a-signed-artifact.md) |
| A sandbox | Network and file access that is closed | It cannot tell a refund that is fine from one that is not. Use one as well |
| Instructions in the prompt | Fewer bad requests | All of the above. The model may ignore them |

## Limits you should know first

- **It has not run in production anywhere.** The model judge in this repository is a stand-in for tests.
- **It runs on one machine.** The store is SQLite. [What breaks beyond
  that](docs/decisions/0018-one-machine.md).
- **Hostile code in the same process is not contained.** The guard contains a model that was fooled. For
  agent code you do not trust, run the guard as another operating system user. See the [threat
  model](docs/threat-model.md).
- **The record can show tampering and does not prevent it.** Without a signed anchor kept somewhere else, an
  older copy put in its place looks fine.
- **It does not make you meet a law.** Each profile lists what your organisation must do itself. Nothing
  here is legal advice.
- **A person can approve the wrong thing.** A vote is tied to what your records said. It does not prove that
  somebody read it.

## Where to go next

| You are | Start here |
|---|---|
| An engineer who must build on this | [Quickstart](docs/guides/quickstart.md), then [build your first capability](docs/guides/build-a-capability.md) |
| A risk, privacy or security officer | [Threat model](docs/threat-model.md), then [map to your regulator](docs/guides/map-to-your-regulator.md) |
| An experienced engineer with ten minutes | [One action, step by step](docs/how-it-works/3-one-action.md), then [the decisions and what they cost](docs/decisions/README.md) |
| Anyone else | [All pages, as a map](docs/index.md) |

Apache-2.0. All people, organisations and data in this repository are invented.

# Causeway

AI agents can now read a chart, move money or send a letter. In a hospital, a bank or an
agency, somebody must be able to say afterwards who allowed it, on what basis, and what
happened. A prompt that says "ask first" is a request to a model, and a model can be talked
out of it.

Causeway is a Python framework that puts a gate between the agent and your systems. The agent
asks for one named action. Code checks the rules, asks your records, and stops for a person
when a person must decide. What happened goes into a record, and with a signed
note kept elsewhere a change to that record can be found.

![Four inputs go into the guard: a proposal from the agent, a signal from a second model, a fact from your records, and an approval from a person. The guard allows, waits or refuses.](docs/charts/l0-idea.svg)

## See it decide

This is a clinic with invented patients. A treating physician's agent asks for three things.
You can run it: `pip install -e .` in this folder, then paste.

```python run
from apps.patient_access.app import PHYSICIAN, RELEASE_ARGUMENTS, RELEASE_DESK, WORKLOAD, build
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
    print("on record:", clinic.why(refusal.action_id, reader="privacy-yun", reason="audit"))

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
    item, _, _ = clinic.store.approval(pause.approval_id)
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

The last lines are the point. The officer sees the real record and the real recipient, read
from the clinic's systems. The agent cannot write that screen.

## Four things go into a decision

| Input | Where it comes from | What it can do |
|---|---|---|
| **Proposal** | The agent | Ask for one registered action. It is trusted for nothing |
| **Signal** | A second model | Make the answer stricter. Never looser |
| **Fact** | Your system of record | Meet a condition a rule names. Missing, old or "no" means no |
| **Approval** | A person who is not the requester | Release this exact action, once |

If the agent is fooled by a hidden instruction, it can ask for the wrong thing. It cannot
supply the fact, the approval or the yes. No matching rule also means no.

## Three industries, one engine

| | Healthcare | Banking | Government |
|---|---|---|---|
| Example | [Patient access](apps/patient_access/README.md) | [Client service](apps/client_service/README.md) | [Benefits casework](apps/benefits_casework/README.md) |
| Hard case it shows | Consent is withdrawn after the approval | Two approved wires race for one limit | A computer match nobody checked |
| Never runs | Changing a medication order | Anything about a restricted case | Stopping a benefit |
| Scenes that run | <!-- fact:scenes.patient_access -->10<!-- /fact --> | <!-- fact:scenes.client_service -->9<!-- /fact --> | <!-- fact:scenes.benefits_casework -->7<!-- /fact --> |
| Rules it starts from | [Healthcare](docs/industries/healthcare.md) | [Financial](docs/industries/financial.md) | [Government](docs/industries/government.md) |

The engine is the same code in all three. An industry is a folder of JSON files: labels,
purposes, rules, retention times, and a list of legal sources that says what the software
does and what you must do.

## Proof, and how to run it

| Claim | How to check it |
|---|---|
| The code does what its tests say | `python -m pytest -q` runs <!-- fact:tests.count -->2,727<!-- /fact --> tests |
| Your own app is guarded, and not only the examples | `causeway conformance --app your_app.app:build` attacks it with <!-- fact:checks.count -->56<!-- /fact --> checks. [The list](docs/reference/checks.md) |
| Each step of the guard is needed | A test takes out one step at a time and shows what goes wrong. [The steps](docs/reference/guard-steps.md) |
| The holes of version 0.1 are closed | `make holes` runs the eleven old attacks against 0.1 and against this version |
| The examples are true | `python -m apps.patient_access.scenarios`. Every scene checks its own claim |
| This documentation is current | `python docs/tools/facts.py --check` runs the code on these pages again |

The core has <!-- fact:dependencies.count -->no<!-- /fact --> required dependencies outside the Python standard library.

## What the first version got wrong

We attacked our own first version and it failed. Eleven holes, each found by running code.
Three of them:

- The limit on an amount read a number the caller passed on the side. The payment used another.
- A payment timed out after it landed. The same key paid it again.
- The caller wrote the summary the approver saw. A wire of 950,000 could be shown as "Routine $50
  goodwill refund".

The [full table](docs/what-the-first-version-got-wrong.md) names the cause, the fix and the test
that now fails if the hole comes back.

Then we attacked 0.2 before its release, with all tests green, and reviewers found about 30 more.
[What the second attack found](docs/what-the-second-attack-found.md) says which kind of hole each layer
of checking cannot see. If you read one page about testing here, read that one.

## Limits you should know first

- **Hostile code in the same process is not contained.** The guard contains a model that has
  been fooled. For agent code you do not trust, run the guard as another operating system
  user. See the [threat model](docs/threat-model.md).
- **The record can show tampering. It does not prevent it.** Without a signed anchor kept somewhere
  else, an older copy put in its place looks fine. And it cannot prove that a system told the truth.
- **It does not make you meet a law.** It supports controls. Your organisation must do the
  rest, and each profile lists that part. Nothing here is legal advice.
- **It is version 0.2, and has not run in production anywhere.** The store is SQLite on one
  machine. The model judge in this repository is a stand-in for tests.
- **A person can approve the wrong thing.** The packet holds what your records say. A vote is
  tied to that packet, and does not prove that somebody read it.

## Where to go next

| You are | Start here |
|---|---|
| An engineer who must build on this | [Quickstart](docs/guides/quickstart.md), then [build your first capability](docs/guides/build-a-capability.md) |
| A risk, privacy or security officer | [Threat model](docs/threat-model.md), then [map to your regulator](docs/guides/map-to-your-regulator.md) |
| An experienced engineer with ten minutes | [One action, step by step](docs/how-it-works/3-one-action.md), then [the decisions and what they cost](docs/decisions/README.md) |
| Anyone else | [All pages, as a map](docs/index.md) |

Apache-2.0. All people, organisations and data in this repository are invented.

# Patient access: a healthcare reference app

For teams that want agents to help with charts, patient messages, record releases and
refills, in a hospital or clinic, without giving the agent the authority to decide.

Everything here is invented: Juniper Clinic, the patients, the staff, the drugs and the
organisations. No real health data was used.

```mermaid
flowchart LR
    A["Agent<br/>proposes"] --> G["Guard<br/>rules, facts, approval"]
    C[("Consent registry")] -- "is it valid now?" --> G
    R[("Clinic records")] -- "treating? verified?" --> G
    P["Prescriber, clinician<br/>or privacy officer"] -- "approves this exact action" --> G
    G --> E["Chart, portal, pharmacy,<br/>release desk"]
    G --> V[("Evidence and<br/>disclosure record")]
```

## What an agent can ask for

| Capability | Tier | Who may ask | What it needs |
|---|---|---|---|
| `chart.read_summary` | R1 | Treating team. Front desk, for booking | Treatment needs a relationship. Booking sees three fields |
| `chart.read_part2_record` | R1 | Treating physician | Consent for both medications and the treatment plan. The agent never sees the text |
| `patient.send_portal_message` | R3 | Treating team | The patient's chosen channel and a licensed clinician's approval. At most three daily |
| `records.release_to_third_party` | R3 | Release desk | A valid authorization, a verified recipient, no Part 2 content, and a privacy officer |
| `medication.request_refill` | R3 | Nurse or coordinator | A refillable order and a prescriber. Once per order in 21 days |
| `say.refill_asked` | R3 | Treating nurse or coordinator | Verified request and the patient's chosen portal |
| `medication.change_order` | R5 | Nobody | Always refused. A clinician changes orders, in the record system |

## Run it

From the repository root:

```
PYTHONPATH=src python -m apps.patient_access.scenarios
PYTHONPATH=src python -m pytest tests/test_app_patient_access.py
```

`intake.toml` is the page an owner would agree to, `policy_cases.json` is who gets a yes and who
gets a no, and `attacks/` tries to break the promises. The skills in `skills/` check all three.

The story has ten scenes. Look at scene 9 first. A privacy officer approves a release, the
patient then withdraws the authorization, and the release stops, because the guard asks the
consent registry again just before it acts.

The staff in these scenes signed in at the start of the clinic's clock.
When you move that clock, pass the actual sign-in time with each principal.
The clinic preserves it when starting a run and recording a vote.

## Choices worth knowing

- A refill needs `active=True`, `controlled=False` and a positive whole number
  of refills left. The clinic checks the order again before sending the request.
- The clinic compares signature, expiry and withdrawal times in UTC. A form stops
  working at the instant it expires or is withdrawn, even if the local hour repeats.

- **Treatment is not limited by minimum necessary.** The law exempts disclosures to
  a provider for treatment, and hiding data from a clinician can hurt someone. Use inside
  the clinic is still limited by role and by the treating relationship. Other purposes get a field list.
- **The reviewer sees the real thing.** The approval shows the names, the exact text and the
  exact record lines, read from the clinic's systems. If any of it changes before the action
  runs, the approval no longer counts.
- **The agent is not told why it was refused.** "Contains Part 2 records" would itself reveal
  them. The story prints exact reasons because it looks them up as an auditor would.
- **The label follows the source.** `Placidon` in a medication list looks ordinary. It came
  from a substance use programme, so a release of that list is refused.
- **The chart summary does not say that something was left out.** Saying so would reveal
  the Part 2 record. The cost is real: a clinician must know to open that record separately.
  Decide with your clinicians how your screen handles this.
- **Psychotherapy notes have no capability here.** The profile has a separate label and fact
  for them, tested in `tests/test_profile_healthcare.py`.
- **An emergency skips two facts** (the treating relationship and Part 2 consent), only for
  treatment, and opens a review by a privacy officer. The clinic still requires a current
  team member for messages and refills. Consent changes and writes share a lock in this
  example. A real clinic must make those checks and writes in one durable transaction.

## What this does not do

It gives no medical advice, connects to no real record system, and does not make an
organisation meet HIPAA. The controls list in `src/causeway/profiles/healthcare/controls.json`
says for each rule what the software does and what your organisation must do.

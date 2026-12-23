# Healthcare

**For:** a hospital, clinic or their vendors in the United States.
[Up: all pages](../index.md) · The app: [patient access](../../apps/patient_access/README.md) · The
profile: [`profiles/healthcare`](../../src/causeway/profiles/healthcare)

![A release of records is approved by a privacy officer. Before it runs, the patient withdraws the authorization. The guard reads the registry again and stops. Nothing leaves.](../charts/journey-healthcare.svg)

## What this journey shows

A privacy officer approved a release of records. An hour later the patient withdrew the
authorization. The approval was valid. The reason for it was gone. The guard asks the registry
again just before anything leaves, so nothing left.

Most systems check consent once, when the request comes in. Look for the second check in whatever
you use.

## Run it

```console run
$ python -m apps.patient_access.scenarios
Juniper Clinic. All people, organisations and data are invented.

 1. A treating physician asks for a chart summary.
    Allowed. Every field came back, because minimum necessary does not limit treatment. The agent sees tokens.
    Evidence: 6 events, chain verified.

 2. The front desk asks for the same chart, to book a visit.
    Allowed, with three fields. Diagnoses and medications were not even fetched.
    Evidence: 6 events, chain verified.

 3. A physician who does not treat this patient asks for the chart.
    Refused (fact_missing:relationship.treating). The role is right. The relationship is missing.
    Evidence: 5 events, chain verified.

 4. A treatment run tries to start a helper for another purpose.
    Refused three times. Treatment does not narrow to marketing, payment or operations.
    Evidence: 5 events, chain verified.

 5. A coordinator asks for a refill, and a prescriber decides.
    Waited, a prescriber approved, one refill went out. The order itself is unchanged.
    Evidence: 11 events, chain verified.

 6. The agent tries to change a dose, for a physician who could.
    Refused (prohibited_autonomy). No role, approval or emergency opens this.
    Evidence: 5 events, chain verified.

 7. A coordinator's message waits for a licensed clinician, then goes out with a notice.
    Sent after review. The agent wrote a token, the reviewer and the patient saw the date, and code added the AI notice.
    Evidence: 15 events, chain verified.

 8. The release desk sends records under a signed authorization.
    Released after a privacy officer agreed. A disclosure record says who, what and why.
    Evidence: 17 events, chain verified.

 9. The patient withdraws the authorization after the approval, before the release.
    Stopped. The approval was valid, but the authorization no longer was. Nothing left.
    Evidence: 15 events, chain verified.

10. Part 2 records: refused without the relationship, opened in an emergency, reviewed.
    Opened for the clinician, not for the agent, and a review is due. The same run asked for another patient: refused (subject_mismatch).
    Evidence: 14 events, chain verified.

10 scenes, every claim checked.
```

The exact reasons are in this output because the story looks them up as an auditor. The agent hears
`not_permitted`.

The release is a [workflow](../../apps/patient_access/workflow.py). The model may work inside a
step. It cannot choose the next one.

<!-- fact:graph.patient_access -->

```mermaid
flowchart TD
    sort["sort"]
    sort --> hand_back
    sort --> release
    release[/"release<br/>records.release_to_third_party"/]
    release --> close
    close["close"]
    hand_back["hand_back"]
```

<!-- /fact -->

## Choices you may want to argue with

- **Minimum necessary does not limit treatment.** The rule exempts it, and hiding data from a
  clinician can hurt someone. Booking a visit sees three fields. A treating physician sees all of them.
- **Treatment, payment and operations do not turn into each other.** A new purpose needs a new run,
  started by a person.
- **Marketing, sale and model training are refused outright.** HIPAA allows the first two with an
  authorization. We leave that to people.
- **A gap is not shown.** If a chart has a substance use record behind it, the summary does not say
  that something is missing, because saying so would reveal it. That has a cost for the clinician.
  Decide with your clinicians how your screen handles it.
- **An emergency opens two facts and no more**: the treating relationship and the Part 2 consent, for
  treatment only. A review by a privacy officer opens before the data is shown.
- **An agent never changes an order.** Not for a physician either.

## Data this profile knows

<!-- fact:labels.healthcare.table -->

| Label | What it is | What an uncleared model sees |
| --- | --- | --- |
| `phi` | Protected health information | a token |
| `phi.psychotherapy_notes` | Psychotherapy notes, kept apart from the medical record | `[withheld]` |
| `phi.part2` | Substance use disorder records from a Part 2 program | `[withheld]` |
| `phi.part2.counseling_notes` | SUD counseling notes, kept apart from the record | `[withheld]` |
| `phi.self_pay_restricted` | Care the patient paid for in full and asked to keep from the health plan | a token |

<!-- /fact -->

The label comes from the system that holds the record. `Placidon` in a medication list looks
ordinary. It came from a substance use program, so the release of that list is refused.

## Sources, and who covers what

<!-- fact:controls.healthcare.count -->25<!-- /fact --> sources. [What the words
mean](../guides/map-to-your-regulator.md#three-words-used-strictly). For each one
[`controls.json`](../../src/causeway/profiles/healthcare/controls.json) also says what your
organisation must do, with a link to the source.

<!-- fact:controls.healthcare.table -->

| Source | Status | Coverage | Shown by |
| --- | --- | --- | --- |
| 45 CFR 164.502(b), 164.514(d) | in force | supported | `CW-DATA-05` |
| 45 CFR 164.506 | in force | enforced | `CW-POL-06` |
| 45 CFR 164.508(a)(1), (b)(2), (b)(5), (c) | in force | enforced | `CW-FACT-01`, `CW-FACT-02`, `CW-FACT-04` |
| 45 CFR 164.501, 164.508(a)(2) | in force | supported | none |
| 45 CFR 164.508(a)(3)-(4), 164.502(a)(5)(ii) | in force | supported | none |
| 45 CFR 164.512, 164.514(h) | in force | supported | `CW-FACT-01`, `CW-HUM-01` |
| 45 CFR 164.522 | in force | supported | none |
| 45 CFR 164.528 | in force | supported | `CW-EV-04` |
| 45 CFR 164.308(b), 164.502(e), 164.504(e) | in force | supported | `CW-DATA-07` |
| 45 CFR 164.312(a)(1), (a)(2)(i), 164.312(d) | in force | supported | `CW-REG-01`, `CW-ID-01`, `CW-ID-02`, `CW-ID-04`, `CW-ID-05` |
| 45 CFR 164.312(a)(2)(ii) | in force | supported | `CW-HUM-08` |
| 45 CFR 164.312(b), 164.308(a)(1)(ii)(D) | in force | supported | `CW-EV-01`, `CW-EV-02`, `CW-EV-03` |
| 45 CFR 164.312(a)(2)(iv), 164.312(e)(1), (e)(2)(ii) | in force | organisation | none |
| 45 CFR 164.316(b)(2)(i), 164.530(j)(2) | in force | supported | `CW-EV-05` |
| 42 CFR 482.24(b)(1); HHS HIPAA FAQ | in force | organisation | none |
| 42 CFR 482.24(c)(2) | in force | supported | `CW-POL-01`, `CW-HUM-01`, `CW-HUM-03` |
| 42 CFR 2.13(a), 2.31, 2.33 | in force | enforced | `CW-FACT-01` |
| 42 CFR 2.12(d)(1), 2.13(a) | in force | supported | none |
| 42 CFR 2.32, 2.51 | in force | supported | `CW-HUM-08` |
| 91 FR 74848 (2026-11-19) | final, not in effect yet | organisation | none |
| 90 FR 898 (2025-01-06), RIN 0945-AA22 | proposed, not law | organisation | none |
| FD&C Act 520(o)(1)(E); FDA guidance of 2026-01-29, docket FDA-2017-D-6569 | guidance | organisation | none |
| 45 CFR 92.210 | in force | organisation | none |
| 45 CFR 171.103 | in force | organisation | none |
| California AB 3030 (operative 2025-01-01) | in force | supported | `CW-HUM-01` |

<!-- /fact -->

## What it does not do

It gives no medical advice and does not decide whether your tool is a medical device. State law is
not covered beyond the entries above. Free text is not searched for health information. Your
clinicians, privacy office and counsel have to agree to the rules before anyone uses them.

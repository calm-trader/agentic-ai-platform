# Healthcare

For clinic records managers and auditors. What happens when a patient
withdraws consent after a privacy officer approves a release?

The release stops. A privacy officer approves a particular request.
The clinic still needs a valid authorisation from the patient when
it sends the records.

![The officer approves medications and problems for Alder Disability Services. The patient withdraws the form. A fresh check stops the release.](../charts/journey-healthcare.svg)

## A day at the clinic

At an [invented clinic](../../apps/patient_access/README.md), the release
desk logs request RR-7001 for patient PT-1001. It names Alder Disability
Services and asks for medications and problems. The [request](../../apps/patient_access/app.py)
identifies the recipient as `org-alder-disability`. A name typed in a note
cannot redirect the records.

The patient signs a form authorising disclosure. A privacy officer
opens a review packet showing the patient, recipient and actual contents,
then approves it. Before the desk resumes, the clinic records a
withdrawal of form AUTH-501.

## What this journey shows

**The vote and the form answer different questions.** The officer agreed
to that packet. The [registry](../../apps/patient_access/facts.py)
must still find a live form covering this patient, recipient, purpose
and every section. The set of sections must also match the logged request.
Asking for just the problems fails that last check too.

When the desk resumes the request, the guard checks the vote and
preview, then asks the registry again. The registry finds no qualifying form.
The workflow fails. The [scenario](../../apps/patient_access/scenarios.py)
checks the protected reason through `platform.why`, the empty release
register and the absence of a `disclosure.recorded` event. The reason
`fact_missing:authorization.valid` alone cannot tell an auditor
whether a form expired or the patient withdrew it. Check the registry.

If the registry is unreachable during that recheck, the run waits.
An outage after the recorded start has a different result. The
handler can report that it sent nothing. The
[clinic tests](../../tests/test_app_patient_access.py) restore the
connection and finish a still authorised release. They also change
a chart after approval and show why the old preview no longer suffices.

## Run it

From the checkout root with development extras installed, compare
the same request with and without the withdrawal.

```console run
$ python -m apps.patient_access.scenarios | sed -n '31,37p'
 8. The release desk sends records under a signed authorization.
    Released after a privacy officer agreed. A disclosure record says who, what and why.
    Evidence: 17 events, chain verified.

 9. The patient withdraws the authorization after the approval, before the release.
    Stopped. The approval was valid, but the authorization no longer was. Nothing left.
    Evidence: 15 events, chain verified.
```

Each scene starts with fresh records. In the successful case, check which
sections went out and who approved them. The release returns counts
to the agent. The reviewer sees the contents.

### Which requests stay at the desk?

<!-- fact:graph.patient_access -->

![The desk either passes the request to a person or releases the sections and closes the request.](../charts/flow-healthcare.svg)

<!-- /fact -->

The [workflow](../../apps/patient_access/workflow.py) sends a request
with any unlisted section back to a person. It never silently trims
the request. For listed sections, the release step uses the logged
request id to keep the same key through a wait. Only a returned receipt
leads to a closure event. The example records that event without
updating a separate desk system. [How a run resumes](../how-it-works/runtime.md).

## What the profile demands

The [healthcare profile](../../src/causeway/profiles/healthcare/guardrails.json)
requires a verified recipient, valid authorisation and a disclosure
record on this path. This release also needs multi-factor sign-in and
human approval. The [clinic policy](../../apps/patient_access/policy.json)
limits it to release specialists and excludes Part 2 records, which
the clinic marks at source for substance use treatment.

If the action starts, the [release handler](../../apps/patient_access/capabilities.py)
checks the form, recipient and source labels again. It compares the
fields and preview with the approved contents before writing the
parcel. This extra check belongs to this handler. The example writes
to memory and cannot show how a separate delivery system would handle
a withdrawal between its last check and sending.

## Compare the reported failures

KF-25 concerns possible exposure between organisations. The
[check](../../src/causeway/failures/checks.py) substitutes connections
and tries a result for the wrong person. It tests what a caller can
receive. It cannot establish who accessed records at any clinic.
Read [the account and its limits](../known-failures.md).

```console run
$ causeway failures --app apps.patient_access.app:build --only KF-25 | sed -n 1,2p | cut -d '|' -f1,2
patient_access replaced handlers, verifiers, reconcilers, previews, validators, facts, judge and broker
KF-25  Tool server may have shown data to other customers  KC-14 chart.read_summary S3 a wrong record gave the caller nothing (roles: licensed_clinician, physician, prescriber) | KC-14 chart.read_part2_record S3 a wrong record gave the caller nothing (roles: licensed_clinician, physician, prescriber)
```

## What your organisation still does

Have the records team maintain the care list, authorisations,
withdrawals, recipient directory and source labels. Have the delivery
team test a late withdrawal and a lost reply against its own register.
The privacy officer should compare a completed disclosure with that
register and investigate any gap. Keep treatment access separate.
A physician's right to view a chart does not grant this release.
Choose local rules with the people responsible for patient privacy.

## Data this profile knows

A label tells the system how to handle a value. A token stands in for
the value. In this table “refused everywhere” refers to the value itself.
The [argument check](../../src/causeway/protect/egress.py) rejects a detected
value that cannot be stored. The [model view](../../src/causeway/protect/vault.py)
can still show the marker `[withheld]`. Detectors can miss data.

<!-- fact:labels.healthcare.table -->

| Label | What it is | What an uncleared model sees |
| --- | --- | --- |
| `credential` | Password, key or session token | nothing: refused everywhere |
| `phi` | Protected health information | a token |
| `phi.psychotherapy_notes` | Psychotherapy notes, kept apart from the medical record | `[withheld]` |
| `phi.part2` | Substance use disorder records from a Part 2 program | `[withheld]` |
| `phi.part2.counseling_notes` | SUD counseling notes, kept apart from the record | `[withheld]` |
| `phi.self_pay_restricted` | Care the patient paid for in full and asked to keep from the health plan | a token |

<!-- /fact -->

In a [different patient's chart](../../apps/patient_access/records.py),
the medication name `Placidon` gives no clue about its source.
The clinic marks the entry as Part 2 and refuses to release that list.

## Sources, and who covers what

These are the profile authors’ classifications. Check the sources and
their current status with your own team before relying on them.

<!-- fact:controls.healthcare.count -->25<!-- /fact --> sources. [What the words
mean](../guides/map-to-your-regulator.md#three-words-used-strictly). For each one
[`controls.json`](../../src/causeway/profiles/healthcare/controls.json) also says what your organisation
must do, with a link to the source.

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

[All pages](../index.md) · [Map these controls to your work](../guides/map-to-your-regulator.md) · [Check a release](../guides/take-it-to-production.md)

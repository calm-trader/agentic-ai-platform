# Healthcare

| At the patient access desk | Capability | Touches | Who decides on the ordinary path |
|---|---|---|---|
| Read a summary for scheduling or treatment | `chart.read_summary` | NOTHING | No vote. The purpose limits the fields |
| Open a separate treatment record | `chart.read_part2_record` | NOTHING | A treating physician needs consent. Emergency access creates a privacy review |
| Send a visit message | `patient.send_portal_message` | MESSAGE | A licensed clinician checks the text |
| Request a refill | `medication.request_refill` | CARE | A prescriber checks the request |
| Confirm the request | `say.refill_asked` | MESSAGE | No routine vote on these fixed words |
| Change the dose | `medication.change_order` | CARE | Prohibited even for a physician's agent |
| Release records | `records.release_to_third_party` | MESSAGE | A privacy officer checks the recipient and the sections |

## A day at the clinic

The front desk needs three fields to book a visit. A treating physician
opens a wider summary. A different physician has the right job title
but no treating relationship. The same request stops there.

At noon a coordinator asks for a refill. The prescription must be
refillable. After a prescriber agrees and the request is verified,
the team can say "Refill asked for." The pharmacy has made no promise
to dispense it. The confirmation needs a treating relationship and
the patient's accepted channel.

Later the release desk receives a withdrawal of consent. The privacy
officer already approved the release. The question is whether it
can still start.

[Example app](../../apps/patient_access/README.md) · [Domain rules](../../apps/patient_access/policy.json) ·
[Profile](../../src/causeway/profiles/healthcare) · [All pages](../index.md)

![A release of records is approved by a privacy officer. Before it runs, the patient withdraws the authorization. The guard reads the registry again and stops. Nothing leaves.](../charts/journey-healthcare.svg)

## What this journey shows

The approval still stands. The authorisation does not. The guard asks
the registry again before releasing the records. Nothing leaves.

## Run it

From the repository root with the development extras installed, run the scenarios.

```console run
$ python -m apps.patient_access.scenarios | sed -n 3,9p
 1. A treating physician asks for a chart summary.
    Allowed. Every field came back, because minimum necessary does not limit treatment. The agent sees tokens.
    Evidence: 6 events, chain verified.

 2. The front desk asks for the same chart, to book a visit.
    Allowed, with three fields. Diagnoses and medications were not even fetched.
    Evidence: 6 events, chain verified.
```

The excerpt shows the first two cases. Run without the pipe for the withdrawal in scene 9. The scenarios look up exact reasons as an auditor. For a policy refusal the agent hears `not_permitted`.

The release is a [workflow](../../apps/patient_access/workflow.py). The model may work inside a step. It
cannot choose the next one.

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

## What the profile demands

The US healthcare profile requires multi-factor sign-in for these reads
and R3 actions. It asks for a person on ordinary R3 actions. Compiled
statements keep the sign-in and rule checks. A personal portal message
also requires a channel the patient accepted. The portal can receive
regulated data. The postal channel has a public ceiling.

Treatment needs a relationship on file. For an emergency in treatment
the profile permits exceptions to that fact and Part 2 consent.
It opens a review. On the ordinary path one consent must cover both sections the viewer opens, medications and the treatment plan. The ordinary summary leaves out the separate record
without revealing that a gap exists.

For authorised disclosure, verify the authorisation and recipient.
The app checks that the sections contain no Part 2 content. The
profile requires a disclosure record. It denies marketing, sale and
model training.

## Compare the reported failures

- **KF-02.** A reported court judgment about invented medical titles
  was not final. Here the portal message waits for a clinician. This
  stops unattended delivery. A reviewer can still miss a false title.
- **KF-10.** The alleged denial of care coverage was not decided by the
  order cited in the catalogue. This app makes no coverage decisions.
  Its care check exercises the refill request, which waits for a prescriber.
- **KF-25.** A report described possible exposure across organisations,
  with no sign anyone viewed the information. Both personal reads here
  withheld a result for the wrong person in the test.

Run this from the repository root. The checks replace the connections.
Read [the accounts and their limits](../known-failures.md) alongside
the output. The excerpt shows the first results. Remove the filter and the pipes for the full report.

```console run
$ causeway failures --app apps.patient_access.app:build --only KF-25 | sed -n 1,2p | cut -d '|' -f1,2
patient_access replaced handlers, verifiers, reconcilers, previews, validators, facts, judge and broker
KF-25  Tool server may have shown data to other customers  KC-14 chart.read_summary S3 a wrong record gave the caller nothing (roles: licensed_clinician, physician, prescriber) | KC-14 chart.read_part2_record S3 a wrong record gave the caller nothing (roles: licensed_clinician, physician, prescriber)
```

## What your organisation still does

Maintain the care team list, consent registry, channels and labels in the
source system. Check how a clinician notices an incomplete history without
exposing restricted records. Review emergencies and disclosures. Decide
which local rules and clinical reviews apply. Pattern matching cannot
reliably recognise health information in prose.

## Data this profile knows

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

The label comes from the system that holds the record. `Placidon` in a medication list looks ordinary. It
came from a substance use program, so the release of that list is refused.

## Sources, and who covers what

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

[Map these controls to your work](../guides/map-to-your-regulator.md) · [Check a release](../guides/take-it-to-production.md)

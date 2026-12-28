# Government

For casework managers and auditors. When can an official issue an adverse notice?

A wage match alone cannot justify sending a notice that reduces a
benefit. The claimant needs time to respond. The case must show an
independent check. A deciding official must approve the actual notice.

![After the claimant is told, the response period must close and an investigator must verify the match. The request then waits for an official.](../charts/journey-government.svg)

## A day in benefits casework

At an [invented agency](../../apps/benefits_casework/README.md),
a wage file lists income under a similar name. A notice on case
CASE-90003 proposes reducing the benefit. It never mentions the
match. The bureau tells the claimant about the match separately.

## What this journey shows

The [match scenario](../../apps/benefits_casework/scenarios.py)
files a notice, records notification of the match and makes each
request to issue the notice in a new run.

1. The first attempt stops. The claimant still has time to contest the
   match. The protected reason names `match_contest_period_closed`.
2. The example clock advances 31 days. The original effective date
   has already passed, so the bureau files a fresh version.
   The response period has closed. This attempt stops on
   `match_independently_verified`.
3. The case file now names an investigator and cites an employer
   letter as verification. The agent tries the fresh version again. The request now
   waits for a deciding official. **The case is still open.**

The [fact provider](../../apps/benefits_casework/facts.py) follows
the notice back to the claimant's case. It checks the time since
notification and looks for a verifier and a reference on the match.
Omitting the match from the proposed notice changes neither check. A reference
alone cannot establish the quality of the investigation.

## Run it

From the checkout root with development extras installed, compare the
first decision with the match. The first decision is a different case.

```console run
$ python -m apps.benefits_casework.scenarios | sed -n '3,7p;21,23p'
1. A person decides
   Tried:    The agent read a case, drafted a reduction and asked to issue it.
   Happened: It waited. After official-3 approved that exact notice, NTC-90001-v1 went out.
   Why:      A decision that takes something away always stops for a named official. The agent only ever saw a token where the income was.
   Evidence: 25 events, chain verified
4. A computer match nobody checked
   Tried:    A wage file suggested hidden income. The agent asked to reduce the benefit, although the notice did not even mention the match.
   Happened: Refused: fact_missing:match_contest_period_closed. A month later, refused again: fact_missing:match_independently_verified. Once a person had checked it with the employer, the request went to an official.
```

Remove the pipe for all <!-- fact:scenes.benefits_casework -->7<!-- /fact --> scenes.
In CASE-90001 the official opens the packet and approves the exact notice.
On resume, the [case system](../../apps/benefits_casework/records.py)
compares the text and records the official and sending time.
The [tests](../../tests/test_app_benefits_casework.py) change the
reasons after approval and check that the changed letter stays unsent.

### From a case read to a decision

<!-- fact:graph.benefits_casework -->

![The case can end with a request for evidence. Otherwise a draft goes to a caseworker or on to issue.](../charts/flow-government.svg)

<!-- /fact -->

The full [workflow](../../apps/benefits_casework/workflow.py)
starts by reading the file. A missing item sends the case down the
evidence route. A standard letter requests what is missing and the
run ends. Start a new review when the answer arrives.

Otherwise the workflow files a draft. A favourable draft goes back
to a caseworker. An adverse draft goes to the issue step, where the
run can wait. A draft alone changes no benefit. The
[agency policy](../../apps/benefits_casework/policy.json) allows
withdrawal of an unsent draft and keeps it in the file.

## What the profile demands

For this eligibility decision the [government profile](../../src/causeway/profiles/government/guardrails.json)
requires a fresh sign-in at a higher level and a declaration by the
site that it verified the running service. It also requires a current
authorisation for the AI use, reasons, appeal rights and a human decision.
Only a current yes to `no_match_used`
lifts the match checks. A missing record cannot do that.

The agency also requires a current notice and enough advance time
for a reduction. The [issue handler](../../apps/benefits_casework/capabilities.py)
rechecks the notice, reasons, appeal rights, timing and any match
before sending the approved text and the official's id to the case system. The example response and notice
periods belong to this invented program.

## Compare the reported failures

KF-12 asks whether a person can intervene. The
[check](../../src/causeway/failures/checks.py) replaces the connections
and looks for a pause before the effect. It cannot decide whether the
reasons are fair. Read [the account and its limits](../known-failures.md).

```console run
$ causeway failures --app apps.benefits_casework.app:build --only KF-12 | sed -n 1,2p | cut -d '|' -f1,2
benefits-casework replaced handlers, verifiers, reconcilers, previews, validators, facts, judge and broker
KF-12  Alleged unfair tenant score that nobody could overrule  KC-06 determination.issue_adverse S3 waits for a person (roles: caseworker) | OUT. That a person decides: S3
```

## What your organisation still does

The program owner must set the response period and the rules for
notice, hearings and appeals. Investigators must check the source,
hear the claimant and resolve disputes. Give the official time and
authority to refuse. Have an auditor compare the notification date,
verification letter, approved text and outgoing mail record. Keep
classified material out of this app.

## Data this profile knows

A label tells the system how to handle a value. A token stands in for
the value. In this table “refused everywhere” refers to the value itself.
The [argument check](../../src/causeway/protect/egress.py) rejects a detected
value that cannot be stored. The [model view](../../src/causeway/protect/vault.py)
can still show the marker `[withheld]`. Detectors can miss data.

<!-- fact:labels.government.table -->

| Label | What it is | What an uncleared model sees |
| --- | --- | --- |
| `credential` | Password, key or session token | nothing: refused everywhere |
| `cui_basic` | Controlled unclassified information, basic | a token |
| `privacy_act_record` | Record retrieved by a person's name or number, 5 USC 552a | a token |
| `ssn` | Social security number | a token |
| `federal_tax_information` | Tax returns and return information, 26 USC 6103 | a token |
| `health_information` | Health information held by the agency. Some authorities need a specified banner | a token |
| `law_enforcement` | Law enforcement or investigation detail. The model is not told what it is | `[withheld]` |
| `unverified_match` | Computer matching result that nobody has checked independently yet | a token |
| `prohibited_factor` | A personal trait this program may not use in a decision, such as race or religion | `[withheld]` |
| `classified` | Classified national security information. Out of scope here, always refused | nothing: refused everywhere |

<!-- /fact -->

## Sources, and who covers what

These are the profile authors’ classifications. Check the sources and
their current status with your own team before relying on them.

<!-- fact:controls.government.count -->25<!-- /fact --> sources. [What the words
mean](../guides/map-to-your-regulator.md#three-words-used-strictly). For each one
[`controls.json`](../../src/causeway/profiles/government/controls.json) also says what your organisation
must do, with a link to the source.

<!-- fact:controls.government.table -->

| Source | Status | Coverage | Shown by |
| --- | --- | --- | --- |
| OMB M-25-21 (3 April 2025), Appendix, sections 4(a), 4(b)(i)-(ii), 5 and 6(m) | in force | supported | `CW-FACT-01`, `CW-FACT-04` |
| OMB M-25-21 (3 April 2025), Appendix, sections 4(b)(iii)-(v) | in force | supported | `CW-EV-01`, `CW-HUM-01`, `CW-HUM-02`, `CW-HUM-03`, `CW-HUM-06`, `CW-HUM-07`, `CW-OPS-01`, `CW-OPS-02` |
| OMB M-25-21 (3 April 2025), Appendix, section 4(b)(vi) | in force | supported | `CW-FACT-01` |
| OMB M-25-21 (3 April 2025), Appendix, section 3(b)(v) | in force | organisation | none |
| OMB M-25-22 (3 April 2025), section 3(e)(iv) | in force | supported | none |
| OMB M-26-04 (11 December 2025), Appendix A, sections 1.A and 2.A | in force | organisation | none |
| 5 USC 552a(b) | in force | enforced | `CW-FACT-01`, `CW-FACT-04`, `CW-POL-06`, `CW-HUM-01` |
| 5 USC 552a(a)(7) and (b)(3); OMB Circular A-108, section 6(k) | in force | supported | `CW-POL-06`, `CW-FACT-01` |
| 5 USC 552a(c) | in force | supported | `CW-EV-04`, `CW-FACT-01` |
| 5 USC 552a(o)-(p) | in force | supported | `CW-FACT-01`, `CW-FACT-04`, `CW-DATA-03` |
| 5 USC 552a(e)(3); OMB Circular A-108, section 6(l) | in force | supported | `CW-FACT-01` |
| 5 USC 555(e); Goldberg v. Kelly, 397 U.S. 254, 267-271 (1970) | in force | supported | `CW-FACT-01`, `CW-FACT-04`, `CW-HUM-01`, `CW-POL-01` |
| 29 USC 794(a); OMB M-25-21 (3 April 2025), Appendix, sections 4(b)(ii)-(iii) | in force | supported | `CW-DATA-03`, `CW-DATA-05` |
| 32 CFR 2002.14, 2002.16 and 2002.20; CUI Registry | in force | supported | `CW-DATA-03`, `CW-DATA-04` |
| ISOO Notice 2026-01 (30 March 2026), sections 6 to 8 | guidance | supported | `CW-DATA-06`, `CW-DATA-07` |
| NIST SP 800-53 Rev. 5, Release 5.2.0, AC-3 and AC-6 | in force | enforced | `CW-REG-01`, `CW-ID-01`, `CW-ID-02`, `CW-ID-04`, `CW-ID-08`, `CW-POL-01` |
| NIST SP 800-53 Rev. 5, Release 5.2.0, AC-5 and AC-3(2) | in force | supported | `CW-HUM-02`, `CW-HUM-04`, `CW-HUM-05` |
| NIST SP 800-53 Rev. 5, Release 5.2.0, AU-3, AU-3(3) and AU-12 | in force | enforced | `CW-EV-01`, `CW-EV-03`, `CW-RUN-06` |
| NIST SP 800-53 Rev. 5, Release 5.2.0, AU-9, AU-9(3) and AU-10 | in force | supported | `CW-EV-02`, `CW-HUM-07` |
| NIST SP 800-53 Rev. 5, Release 5.2.0, SI-10 | in force | enforced | `CW-ARG-01`, `CW-ARG-02`, `CW-POL-03`, `CW-POL-04` |
| OMB M-26-14 (22 May 2026) | in force | supported | `CW-EV-01`, `CW-EV-02` |
| OMB M-26-05 (23 January 2026) | in force | organisation | none |
| FedRAMP Consolidated Rules for 2026 | in force | organisation | none |
| NIST SP 800-53 Rev. 5, Release 5.2.0, SC-13; FIPS 140-3 | in force | organisation | none |
| NARA AC 11.2026 (21 August 2026) and the guidance it introduces, Parts I and II | guidance | supported | `CW-EV-05` |

<!-- /fact -->

[All pages](../index.md) · [Map these controls to your work](../guides/map-to-your-regulator.md) · [Check a release](../guides/take-it-to-production.md)

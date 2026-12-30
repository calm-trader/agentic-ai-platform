# Banking and investments

For payments leads and auditors. Why can one of two approved wires still stop?

A vote reserves no money. The transaction that records each start
checks the payee limit against payments already under way or sent.

![Both wires fit separately. Once one starts, the other finds an open payment or too little left under the payee limit.](../charts/journey-financial.svg)

## A day in client service

At an [invented bank](../../apps/client_service/README.md), two operators
each request a wire of 30,000 USD from the same customer to the same
payee. Different request keys identify separate payments. The same
pair of reviewers approves each packet of evidence. Both operators resume their requests together.

The [wire declaration](../../apps/client_service/capabilities.py)
limits this payee to 50,000 USD in a rolling day and 100,000 USD over
30 days. The customer limit is 75,000 USD in a day. Both wires together
fit the customer limit. They exceed the daily payee limit.

## What this journey shows

Call the winner the first wire. The [store](../../src/causeway/stores/_sql.py)
counts its amount before the bank replies.
The [race](../../apps/client_service/scenarios.py) checks for one posting
and accepts either result below for the other request.

| First wire when the other tries to start | Protected reason | Caller sees |
|---|---|---|
| Still in flight to this payee | `outcome_open` | `not_permitted` |
| Confirmed, leaving only 20,000 USD | `limit_reached` | `limit_reached` |

Have the site check the operator’s role before calling
[`platform.why`](../../src/causeway/sdk/platform.py) for the protected reason. For an
[open payment](../../src/causeway/stores/_rules.py), look up the first
posting before taking further action. For a limit refusal, check the
window and payee total. A different operator cannot reset it.
The [tests](../../tests/test_app_client_service.py) send two wires of
25,000 USD, refuse the next cent, then allow another wire after time passes.

## Run it

From the checkout root with development extras installed, run the
scenarios. The excerpt shows the split payments and the competing
requests. Remove the pipe to see which reason the operator sees on your run.

```console run
$ python -m apps.client_service.scenarios | sed -n '9,14p;24,25p'
2. Split payment
The cap is 50,000 a day for each payee and 75,000 a day for each customer.
Someone splits a payment into pieces of 20,000.
  Pieces 1 and 2 are approved and go out. Piece 3 to the same payee: told: "limit_reached"
  A piece to a second payee goes out. One to a third payee: told: "limit_reached"
  60,000 left the account. Nobody was even asked to approve what the limit would refuse.
4. Race for the last of the limit
Wanda and Will each hold an approved wire of 30,000 to one payee. Both press go.
```

There are <!-- fact:scenes.client_service -->9<!-- /fact --> scenes.
Compare the race with the changed payee. There the old preview no
longer matches. Have the reviewers check the new details before
requesting a payment again.

### A different route for disputes

<!-- fact:graph.client_service -->

![Opening a dispute can lead straight to a message or go through credit first. Both routes end after the message.](../charts/flow-financial.svg)

<!-- /fact -->

The [dispute workflow](../../apps/client_service/workflow.py) starts
with a coded reason on the customer's transaction. A temporary
[exception](../../apps/client_service/policy.json) lets staff log
the dispute without waiting for a manager. It moves no money.

The bank returns the type of dispute. A deposit account transfer
(`reg_e`) goes to a proposal for temporary credit. If the credit qualifies, a dispute manager
decides whether to agree. A credit card dispute skips that step.
On either path, sending needs
approval from a registered principal, the reviewer for customer
communications. The workflow mentions credit only when it has a credit id. No wire uses this route.

## What the profile demands

The [financial profile](../../src/causeway/profiles/financial/guardrails.json)
requires stronger sign-in and two reviewers for this wire. The app sets the
reviewer role. The [separation rule](../../src/causeway/gateway/transaction_guard.py)
excludes people who requested or approved setup of this payee from
requesting or approving the wire. The [store](../../src/causeway/stores/_sql.py)
ignores setup requests that were [denied, became stale or were confirmed
unexecuted](../../src/causeway/stores/_rules.py).

Check the [bank record](../../apps/client_service/facts.py) as well.
Policy asks whether an instruction exists. At payment the bank checks
the amount against that instruction, the payee version, the callback
and payment clearance. The instruction gives an upper bound per wire.
The example does not consume it as a single-use order.

The operator records the version checked during the callback with
`bank.record_callback(payee_id, ref, version=checked_version)`.
The bank checks it under the same lock it uses to change a payee.
If another version has taken its place, check those details in a new call.

## Compare the reported failures

KF-04 concerns repeated refunds. The [test](../../src/causeway/failures/checks.py)
lowers the resource limit to one sample payment and adds another tool.
The tools must share that total. A larger limit could still admit
several small payments. The test substitutes connections. Read
[the account and its limits](../known-failures.md).

```console run
$ causeway failures --app apps.client_service.app:build --only KF-04 | sed -n 1,2p | cut -d '|' -f1,2
client-service replaced handlers, verifiers, reconcilers, previews, validators, facts, judge and broker
all applicable checks passed
```

## What your organisation still does

The payments team owns screening, independent callbacks and the
binding between a customer instruction and each posting. Test a lost
reply and a duplicate in the payment system. The operations team must
monitor dispute deadlines and preserve communications. Set your own
limits. These figures describe an example and carry no regulatory conclusion.

## Data this profile knows

A label tells the system how to handle a value. A token stands in for
the value. In this table “refused everywhere” refers to the value itself.
The [argument check](../../src/causeway/protect/egress.py) rejects a detected
value that cannot be stored. The [model view](../../src/causeway/protect/vault.py)
can still show the marker `[withheld]`. Detectors can miss data.

<!-- fact:labels.financial.table -->

| Label | What it is | What an uncleared model sees |
| --- | --- | --- |
| `npi` | Nonpublic personal information about a customer | a token |
| `ssn` | Social security number | a token |
| `account_number` | Account number | a token |
| `aba_routing` | Bank routing number | a token |
| `email` | Email address of a customer | a token |
| `us_phone` | Phone number of a customer | a token |
| `consumer_report` | Credit bureau data | a token |
| `pan` | Payment card number | a token |
| `card_security_code` | Card security code, full track or PIN data | nothing: refused everywhere |
| `credential` | Password, PIN, one-time code or key | nothing: refused everywhere |
| `mnpi` | Material nonpublic information | `[withheld]` |
| `restricted_record` | Record of the financial crime team | `[withheld]` |

<!-- /fact -->

A token can reveal the label name. For `restricted_record`, the
[vault](../../src/causeway/protect/vault.py) returns `[withheld]` instead.
The marker itself reveals neither the value nor the label.

## Sources, and who covers what

These are the profile authors’ classifications. Check the sources and
their current status with your own team before relying on them.

<!-- fact:controls.financial.count -->24<!-- /fact --> sources. [What the words
mean](../guides/map-to-your-regulator.md#three-words-used-strictly). For each one
[`controls.json`](../../src/causeway/profiles/financial/controls.json) also says what your
organisation must do, with a link to the source.

<!-- fact:controls.financial.table -->

| Source | Status | Coverage | Shown by |
| --- | --- | --- | --- |
| SR 26-2; OCC Bulletin 2026-13 (17 April 2026) | guidance | organisation | none |
| FINRA 2027 Annual Regulatory Oversight Report, AI section (December 2026) | guidance | supported | `CW-REG-01`, `CW-HUM-01`, `CW-OPS-01`, `CW-OPS-02`, `CW-EV-01` |
| FINRA Regulatory Notice 24-09 (27 June 2024) | guidance | organisation | none |
| 12 CFR part 30, appendix B, III.C.1 (OCC; the other bank agencies have parallel versions) | in force | supported | `CW-HUM-02`, `CW-HUM-04`, `CW-HUM-05`, `CW-ID-08` |
| 15 USC 6802; 12 CFR 1016.11 and 1016.12 (Regulation P) | in force | supported | `CW-POL-06`, `CW-DATA-04`, `CW-DATA-05`, `CW-DATA-06` |
| 17 CFR 248.30 (Regulation S-P, as amended in 2024) | in force | supported | `CW-EV-03`, `CW-DATA-06`, `CW-DATA-07` |
| 23 NYCRR 500.6, 500.7 and 500.12 | in force | supported | `CW-HUM-03`, `CW-POL-05`, `CW-EV-02` |
| PCI DSS v4.0.1, requirement 3.3.1 (including 3.3.1.2), 3.4.1 and 3.5.1 | industry standard | supported | `CW-DATA-03`, `CW-EV-03` |
| PCI SSC AI principles (11 September 2025) | guidance | supported | `CW-ID-08`, `CW-HUM-01`, `CW-OPS-01` |
| FINRA Rule 3110(b)(2), (b)(4) and (b)(6) | in force | supported | `CW-HUM-01`, `CW-HUM-02`, `CW-HUM-03`, `CW-HUM-07` |
| FINRA Rule 2210(a)(2), (a)(5) and (b)(1)(A) | in force | supported | `CW-HUM-01`, `CW-HUM-03`, `CW-HUM-07`, `CW-RUN-05` |
| FINRA Regulatory Notice 26-14 (9 July 2026) | proposed, not law | organisation | none |
| FINRA Rule 4511 | in force | supported | `CW-EV-05` |
| 17 CFR 240.17a-4(b)(4) and (f)(2)(i) | in force | supported | `CW-EV-02`, `CW-EV-05` |
| 17 CFR 275.204-2(a)(7), (e)(1) and (g) | in force | supported | `CW-EV-05` |
| Securities Exchange Act section 15(g) | in force | supported | `CW-FACT-01`, `CW-FACT-02`, `CW-FACT-04`, `CW-DATA-04` |
| Investment Advisers Act section 204A, 15 USC 80b-4a | in force | supported | `CW-FACT-01`, `CW-FACT-04`, `CW-DATA-04` |
| 12 CFR 1005.11 and 1005.13(b) (Regulation E) | in force | supported | `CW-RUN-02`, `CW-RUN-05`, `CW-HUM-01` |
| 12 CFR 1026.13 and 1026.25(a) (Regulation Z) | in force | supported | `CW-FACT-01`, `CW-RUN-02` |
| 31 CFR 1020.320(e); 31 USC 5318(g)(2) | in force | supported | `CW-POL-01`, `CW-EV-03` |
| 31 CFR 1023.320(e) | in force | supported | `CW-POL-01`, `CW-EV-03` |
| 31 CFR 1020.410(a) and 1010.430(d) | in force | supported | `CW-EV-01`, `CW-EV-05` |
| 31 CFR 501.601 | in force | organisation | none |
| 12 CFR 1002.9(a)(2) and (b)(2) (Regulation B) | in force | organisation | none |

<!-- /fact -->

[All pages](../index.md) · [Map these controls to your work](../guides/map-to-your-regulator.md) · [Check a release](../guides/take-it-to-production.md)

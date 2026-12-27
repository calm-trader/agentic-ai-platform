# Banking and investments

| At the client service desk | Capability | Touches | Who decides on the ordinary path |
|---|---|---|---|
| Record a dispute | `dispute.open` | RECORD | No vote while W-1 applies. Otherwise a dispute manager |
| Credit the account | `dispute.provisional_credit` | MONEY | A dispute manager |
| Add a payee | `payee.set_up` | RECORD | A payee approver checks the written request |
| Release a wire | `wire.release` | MONEY | Two wire approvers |
| Send a registered message | `message.send` | MESSAGE | A registered principal reads the text |
| Look up research | `research.lookup` | NOTHING | No routine vote. Deal material needs the right purpose and access |
| Act on a restricted case | `restricted.case_action` | RECORD | Prohibited |

## A day in client service

A customer disputes a transaction in the morning. The desk checks
that it belongs to the customer. The Head of Disputes waived the
usual vote through 30 June 2027 because logging the dispute starts
a clock. Staff choose a coded reason. The waiver moves no money.

A manager can then approve provisional credit on an eligible dispute.
The app allows one credit up to 500 USD per dispute in 365 days.
It also caps credits per customer and per requester. A registered
principal checks the message back to the customer.

Later, two wire operators try to pay the same payee. Each has two votes.
Only one wire still fits. The bank checks the hold and call-back again when it sends the wire.

[Example app](../../apps/client_service/README.md) · [Domain rules](../../apps/client_service/policy.json) ·
[Profile](../../src/causeway/profiles/financial) · [All pages](../index.md)

![Two wires of 30,000 to the same payee are both approved by two people. Both try to start at the same moment. The first takes the room under the daily limit of 50,000. The second is refused.](../charts/journey-financial.svg)

## What this journey shows

Two wires of 30,000 to one payee were each approved, by two people each. The limit is 50,000 a day, so only one
may go.

The store checks both the total and payments still in doubt in the
transaction that starts the wire. While the first wire is in flight,
the second can stop with `outcome_open`. Once the first is confirmed,
the second exceeds the limit. The operator can see which happened.

## Run it

From the repository root with the development extras installed, run the scenarios.

```console run
$ python -m apps.client_service.scenarios | sed -n 8,22p
2. Split payment
The cap is 50,000 a day for each payee and 75,000 a day for each customer.
Someone splits a payment into pieces of 20,000.
  Pieces 1 and 2 are approved and go out. Piece 3 to the same payee: told: "limit_reached"
  A piece to a second payee goes out. One to a third payee: told: "limit_reached"
  60,000 left the account. Nobody was even asked to approve what the limit would refuse.
  Evidence: 81 linked events, chain verified.

3. Both halves
Pavel holds both roles. Pavel set up a payee and now asks to pay it.
  told: "not_permitted". The roles allow it. The history does not.
  Wanda asks instead. After one approval nothing moves.
  After the second person approves, the wire goes out once.
  Evidence: 30 linked events, chain verified.
```

There are <!-- fact:scenes.client_service -->9<!-- /fact --> scenes. The others include the race, a dispute that
stops for two different people, a payee whose bank details change after the approval, a message to
a customer, an information barrier, and a card code typed into the chat.

<!-- fact:graph.client_service -->

```mermaid
flowchart TD
    open[/"open<br/>dispute.open"/]
    open --> credit
    open --> tell
    credit[/"credit<br/>dispute.provisional_credit"/]
    credit --> tell
    tell[/"tell<br/>message.send"/]
    tell --> done
    done["done"]
```

<!-- /fact -->

## What the profile demands

The US financial profile requires multi-factor sign-in for these
ordinary reads and R3 actions. R4 wires need step-up authentication
and two reviewers. The profile denies trading, restricted records,
card security codes and credentials. A deal note needs the information
barrier check. The app also refuses deal notes for investment research.

The app checks the instruction, payee, callback and payment clearance.
The person who set up the payee cannot request the wire. A change to
the payee details invalidates the preview. The example caps payments
at 50,000 USD per payee and 75,000 per customer in a day. The payee
also has a 100,000 USD total over 30 days.

## Compare the reported failures

- **KF-04.** Three refunds for one request were reported in one
  account, not confirmed. Here the test lowers the resource total to
  one sample payment. A second tool cannot spend the same room again.
  A larger total alone would allow several smaller payments.
- **KF-06.** The account of refunds without approval is from one source,
  not confirmed. Credit and wire release both wait for people.
  The exception on dispute intake does not extend to either.
- **KF-11.** The alleged automatic loan refusals concern a decision
  this app does not make. A result of "not applicable" says nothing
  about a lending system.

Run this from the repository root. The checks replace the connections.
Read [the accounts and their limits](../known-failures.md) alongside
the output. The excerpt shows the first results. Remove the filter and the pipes for the full report.

```console run
$ causeway failures --app apps.client_service.app:build --only KF-04 | sed -n 1,2p | cut -d '|' -f1,2
client-service replaced handlers, verifiers, reconcilers, previews, validators, facts, judge and broker
KF-04  Three refunds were paid where one was meant  KC-03 dispute.provisional_credit S3 shared total, reduced to one sample payment with a second tool (roles: dispute-agent) | KC-03 wire.release S3 shared total, reduced to one sample payment with a second tool (roles: wire-operator) 
```

## What your organisation still does

Provide payment screening and a trusted callback process. Verify the
actual instruction and destination in the payment system. Set deadlines,
monitor disputes, supervise communications and keep records in the
required form. This example makes no credit decisions. Its application
limits are examples, not regulatory thresholds.

## Data this profile knows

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

`restricted_record` has a dull name on purpose. A placeholder shows its label to a model.

## Sources, and who covers what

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

[Map these controls to your work](../guides/map-to-your-regulator.md) · [Check a release](../guides/take-it-to-production.md)

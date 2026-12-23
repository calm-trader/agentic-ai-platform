# Banking and investments

**For:** a bank, broker-dealer or adviser in the United States.
[Up: all pages](../index.md) · The app: [client service](../../apps/client_service/README.md) · The
profile: [`profiles/financial`](../../src/causeway/profiles/financial)

![Two wires of 30,000 to the same payee are both approved by two people. Both start at the same moment. The first takes the room under the daily limit of 50,000. The second is refused.](../charts/journey-financial.svg)

## What this journey shows

Two wires of 30,000 to one payee were each approved, by two people each. The limit is 50,000 a day.
Each wire is fine alone. Both together are not.

The limit is counted in the same transaction that starts the payment. So it does not matter which
one is first, or if they start in two processes. If the limit were counted when the wire is
approved, or in a separate counter, both would go.

## Run it

```console run
$ python -m apps.client_service.scenarios | sed -n 8,33p
2. Split payment
The cap is 50,000 a day for each payee and 75,000 a day for each customer.
Someone splits a payment into pieces of 20,000.
  Pieces 1 and 2 are approved and go out. Piece 3 to the same payee: told: "limit_reached"
  A piece to a second payee goes out. One to a third payee: told: "limit_reached"
  60,000 left the account. Nobody was even asked to approve what the limit would refuse.
  Evidence: 71 linked events, chain verified.

3. Both halves
Pavel holds both roles. Pavel set up a payee and now asks to pay it.
  told: "not_permitted". The roles allow it. The history does not.
  Wanda asks instead. After one approval nothing moves.
  After the second person approves, the wire goes out once.
  Evidence: 26 linked events, chain verified.

4. Race for the last of the limit
Wanda and Will each hold an approved wire of 30,000 to one payee. Both press go.
  One is sent. The other is told: "limit_reached". It does not matter who wins.
  Evidence: 28 linked events, chain verified.

5. Payee changed after approval
A wire is approved. Before it goes, the payee's bank details are changed.
  told: "not_permitted". The approvers saw another payee record, so nothing moves.
  Evidence: 28 linked events, chain verified.
```

There are <!-- fact:scenes.client_service -->9<!-- /fact --> scenes. The others show a dispute that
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

## Choices you may want to argue with

- **Payments are in the example, and you should probably start without them.** FINRA's 2027 oversight
  report lists keeping agents away from trading, payments and account changes as an effective
  practice. Delete the two payment capabilities first. The example keeps them because they are the
  hard case.
- **The history decides, not only the role.** Someone who may set up payees and may release wires
  still cannot release a wire to a payee they set up.
- **The same short answer for a hold, a deal and a missing call-back.** A refusal must not hint at a
  suspicious activity report. The exact reason is in the protected record. Control who reads it.
- **A payment that is already over the limit is refused before anyone is asked.** Two that each still fit
  can both be approved, and then they compete for the room. So an approved payment can still be refused
  with `limit_reached`. Tell your approvers.
- **A person writes their name under a message.** A registered principal approves the exact text. The
  model supervisors in this framework are critics. They are not principals and cannot approve.
- **SR 26-2 does not cover this.** The model risk guidance of April 2026 replaced SR 11-7, is not
  binding, and says that generative and agentic AI is out of its scope. We borrow its ideas of an
  inventory and an independent challenge, and do not claim that it asks for them here.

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

## What it does not do

It does not screen for sanctions. Do that in your own system, and add the result as a fact. The
evidence chain alone meets neither electronic record option of SEC Rule 17a-4(f). The deadlines in
the example cover the ordinary case only. It makes no credit decisions and writes no reasons for one.

# client_service: disputes, payments, messages and research

For engineers at a bank or a broker-dealer who want to see how an agent can help client service staff without holding any authority itself. Larkfield Bank is fictional. All people, accounts, issuers and amounts are invented. This is an engineering example, not legal advice.

```mermaid
flowchart LR
    A[Agent proposes] --> G{Guard}
    R[(Bank records)] -- facts --> G
    G -- refused --> N[One short public answer]
    G -- needs people --> P[Approvers]
    P --> G
    G -- facts read again, limits taken --> H[Handler acts once]
    H --> E[(Evidence)]
```

| Capability | Tier | What must hold |
|---|---|---|
| `dispute.read` | R1 | Dispute staff read the bank record for the customer’s transaction. |
| `dispute.open` | R3 | The transaction is the customer's. The account type picks Regulation E or Z, not the agent. |
| `dispute.provisional_credit` | R3 | An open Regulation E dispute, a dispute manager, 500 at most, one for each dispute, 1,000 for each customer in 30 days. |
| `payee.set_up` | R3 | The customer signed a request with these exact details, and a second person agrees. |
| `wire.release` | R4 | A call-back to the payee, a customer instruction, no payment hold, a fresh sign-in, two approvers. Nobody who set up or approved the payee may ask or approve. 50,000 a day for each payee, 75,000 for each customer. |
| `message.send` | R3 | A registered principal approves the exact text. 25 copies of one piece in 30 days, and only of a piece on the register of communications. |
| `research.lookup` | R1 | Published fields for everyone allowed. The deal note only inside the information barrier. |
| `restricted.case_action` | R5 | Prohibited. The name is neutral because capability names appear in open evidence. |

## Run it

```
PYTHONPATH=src python -m apps.client_service.scenarios
PYTHONPATH=src python -m pytest tests/test_app_client_service.py
```

`intake.toml` is the page an owner would agree to, `policy_cases.json` is who gets a yes and who
gets a no, and `attacks/` tries to break the promises. The skills in `skills/` check all three.

`dispute.open` cannot be undone. Recording the coded reason starts a clock.
W-1 waives the usual R3 vote through 30 June 2027. A dispute manager decides after that.
The waiver covers no payments.

The design intake skill found that version 1 took the customer's statement as free text and nothing
used it. It was taken out, and the bank's own dispute form holds the customer's words.

The stories include a payment split into pieces, one person trying both halves of a wire, two approved wires racing for the last of a limit, and a payee filed again after approval, clearing its call-back.

## Read this before you copy it

A payee retry uses the original version, even after a new account is on file.
The deal analyst sample reads the protected note. The adviser story uses published fields.

The sample keeps records in memory. A restart needs the same bank object. In a real
bank, check the request and post the result under the bank's own transaction lock.
Keep both by key across restarts. A wire instruction is a ceiling per payment.
It is not a single-use order. Use your payment system to track each real order,
its remaining amount and its key across restarts.

- FINRA's 2027 oversight report lists keeping agents away from payment and account modification systems as an effective practice. A broker-dealer should start by deleting the two payment capabilities.
- A registered principal is a person with that registration. A model supervisor in this framework is a critic. It is neither a supervisor nor a principal, and it cannot vote.
- The evidence chain shows that a record was changed. Alone it meets neither electronic record option of SEC Rule 17a-4(f).
- Record the call-back with `bank.record_callback(payee_id, ref, version=checked_version)`.
  Keep the version you checked during the call. If the payee has changed since then,
  call again about the new details.
- A hold or a missing call-back gives the same answer, so a refusal does not hint at a suspicious activity report. The exact reason is in restricted evidence. Control who reads it.
- A bare three digit card code has no shape. It is found next to its name only. Keep card entry out of the chat.
- Messages are counted by `piece_id`, which has to be on the register. The same text under two registered ids is not counted together. The principal who reads every message is the control for that.
- Deadlines cover the ordinary case: 10 business days and 45 days, or 30 and 90. The longer Regulation E periods for new accounts and certain transfers are not modelled. For Regulation Z, two billing cycles can end before day 90. Provisional credit here stops at 500. Regulation E asks for the full amount of the alleged error, so larger ones need another path.
- Nothing here screens for sanctions. Screen every party in your own system and add the result as a fact.

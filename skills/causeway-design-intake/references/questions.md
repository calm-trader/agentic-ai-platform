# Interview questions

## The use case
- What does the agent do, in one sentence a customer would understand?
- Who answers for it if it goes wrong? A role held by one person, not a team or a mailbox.
- Who feels the result? Count them. Include people who never use the system.
- Which impact class of the profile fits? The profile lists them in `impact_classes`.
- What are people told? Record the words, the channel, who reviews them, and the evidence
  for any promise or claim of success. If nobody receives a message, say so.
- When will the owner look at it again?

## Each capability
- What changes in the world when this runs? If nothing changes, it is a read.
- Whose data or money is it? Which argument says so? That argument is the `subject`.
- Who may read each output? Name its profile label. Ask why each `OPEN` value can be shown.
- Which strings are ids? Which hold words for a person or a search? How long can each text be?
- Where does text go, even on a search? Check any claim that it stays inside.
- Which numbers change a record? Ask for their units and inclusive bounds.
- For a list, which fact checks each item against the subject and parent record?
  Without that check a person must review the list in order.
- Which kind, initial field and exact number form identify the case? Declare
  `case=Case("request", "request_id", "REQ-#+")`. Keep the subject, step and part stable
  across handovers and releases. Which authorised read supplies the next step?
- Which reads may the model call? List them in `Step.tools`. Treat proposals as data.
  The step calls `run.act(..., part="payment")`. Never use a model call id as the part.
  Who settles open work and sees earlier refusals when a proposal changes?
- For payments, which record ties repeat requests together? Check the total for each currency
  over at least 30 days. A cap on one payment cannot bound the sum.
- What has to be true first, and which system knows it? That is a fact. "The user said so" is not.
- Which fact can lift a rule's other facts? Include the `unless` fact and the usual facts.
- Who may say yes? Not the role that asks for it. Always, or only sometimes? If only sometimes, write
  the moment in `asked_when`, so that the owner sees that it usually happens without a person.
- How is it undone, by whom, and does the person get back what they lost?

## Words and notes
- For `say.<id>`, who owns the text? Which single action supplies each slot? Write
  `about`, `when`, `text` and every channel with its data class. For fixed words, write
  `about = "fixed"` and `when = "done"`. The signed run identifies the recipient.
- Record who is actually asked. An action may need approval while its confirmation needs
  none. For quotations ask when the public source was reviewed and when that review ends.
- Which information needs to survive the run? Which record owns it, and who
  may read, update and erase it through the record's capability?
  Ask which labels the value accepts and which fact or person permits the change.

## Choosing a tier

| Tier | It fits when | What it brings |
|---|---|---|
| 0 | Public or harmless text | |
| 1 | Reads internal or protected data | |
| 2 | Writes something that can really be undone | a verifier and an idempotency key |
| 3 | Reaches a customer or citizen, or moves money | a person for free text and payments unless waived |
| 4 | Large money, access rights, filings | two people, and a fresh sign-in |
| 5 | No agent may do this | always refused |

Write `touches` as a list. A read takes `nothing` alone. Use `record` for a change to a
file. Include every effect. A notice ending a benefit takes both `message` and `right`.
Money, messages, rights, care, system changes and anything irreversible start at tier 3.

The registry accepts a prohibited read at tier 5 with `nothing` and no
handler. The intake script flags that combination as `INTAKE-TIER`.
Report the mismatch. Keep the effect truthful.

### An exception

Only the domain pack can waive review of each call. Read its `no_person` entry with the owner.
Record the capability and version in `[[exceptions]]`. The use case owner must acknowledge it.
Ask who decides after it ends, why waiting would cause harm and which record grounds the action.
Escalate waivers for money or free text to a person. Never write an acknowledgement yourself.

## What must never happen
- What would be in the newspaper?
- What would the regulator ask first?
- What would the person affected say?

For each answer write what stops it, as `kind:name`:

| Kind | Name | Means |
|---|---|---|
| `prohibited` | a capability at tier 5 | the agent may never do it |
| `limit` | a capability | a cap or a total in its declaration |
| `fact` | a fact | a rule asks for it, including as an `unless` condition |
| `rule` | a rule id | a deny or require rule |
| `approval` | a capability | a person always decides |
| `people` | in words | software does not stop it. The owner has to accept that. |

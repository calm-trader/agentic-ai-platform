# Interview questions

## The use case
- What does the agent do, in one sentence a customer would understand?
- Who answers for it if it goes wrong? A role held by one person, not a team or a mailbox.
- Who feels the result? Count them. Include people who never use the system.
- Which impact class of the profile fits? The profile lists them in `impact_classes`.
- When will the owner look at it again?

## Each capability
- What changes in the world when this runs? If nothing changes, it is a read.
- Whose data or money is it? Which argument says so? That argument is the `subject`.
- Which protected data goes in or comes out? Use the profile's label names.
- What has to be true first, and which system knows it? That is a fact. "The user said so" is not.
- Who may say yes? Not the role that asks for it. Always, or only sometimes? If only sometimes, write
  the moment in `asked_when`, so that the owner sees that it usually happens without a person.
- How is it undone, by whom, and does the person get back what they lost?

## Choosing a tier

| Tier | It fits when | What it brings |
|---|---|---|
| 0 | Public or harmless text | |
| 1 | Reads internal or protected data | |
| 2 | Writes something that can really be undone | a verifier and an idempotency key |
| 3 | Reaches a customer or citizen, or moves money | a named approver |
| 4 | Large money, access rights, filings | two people, and a fresh sign-in |
| 5 | No agent may do this | always refused |

If it cannot be undone, it is at least 3, unless the owner acknowledges an exception. In doubt take the higher one: a tier is easy to lower
later with evidence, and hard to raise after an incident.

### An exception

The tier measures how much harm a write can do. Whether it can be undone is a second question. A
standard letter that takes nothing away cannot be unsent, and still does little harm. For such a
write the owner can acknowledge an exception in `[[exceptions]]`. The script accepts it only if:

- the code has the waiver `# causeway: allow CWL203 -- reason` at that capability;
- it names the version in the code, so that a new version needs a new exception;
- the owner of the use case acknowledges it;
- the capability carries no amount and no free text.

It stays visible as "look at" here, and as a condition in the release gate. Never write one for the
owner. Nobody signs it with a key, so call it acknowledged and not signed.

## What must never happen
- What would be in the newspaper?
- What would the regulator ask first?
- What would the person affected say?

For each answer write what stops it, as `kind:name`:

| Kind | Name | Means |
|---|---|---|
| `prohibited` | a capability at tier 5 | the agent may never do it |
| `limit` | a capability | a cap or a total in its declaration |
| `fact` | a fact | a rule demands it |
| `rule` | a rule id | a deny or require rule |
| `approval` | a capability | a person always decides |
| `people` | in words | software does not stop it. The owner has to accept that. |

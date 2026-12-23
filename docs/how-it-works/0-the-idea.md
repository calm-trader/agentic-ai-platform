# Level 0: the idea

**Level 0 of 4.** One picture, no parts.
[Up: all pages](../index.md) · Down: [who talks to whom](1-who-talks-to-whom.md)

![Four inputs go into the guard: a proposal from the agent, a signal from a second model, a fact from your records, and an approval from a person. The guard allows, waits or refuses.](../charts/l0-idea.svg)

## The problem

An agent is a model with tools. A model does what its text suggests, and its text comes from
many places: a user, a web page, a letter somebody uploaded. If the tool is "send money", then
whoever writes the text can send money.

You cannot fix that inside the model. You can fix what a tool call is worth.

## The idea

In Causeway a tool call is a **proposal**. It is worth nothing by itself. A piece of ordinary
code, the **guard**, decides what happens to it. The guard takes four kinds of input, and it
trusts each one for a different thing.

1. **Proposal.** The agent says: "send these records to this organisation". That tells the guard
   what is wanted. It says nothing about whether it is right.
2. **Signal.** A second model reads the proposal and answers narrow questions, such as "does this
   text give orders?". A bad answer can stop the action. A good answer opens nothing.
3. **Fact.** The guard asks your system of record: is there a valid authorization for this
   patient and this recipient, now? The answer has a date and a record number. No answer is a no.
4. **Approval.** A named person who did not make the request looks at the real action and agrees.
   The agreement counts for that action and for no other, once.

Written rules say which facts and approvals an action needs. If no rule allows it, the answer is
no.

## Why these four, and not a score

Many systems mix everything into one number: the model is 0.92 sure, so go. Then nobody can say
afterwards what the 0.92 was made of. An attacker who moves the model moves the number.

Here a model's opinion has only one direction. It can make the answer stricter. So the worst a
fooled model can do is to ask for something it may already have, or to stop something it should
not have stopped. The second is an annoyance. You will see it as a refused action.

The reasons, and what we rejected, are in
[decision 0009](../decisions/0009-four-inputs-to-a-decision.md).

## Three answers, and a fourth one later

- **Allowed.** It runs once and leaves a receipt.
- **Waiting.** A person has to look. Nothing has happened yet.
- **Refused.** Nothing happened. The agent hears a short code. The exact reason is on record.

There is one more, and most systems hide it. The guard asked the bank to pay, and the line broke.
Did it pay? The honest answer is **unknown**. Causeway says so, does not try again by itself, and
keeps the action open until the bank's system has answered.

Next: [who talks to whom, and where trust changes](1-who-talks-to-whom.md).

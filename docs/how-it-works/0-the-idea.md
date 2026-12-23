# Level 0: the idea

**Level 0 of 4.** One picture, no parts.
[Up: all pages](../index.md) · Down: [who talks to whom](1-who-talks-to-whom.md)

![Four inputs go into the guard: a proposal from the agent, a signal from a second model, a fact from your records, and an approval from a person. The guard allows, waits or refuses.](../charts/l0-idea.svg)

## The problem

An agent is a model with tools. A model does what its text suggests, and its text comes from many places: a
user, a web page, a letter somebody uploaded. If the tool is "send money", whoever writes the text may be
able to send money. No model today resists this reliably, so the check has to be outside the model.

## The idea

In Causeway a tool call is a **proposal**. Ordinary code, the **guard**, decides what happens to it. The
guard takes four kinds of input, and trusts each one for a different thing.

1. **Proposal.** The agent says: "send these records to this organisation". That tells the guard what is
   wanted. It says nothing about whether it is right.
2. **Signal.** A second model reads the proposal and answers narrow questions, such as "does this text give
   orders?". A bad answer can stop the action. A good answer does not allow it.
3. **Fact.** The guard asks your system of record: is there a valid authorization for this patient and this
   recipient, now? The answer has a date and a record number. No answer is a no.
4. **Approval.** A named person who did not make the request is given the real action and agrees. The
   agreement counts for that action and for no other, once.

Written rules say which facts and approvals an action needs. If no rule allows it, the answer is no.

## Why these four, and not a score

If everything is mixed into one number, such as "0.92 sure", nobody can say afterwards what it was made of,
and an attacker who influences the model changes the number.

Here a model's opinion can only make the answer stricter. The worst a fooled model can do is to ask for
something it may already have, or to stop something that should have gone through.

The reasons, and what we rejected, are in [decision 0009](../decisions/0009-four-inputs-to-a-decision.md).

## Three answers, and a fourth one later

- **Allowed.** It runs once and leaves a receipt.
- **Waiting.** A person has to look. Nothing has happened yet.
- **Refused.** Nothing happened. The agent hears a short code. The exact reason is on record.

There is one more. The guard asked the bank to pay, and the connection broke. Nobody knows whether it paid,
so the action is **unknown**. Causeway does not try again by itself, and keeps the action open until the
bank's system has answered.

Next: [who talks to whom, and where trust changes](1-who-talks-to-whom.md).

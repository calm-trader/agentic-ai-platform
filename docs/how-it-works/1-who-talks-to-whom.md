# Level 1: who talks to whom

**Level 1 of 4.** Causeway as one box, and everything around it.
Up: [the idea](0-the-idea.md) · Down: [the parts inside](2-the-parts.md)

![The agent and its model sit in an untrusted zone. They can only propose to Causeway. A member of staff starts the run. Causeway talks to your systems, a reviewer and a model provider, and an auditor reads its evidence.](../charts/l1-context.svg)

[How to read the charts](../index.md#how-to-read-the-charts)

## The lines that matter

**The agent and everything it reads are not trusted.** That includes the model, its prompt, the documents it
was given and what other agents told it. The only door is `run.act(...)`: a capability name, its arguments,
and a key.

**The person at the start is trusted for who they are.** Your sign-in says who that is, and Causeway cannot
check it. If your identity provider, which the chart does not show, says the wrong thing, everything after
it is wrong. The person, the purpose and the one patient or customer are signed when the run starts, and the
agent cannot change them later.

**Your systems of record are trusted for facts.** The guard asks them closed questions, and no text from the
model goes into a question. They are also where the action finally happens.

**The judge model is trusted for a warning only.** Data goes to it, so it needs an entry in the model
catalogue. Values it is not cleared for reach it as tokens.

**The approver is trusted for one decision.** They get a packet that the guard made from the action itself.
The agent may add a note, and the note is marked as the agent's.

## What each side holds

| | Holds | Never holds |
|---|---|---|
| Agent | Tokens, short answers, receipts | Keys, passwords, exact reasons, real protected values |
| Causeway | The signing key, the store, the rules | Your users' passwords |
| Handler | One credential for one action, for two minutes by default | A credential for anything else |
| Your systems | The real data | Any need to trust the agent |

The agent also gets real values if you say so. If a model has a contract that covers a kind of data, you can
clear it for that label. From then on the run is marked, and [what it can send is limited](data.md).

## Where the box ends

Causeway runs as a library inside your Python service, or as a tool server that speaks the Model Context
Protocol. The blue box has an identity of its own only if you deploy it that way: as its own process, under
its own operating system user, with the only network path to your systems. As a library it shares the
agent's process, and code there can go around it. The [threat model](../threat-model.md) says what that
means.

Next: [the parts inside the box](2-the-parts.md).

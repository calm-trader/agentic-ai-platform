# Level 1: who talks to whom

**Level 1 of 4.** Causeway as one box, and everything around it.
Up: [the idea](0-the-idea.md) · Down: [the parts inside](2-the-parts.md)

![The agent and its model sit in an untrusted zone. They can only propose to Causeway. Causeway talks to your records, your approvers, a judge model and your identity provider.](../charts/l1-context.svg)

[How to read the charts](../index.md#how-to-read-the-charts)

## The lines that matter

**The agent and everything it reads are not trusted.** That includes the model, its prompt, the
documents it was given and what other agents told it. The only door is `run.act(...)`: a
capability name, its arguments, and a key.

**The person at the start is trusted for who they are.** Your sign-in says it, and Causeway takes
that as given. It cannot check it. If your identity provider says the wrong thing, everything
after it is wrong. The person, the purpose and the one patient or customer are fixed when the run
starts, and are signed. The agent cannot change them later.

**Your systems of record are trusted for facts.** The guard asks them closed questions, and no
text from the model goes into a question. They are also where the action finally happens.

**The judge model is trusted for a warning only.** It is a place where data goes, so it needs an
entry in the model catalogue. Values it is not cleared for reach it as tokens.

**The approver is trusted for one decision.** They see a screen the guard made from the action
itself. The agent may add a note, and the note is marked as the agent's.

## What each side holds

| | Holds | Never holds |
|---|---|---|
| Agent | Tokens, short answers, receipts | Keys, passwords, exact reasons, real protected values |
| Causeway | The signing key, the store, the rules | Your users' passwords |
| Handler | One credential for one action, for two minutes by default | A credential for anything else |
| Your systems | The real data | Any need to trust the agent |

The agent also gets real values if you say so. If a model has a contract that covers a kind of
data, you can clear it for that label. From then on the run is marked, and
[what it can send is limited](data.md).

## Where the box ends

Causeway runs as a library inside your Python service, or as a tool server that speaks the Model
Context Protocol. The arrows on the chart only hold if nothing goes around them. In one process,
code can go around. The [threat model](../threat-model.md) says plainly what that means.

Next: [the parts inside the box](2-the-parts.md).

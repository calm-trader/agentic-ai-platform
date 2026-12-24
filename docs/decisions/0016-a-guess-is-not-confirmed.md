# 0016 A right guess is not confirmed

**Status:** Accepted
**Date:** 2026-12-23 · [All decisions](README.md)

## The problem

A run holds real values that its agent sees only as a token, or as `[withheld]`. The guard used to compare
everything an agent wrote with all of them. If the agent typed a protected value in clear, the guard put the
label on it, and an action that does not accept this label was refused.

So the refusal told the agent that its guess was right. A reviewer put 32 possible medications into one
message to the patient. The message was refused when one of them was the hidden one. By halving the list
they found it among 64 in six calls. With notes to itself, an agent found a birth date among 33,000 days in
fifteen.

The refusal gave no reason, but the fact that it came was the answer. A short code, as in [decision
0014](0014-exact-reasons-stay-private.md), does not help here.

## Four options

| | Option | |
|---|---|---|
| a | Recognise only values that this run was shown in clear | **Taken** |
| b | End the run after a match with a hidden value | Rejected |
| c | Do nothing the agent can notice, and record it for a person | **Taken, together with a** |
| d | Limit how often an agent may try | Only the budget that each run has anyway |

## The decision

The guard keeps two sets for each run: the values it holds, and the values it **showed**. It reacts only to
the second. A match with a value that was never shown changes nothing for the agent, and writes a protected
event. Those can be counted for one person and one subject, across runs.

If a text was shown first and turns out later to hold a protected value, the label goes on the run. After
that every send is judged alike, whether its text holds the value or not.

## Why this gives nothing away

Recognising a value has one use: to stop an agent from passing on what it read. If it writes a value that
nobody showed it, it guessed, or it has the value from somewhere else. Stopping it then protects nothing,
and tells the agent that it was right.

## Rejected

- **End the run (b).** Then the end of the run is the answer, one yes or no for each run, and starting a run
  is cheap. It also punishes an honest agent that repeats what its user wrote.
- **Rely on a limit (d).** Fifteen tries were enough for a birth date. No useful limit is that low. The
  budget of a run makes it slower and does not stop it.
- **Compare a repeated request by its real values.** Under a used idempotency key, a right guess was then
  answered as a repeat and a wrong one as a conflict. So the guard compares what the agent wrote, with each
  token as a token. A typed value never equals a token, right or wrong.
- **Give every text a token.** If an agent got a token for its own words, it could compare it with the token
  of the hidden value. So its own text never gets a token that matches one. This holds for a search and for
  a note as well.
- **Say "invalid" for a hidden value that does not fit.** An argument that does not accept a label answered
  "invalid request" or "not permitted", depending on the value behind the token. Now it is always the second.

## What it costs

- If a user types a patient's diagnosis into the request, and the agent passes it on, the guard lets it. It
  sees a value it did not show, writes that down, and does nothing.
- Somebody has to read those records. Nobody is called when they appear.
- Eight limits stay open. They are in the [threat model](../threat-model.md#guessing-a-hidden-value).

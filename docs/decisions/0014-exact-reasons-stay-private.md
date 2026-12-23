# 0014 The exact reason for a refusal stays private

**Status:** Accepted
**Date:** 2026-12-22 · [All decisions](README.md)

## The problem

"Denied: information barrier" tells the asker that there is a deal. "Denied: Part 2 record" tells them that
the patient had treatment for substance use. In some cases a hint is itself an offence. 0.1 gave the
exact reason to the caller, and so to the model, and so into the conversation.

## The decision

The caller gets one of seven short codes. The exact reason goes to the protected part of the evidence.
`platform.why(...)` reads it for a person who gives a name and a reason, and that read is recorded.

A rule may set `disclose_reason` when the reason is harmless and helps, such as "sign in again".

## Rejected

- **Tell the agent, so that it can correct itself.** That is also how it learns to get around. The codes
  still say whether another try makes sense.
- **Tell the user and not the model.** Both end up in the same conversation.
- **One code for everything.** Then a wrong argument and a system that is down look the same, and
  support cannot help.

## What it costs

- People are annoyed by "not permitted". Your support team needs access to the reasons, and rules for
  using it.
- It is harder to develop with. Use `policy simulate`, which shows the reason and touches no real data.
- It does not hide everything. How long an answer takes, or that a limit is reached, can still say
  something.

# 0021 Words to a person are an effect

**Status:** Accepted
**Date:** 2026-12-23 · [All decisions](README.md)

| Problem | Decision |
|---|---|
| A reply promises a result | Check the source before speaking |

## The problem

A customer may rely on “refunded” even if the payment is still waiting. A correct payment record is little help if the reply contradicts it.

## The decision

Compile registered statements into guarded messages. Fill their slots from one action with
the right subject and outcome. A claim of completed work needs a verified effect. Fixed words
need no action. Even an [open or partial undo](../how-it-works/states.md#what-an-undo-changes) blocks a new statement.
A quotation needs a unique, reviewed public source with a current review.

Check that the caller may receive the words before sending them. A
repeat may confirm delivery while withholding the original words.

Allow original wording through a message capability with the usual review rule. Build the
closing report from stored summaries, outcomes and recorded early refusals.
It takes no prose from the caller.

## Rejected

- **Ask a model to check the reply.** Two models can agree on a false promise.
- **Approve a template and let the agent fill the amount.** One changed number can make the whole
  sentence false.

## What it costs

Teams maintain words, slot patterns, channels and review dates. Joining facts from different
actions takes separate statements or a reviewed message. Under a waiver a false message may
only be found later. Direct display by the application bypasses the
[message checks](../how-it-works/3-one-action.md#words-to-a-person).

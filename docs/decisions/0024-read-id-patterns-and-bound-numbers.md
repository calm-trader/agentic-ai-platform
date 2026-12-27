# 0024 Read id patterns and bound numbers

**Status:** Accepted
**Date:** 2026-12-24 · [All decisions](README.md)

| Problem | Decision |
|---|---|
| An id can carry instructions. A valid integer can set an excessive limit | Read the pattern at registration. Check each value against the declared limits |

## The problem

A permit number can start with the right prefix and still contain a
sentence. A loan term of 25 million days has the right type. Both
values can reach a handler that trusts the declaration.

## The decision

Read the syntax of an id pattern. Refuse white space and unbounded
repetition of letters, even in words joined by punctuation. Allow
variable digit counts such as `r"PT-\d+"`. Limit the whole id to 64
characters for an open repeat and 128 for a bounded pattern.

A stored address can use `holds_address=True` for unbounded letters
and a limit of 254. The white space rule still applies. Separately,
test sample addresses, card numbers, social security numbers and keys
to catch missing declarations. Samples miss other spellings.

On an effect, require `minimum` and `maximum` for each integer and
decimal except the bound amount. Payment ceilings leave the low end open.
Set both bounds on a price, discount or rate even when it is the bound amount.
Check the range on every call and show it to the reviewer.

## Rejected

- **Probe with sample sentences.** A required prefix can keep every
  sample out and still admit a paragraph after the prefix.
- **List forbidden words.** A different spelling or language passes.
  The same word may belong in an ordinary name.

## What it costs

Teams must know their [id formats and number ranges](../guides/build-a-capability.md#how-to-choose-an-id-pattern-and-number-bounds).
Some real ids need a shorter reference. The reader rejects back
references and conditional patterns. It relies on a private parser
in the standard library, so Python upgrades need tests.

An id can still name the wrong record. A range can still be too wide.
Check the operation against the record before making the change.

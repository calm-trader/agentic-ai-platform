# 0006 No required packages in the core

**Status:** Accepted. Extras changed in 0.2
**Date:** 2026-09-18 · [All decisions](README.md)

## The problem

This is the part that everything else has to trust. A bad package in it would be invisible and would
reach everything.

## The decision

The core needs Python and nothing else. Hashing, signatures with a shared secret, the store and the rule
loader use the standard library.

There are three extras: `systemone` for a hosted judge, `crypto` for ECDSA signatures, and `dev` for tests
and tools.

`crypto` is new in 0.2. The standard library has no public key signatures, and writing our own would be
worse than any dependency. So the three industry profiles do need one package in production, or a
`Signer` that calls your key service.

## Rejected

- **Pydantic for the types.** Nicer messages. But an auditor reads these types to understand what is
  trusted, and plain dataclasses need no other knowledge.
- **YAML for policy.** Nicer to write. JSON is enough, and it needs no parser from outside.
- **A logging library for evidence.** Evidence is not logging. A log may lose lines.

## What it costs

- More checking code of our own, which can have bugs of our own.
- The strict JSON loader and the canonical encoding had to be written and tested.
- People who like Pydantic will wrap the types.

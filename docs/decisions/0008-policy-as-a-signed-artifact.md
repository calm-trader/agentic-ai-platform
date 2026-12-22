# 0008 Policy is data, with a version

**Status:** Accepted. Semantics changed in 0.2
**Date:** 2026-09-18 · [All decisions](README.md)

## The problem

Rules about permission end up as `if` lines all over the code, in a prompt, or in a service that only one
team can read. Then nobody can say why something was allowed in March, or what a change would do.

## The decision

A `PolicyPack` is a JSON file with a name, a version and a digest. The engine that reads it is **pure**: the
same input gives the same answer, and it reads nothing else. A deny wins. No match is a no. There are
no priorities.

## Changed in 0.2

- **Two kinds of pack.** A guardrail pack may deny and require, and sets the demands for each tier. A
  domain pack may allow, only in its own domains. In 0.1 any pack could do anything, and joining two
  could make one weaker. A test tries hundreds of random pairs.
- **A third effect, `require`.** It adds a condition and grants nothing.
- **`diff`** names each change as widening, tightening or neutral. If it cannot tell, it says widening.
- **Loading is strict.** A misspelt key is an error with its place in the file. In 0.1 it was ignored, and
  so was the rule it belonged to.
- **Packs are not signed, although 0.1 said they could be.** The `Signer` has a place for it, and nothing
  uses it yet. Protect the file with your repository and your pipeline. Its digest is on record.

## Rejected

- **OPA and Rego.** A serious choice, and you may well use it. For a framework that people must be able to
  read in an hour, a small rule model is easier.
- **Rules inside the capability.** What an action is and who may use it change at different times and
  belong to different people.
- **Priorities.** Familiar from firewalls, and a steady source of surprises.

## What it costs

- Each new action needs a rule before it works. Every team reports this as a bug once.
- JSON is not pleasant for a hundred rules.
- A team that wants to loosen a guardrail finds that it cannot. That is right, and has to be explained.

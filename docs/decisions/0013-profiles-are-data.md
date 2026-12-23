# 0013 An industry is data, not code

**Status:** Accepted
**Date:** 2026-12-22 · [All decisions](README.md)

## The problem

A hospital, a bank and an agency need different words, rules and times. The easy way is one version of the
framework for each. Then a repair in one is missing in the others, and nobody can compare them.

## The decision

One engine. A profile is a folder with three JSON files: `profile.json` (labels, purposes, retention, what
production needs), `guardrails.json` (rules) and `controls.json` (each legal source, its status, who covers
it, which check shows it, and what people must do).

Two rules keep `controls.json` honest. An entry that claims "enforced" must name a check. And each entry
says whether the source is in force, final, proposed, guidance or an industry standard.

## Rejected

- **A subclass or plug-in for each industry.** Code can do anything, so a reviewer would have to read all
  of it.
- **A switch such as `hipaa=True`.** It suggests that a setting makes you meet a law.
- **Only a mapping table in the documentation.** Nobody runs a table. These are read by the gate and tested.

## What it costs

- Some needs do not fit in data. Then you write a fact provider or a handler.
- Law changes. Someone must own each profile and look at it on a date.
- A folder that lists sources can look like a promise. That is why each page repeats that it is not.

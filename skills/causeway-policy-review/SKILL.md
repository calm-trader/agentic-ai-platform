---
name: causeway-policy-review
description: Reviews a Causeway policy pack and what changed in it. Explains in plain words who can now do what they could not do before, finds rules that can never match, facts nobody supplies and purposes that are too broad, and runs the repo's table of cases through the real engine. Use this whenever a policy.json or guardrails.json changes, someone asks "why was this denied", "can we just allow this", "loosen this rule", "add a role" or "who can do what", or before any policy change is merged, even if the change looks trivial.
---

# Policy review

Answers one question: **who can do something tomorrow that they could not do today, and did
somebody agree to that?**

Use it on every change to a pack, and once on a new pack. Do not use it for changes to a
capability's own limits or labels: `diff` does not see those (`causeway-capability-review` does).

## Run the check first

    git show main:my_team/policy.json > /tmp/live.json
    python <this skill>/scripts/check_policy.py --app my_team.app:build \
        --cases policy_cases.json --old /tmp/live.json

`--old` is the pack that is live. Without it the check cannot see a change, and says so.

## Explain the change

For each `WIDENING` write one sentence without framework words: who, what, to whom, under which
condition, and one example of a real person it now covers. "max_age 60 to 86400" becomes "a
consent taken back this morning no longer stops a release this afternoon". `diff` says widening
when it cannot tell. If you can show that nothing gets wider, say why.

Then read the whole pack, because a bad rule that did not change is not in the diff:

- **Waivers.** Read each `no_person` reason, role, end date and the fact that replaces review.
  Require four words or more. Exclude system actions with text and lists without item checks.
  Review renewals as widenings. For money the provider must cover the amount.
- **Bare rules.** For an effect other than a compiled statement, look for a person or a fact
  about the subject or resource. General approval cannot establish that the record exists.
- **Purposes.** Is each one needed for this rule? Compare with `intake.toml`. A parent purpose,
  or a second one "to be safe", opens the data to work nobody described.
- **Roles.** Would the people who hold the role be surprised that they can do this?
- **Rules together.** All matching rules apply and a deny wins, but one ALLOW is enough. Is there
  a second ALLOW that reaches the same action with fewer facts?
- **Facts.** Does `holds` get a real `True` or `False`? Is `max_age` short enough if a fact can change?
- **Exceptions.** An added `unless` widens access. Name the record that can confirm it
  and the facts that this one `require` rule skips. Check a fresh yes, a missing answer
  with all the usual facts, and a no with one of those facts missing. Check that other
  rules still apply. Ask for a person in a separate rule.
- **Guardrails.** Does the pack repeat a guardrail in weaker words, so readers trust the wrong one?

Check each `say.<id>` has a narrow allow rule. It needs no waiver. Explicit review
rules still count. Check the recipient's choice of channel. For `say.quote` check the
public source and review date. After `holds_address=True`, test the 72-hour review for money
and labelled messages, even under a waiver. The person who changed it cannot approve.

A lasting note needs a pack that owns `memory`, permission for `memory.keep` and a fact
about the owner or a person. Check `memory.forget` separately. Owning the domain registers
both operations and grants neither.

## The table of cases

`policy_cases.json` is a list. Every capability needs one case that is permitted and one that is
refused. Give the exact `reason` for a refusal, or a case can pass because of a typo.

    {"name": "no consent, no release", "capability": "record.release",
     "arguments": {"case_id": "C-1", "partner": "north"}, "purpose": "claims_handling",
     "subject": "PH-1001", "roles": ["clerk"], "auth": "multi_factor",
     "facts": {"consent_on_file": false},
     "expect": "deny", "reason": "fact_missing:consent_on_file"}

`expect` is `allow`, `review` (a person decides) or `deny`. A fact you leave out is missing.
Name the tenant on each case if the app serves several.
Policy can also trim an answer instead of refusing it, and then the effect is still `allow`. For a
read, add `"fields": [...]` with exactly what this person gets back; `[]` means nothing. Add a
case for every widening, so the next reader sees what was meant.

Exercise both outcomes for fixed words and lasting notes. Simulation cannot create a
verified receipt. For a statement about an action, put a missing action in the table
(`no_such_action`) and test the permitted case in the app with an actual receipt.
Check waiting and wrong-subject actions there too. Never treat a simulated denial as
proof of delivery.

## What blocks

Exit code 1 blocks: a widening nobody accepted, a rule that never matches, a rule with no way to
supply its facts, a permission without purpose or role, a case that fails or is missing. Exit code 2
means nothing was checked. A purpose or role that is too broad blocks on your word.

## Only a person can decide

The policy owner accepts a widening. They write `accepted_widenings.json`, passed with
`--accepted`. It is tied to these two packs, so it cannot cover a later change. Never write it
for them.

    {"from": "<digest of the live pack>", "to": "<digest of the new pack>",
     "accepted_by": "Director of Claims", "widenings": [{"path": "rules[...]", "reason": "..."}]}

If the digests are wrong, the check prints the right ones.

## Report

Verdict, the widenings in plain words with who has to agree, then rules that do nothing or too
much. If nothing got wider, say so in one line.

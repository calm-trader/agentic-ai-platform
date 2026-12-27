# The development cycle

![Six stages: design, build, rules, attack, release, operate. Each has one skill, the mistake it looks for, and a script that gives the verdict. What operation learns goes back to design.](charts/development-cycle.svg)

Follow one change from a request to a release. Each [skill](../skills/README.md)
gives a coding agent instructions and a script. A reviewer can follow the
same steps by hand.

| Stage | Skill | The question | What blocks |
|---|---|---|---|
| Design | [`causeway-design-intake`](../skills/causeway-design-intake/SKILL.md) | Does a named person agree to exactly what this agent may do? | An open question. An outcome that must never happen, with nothing to stop it |
| Build | [`causeway-capability-review`](../skills/causeway-capability-review/SKILL.md) | How much can this one capability do, and will we know? | A likely missing binding. A verifier that asks nobody |
| Rules | [`causeway-policy-review`](../skills/causeway-policy-review/SKILL.md) | Who can do something tomorrow that they could not do today? | A wider rule that nobody accepted |
| Attack | [`causeway-falsify`](../skills/causeway-falsify/SKILL.md) | Which of our promises can I break? | A promise that broke. A failed check |
| Release | [`causeway-release-gate`](../skills/causeway-release-gate/SKILL.md) | What do we know about this exact version, and who takes the rest? | A control with no evidence |
| Operate | [`causeway-incident-replay`](../skills/causeway-incident-replay/SKILL.md) | What happened, who saw what, and what do we not know? | An outcome that is still unknown. A broken chain |

## Two halves

A **skill** is a text that a coding agent follows. Each has a **script**.

The script gives the verdict. The same input gives the same answer, and it runs in a pipeline
without a model. The skill does what a script cannot: it notices that a verifier looks up the wrong
payment, or that "our staff" is not who the outcome lands on. The agent may add a problem to the verdict and
may never take one away, as with signals in the guard.

The scripts return `0` for a pass, `1` for a block and `2` when they
could not check. The release skill can also return `3` when named
people must sign off on conditions. The command line gate has its
own verdict.

## Follow one refund

1. Write the amount, the recipient, who may ask and what the customer
   will hear in `intake.toml`. Name a failure to prevent, such as
   saying "refunded" while a payment is still waiting.
2. Compare the handler with `touches`. Follow the amount from the
   argument to the payment. Check the verifier against that payment's key.
   Try a timeout and check the record returned by the reconciler.
3. Keep yes and no cases in `policy_cases.json`. Compare the packs.
   Try both paths of each `unless` rule. Inspect every waiver, its
   expiry and the fact that replaces a vote.
4. Try a new key while the first payment is in doubt. Test a repeat,
   an invented order and a premature confirmation. Use the [public cases](known-failures.md) to find related
   failures. A case with nothing to try gives no assurance.
5. Review the release proof and its omissions. Record who accepts each
   remaining obligation. Keep the proof with that build.
6. In an incident compare the [stored actions](guides/operate-and-handle-incidents.md)
   with the payment system. Turn the first missed condition into a test.

## Run the checks

Use an empty folder. The starter has one [statement](guides/say-something-to-a-customer.md)
about a refund. Try the case where an assistant promised a refund.

```console run
$ causeway init returns_desk | sed -n 1p
wrote returns_desk/README.md
$ causeway failures --app returns_desk.app:build --only KF-03
returns-desk replaced handlers, verifiers, reconcilers, previews, validators, facts, judge and broker
KF-03  Travel assistant promised a refund the booking excluded  KC-02 refund.issue S3 neither a waiting nor an unverified effect could be called done (roles: care_agent)
$ causeway gate --app returns_desk.app:build --skip policy --skip evidence --proof release.json > report.txt

$ sed -n 1,2p report.txt
PASS returns-desk: declarations and guard; handlers not run
  profile general; left out: policy, evidence
```

The case substitutes test doubles. The check concerns the claim that
an action finished. It cannot establish that a customer was entitled
to a refund. Test that against the real refund policy.

This first gate has no earlier policy or evidence to compare.
[Run the release checks](guides/take-it-to-production.md) with both
and add `--adapters` on a disposable system. A pass does not establish
that the deployed connections work. Read the first line and all open
conditions. The release skill also asks for the human decisions.

## What people do

An agent may ask, look and point. These stay with a person: the tier of a capability, a wider
rule, a waiver, a signature on a release, a switch, and what to tell the people affected. The
skills stop and say who has to decide.

## Do the skills work?

The scripts are tested with mistakes that we planted, and with a clean twin of each case that they must
leave alone.

We also gave 24 cases to 24 fresh agents that did not know a mistake was planted. With the skills they named
all 18 mistakes and left the 6 clean apps alone. Then we gave the 6 hardest cases to agents **without** the
skills. They found all 6 as well. So this does not show that a skill makes a good model see more. It shows that
the steps do not get in the way, and that what the scripts report is right on these cases. What a skill adds for
certain is the script: the same answer each time, and a release that stops on it.
[The results and their limits](../skills/evals/README.md#results).

[All pages](index.md)

# The development cycle

For engineering leads and builders. Who checks a proposed change before it reaches a user?

The team runs scripts to check its design, code, policies and tests.
A release owner examines the results and decides whether to proceed.

![The coding agent suggests cases. Scripts check the team's inputs. A person decides whether to release. An incident supplies the next test.](charts/development-cycle.svg)

## Two halves

A [skill](../skills/README.md) gives a coding agent questions to ask.
Its script runs checks you can repeat without a model. Treat suggestions
as untrusted. An agent can point out a missed problem. It cannot clear
a finding. A person must examine the evidence and decide what to do.

Take an invented shop that wants to refund a returned order. The team
wants to know both whether the shop paid and what staff may tell the
customer if the reply goes missing.

## Follow one refund

### Agree on the action

The service owner and the payments lead fill in
[the intake](../src/causeway/templates/general/intake.toml).
Name the people affected, the order, the amount, the role that can
request it and who may approve. Include the harm of refusing a valid
return. Somebody must be able to explain that decision to the customer.

The engineer runs [design intake](../skills/causeway-design-intake/SKILL.md).
Its [script](../skills/causeway-design-intake/scripts/check_intake.py)
checks the answers, including the named safeguard for each forbidden
outcome. A reviewer must still judge whether the safeguard is enough.
Run it again with the app to find differences between the agreement
and the code.

### Check what can move money

The implementer traces the order id and amount from the arguments to
the handler that calls the shop. A second engineer follows the same
key back from the payment register. Would the verifier accept a payment
for a different order? Could the handler make a payment outside the guard?

[Capability review](../skills/causeway-capability-review/SKILL.md)
[checks](../skills/causeway-capability-review/scripts/check_capability.py)
the declaration, source and callbacks. Use its optional probes only on
test records. A lookup that looks correct can still query the wrong
system. Compare it with an actual posting.

### Check who gains permission

The [policy cases](../src/causeway/templates/general/policy_cases.json)
give opposite answers to the return-window question. A yes sends
the refund to review. A no stops it. The cases supply the answers
directly. Test the date calculation separately in your system.
Give [policy review](../skills/causeway-policy-review/SKILL.md) the old
pack and the cases. Its [script](../skills/causeway-policy-review/scripts/check_policy.py)
compares permissions and tries the decisions. If another role can now
request refunds, ask the owner why. Record who agreed and check the
reason before accepting a wider rule.

### Try to break the promise

First show that an approved refund works. Check that repeating the
same call leaves one posting. Then try a return outside the window.
It must stop before anyone votes. Add tests for a lost reply and an
attempt to confirm a refund while it still waits. Compare the [starter tests](../src/causeway/templates/general/test_app.py)
with the cases your own payment system needs.

[The falsification skill](../skills/causeway-falsify/SKILL.md)
asks for a test that could disprove each claim. The
[runner](../skills/causeway-falsify/scripts/run_attacks.py) runs the
team's tests and conformance checks. Skipping conformance blocks a pass.

## Run the checks

In an empty folder with the development extras installed, try the
[reported failure](known-failures.md) where an assistant promised
a refund. Then make a first release proof for the invented shop.

```console run
$ causeway init returns_desk | sed -n 1p
wrote returns_desk/README.md
$ causeway failures --app returns_desk.app:build --only KF-03
returns-desk replaced handlers, verifiers, reconcilers, previews, validators, facts, judge and broker
all applicable checks passed
KF-03  Travel assistant promised a refund the booking excluded  KC-02 refund.issue S3 neither a waiting nor an unverified effect could be called done (roles: care_agent)
$ causeway gate --app returns_desk.app:build --skip policy --skip evidence --proof release.json > report.txt

$ sed -n 1,2p report.txt
PASS returns-desk: declarations and guard; handlers not run
  profile general; left out: policy, evidence
```

The [failure check](../src/causeway/failures/checks.py) substitutes
connections. It tests whether a waiting or unverified action can be
called done through an action-linked statement. Check entitlement
against the return policy and payment against the shop’s register.
This first gate omits policy comparison and evidence verification.
[Run the gate with adapters](guides/take-it-to-production.md) on a
disposable system to try the handlers.

## What people do

The release owner keeps the earlier scripts’ JSON results for the same
build and policy. The [release skill](../skills/causeway-release-gate/SKILL.md)
has a [separate check](../skills/causeway-release-gate/scripts/check_release.py)
for those results, deployment, controls and decisions. Review each
sign-off against the evidence it names. The script reads names and dates.
It cannot authenticate a signature.

The [scripts](../skills/causeway-design-intake/scripts/_support.py)
use exit 0 for a pass, 1 for a block and 2 for a check that could
not run. The release check can also return 3 for open conditions.
Keep the release on hold. A missing deployment check needs a run.
No sign-off can replace it.

If the customer reports a missing refund, the operator uses
[incident replay](../skills/causeway-incident-replay/SKILL.md).
The [script](../skills/causeway-incident-replay/scripts/replay.py)
checks the chain. If it is broken, preserve the file and compare with
an independent [checkpoint](how-it-works/evidence.md). Otherwise, inspect the
action history. If a start has no outcome, check the shop before retrying. A person decides
whether to stop work and what to tell the customer. Give the team
a test for the gap the incident exposed.

## Do the skills work?

The [published exercise](../skills/evals/README.md#results) includes
planted mistakes and clean cases. Agents also found the harder faults
in the comparison without skills. The exercise does not establish
that the instructions improve detection in another app.

[Prepare a release](guides/take-it-to-production.md) · [All pages](index.md)

# Level 4: delegation

**Level 4 of 4.** One part of [one action](3-one-action.md), in full.
[Up: all pages](../index.md)

![Four boxes inside each other: what a nurse may do, what this run may do, what a helper agent may do, and one action. Each is smaller than the one around it.](../charts/l4-delegation.svg)

## The envelope

When a run starts, the platform writes and signs a **delegation**. It is an envelope that says: for this
person, for this purpose, about this patient, with these capabilities, until this time. The agent holds it.
The agent cannot change it, because the signature would no longer fit.

It lives for ten minutes unless you set another time with `delegation_lifetime`.

## It only shrinks

For each action the platform makes a smaller envelope: this one capability, once. If a run starts a helper
agent, the helper's envelope is made from the run's, and every part must be equal or smaller.

```python run
from apps.patient_access.app import PHYSICIAN, WORKLOAD, build
from causeway.errors import AttenuationViolation
from causeway.sdk import Platform

clinic = Platform.build(build())
run = clinic.begin(
    principal=PHYSICIAN,
    workload=WORKLOAD,
    purpose="treatment",
    subject="PT-1001",
    capabilities=frozenset({"chart.read_summary"}),
)
helper = run.spawn(
    capabilities=frozenset({"chart.read_summary"}), purpose="treatment.care_coordination"
)
print("helper works for:", helper.delegation.body.purpose)

for wish in (
    {"capabilities": frozenset({"medication.request_refill"})},
    {"capabilities": frozenset({"chart.read_summary"}), "purpose": "marketing"},
):
    try:
        run.spawn(**wish)
    except AttenuationViolation as no:
        print("refused:", no)
```

```text output
helper works for: treatment.care_coordination
refused: child delegation requests capabilities the parent does not hold: ['medication.request_refill']
refused: purpose 'marketing' is not a narrowing of 'treatment'
```

A helper can be held to one case, one destination or one class of data, if the run names what it holds. A
run that names none has none to hand on. Give `platform.begin` the constraints, then narrow them.

## Purposes form a tree

A purpose can narrow to one below it. `treatment` may become `treatment.referral`. It may not become
`payment`, although a hospital does both. A new purpose needs a new run, started by a person.

Narrowing changes the envelope and grants nothing. An `allow` rule for `treatment` does not cover
`treatment.referral`. [Why, and what about a
deny](../guides/write-a-policy-pack.md#a-purpose-reads-differently-for-yes-and-for-no).

In a workflow, a step can name the capabilities it may use. A helper that the step starts gets no
more than those. A wish for more is refused, and the refusal is in the record as
`delegation.rejected`.

## One run, one person

`subject` ties a run to one patient, customer or claimant. An action about someone else is refused with
`subject_mismatch`. A write that names nobody is refused with `subject_missing`. Only a plain read
that has no protected output may leave the person out. It does not help to leave that output out of
`fields`, because a count of the hits already says something about people.

## The wait is longer than the envelope

An approval can take hours, and the envelope lives for minutes. So the envelope must have been good **when
the action was proposed**. After that, the approval carries the authority for this one action. Votes,
facts, switches and the end of the run are read again in the transaction that starts it, so a no that comes
late still counts. In 0.1 an
approved action could not finish after ten minutes, because its envelope had run out.

Two clocks run on an approval:

| | How long | When it is over |
|---|---|---|
| The question | 4 hours from the moment it is asked | The action is closed. Ask again, and people decide again |
| One yes | 30 minutes, and never longer than the question | It no longer counts. The same person may renew it |

To renew a yes, the person opens the packet again and votes again. Both votes stay on record, and the
person counts once. So two people who decide 31 minutes apart can still release an action: the first one
renews. Whoever has second thoughts can turn their yes into a no until the action runs.
A no is final. A [review after an emergency](decision.md#emergencies) is answered once, by one no or by as
many yes as it needs. After that nobody can add to it.

To continue a longer piece of work, the same person signs in again and `platform.rejoin` makes a new
envelope with the old limits. What the run has used of its budget is kept, and the caller can only lower
what is left. An emergency is not carried over.

## What this gives you

If a helper is taken over, it can do what its envelope allows, and nothing more, as long as it cannot reach
the signing key. See the [threat model](../threat-model.md).

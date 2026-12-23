# Level 4: protected data

**Level 4 of 4.** One part of [one action](3-one-action.md), in full.
[Up: all pages](../index.md)

![A case number is swapped for a token before the agent sees it. The agent uses the token. The guard puts the value back, checks whether it may go there, and only then hands it to the target system and the reviewer.](../charts/l4-data.svg)

## Labels come from the source

A field gets a label because of where it comes from, not because of how it looks. The list of labels belongs
to the profile: `phi` in a hospital, `account_number` in a bank, `ssn` in an agency. You put the label on
the output of the capability that reads the field.

```python
outputs=(
    OutputSpec("income", "privacy_act_record"),
    OutputSpec("case_status"),
)
```

Only fields you declare come back. If your handler returns more, the rest is dropped.

A caller can ask for fewer with `fields`. Without it, all of them are released, and then the consent
fact, the reviewer's packet and the disclosure record name all of them. Every label among the outputs
ties the read to the run's subject, also when the caller did not ask for that field.

## The agent works with tokens

```python run
from apps.patient_access.app import PHYSICIAN, WORKLOAD, build
from causeway.errors import PolicyDenied
from causeway.sdk import Platform

clinic = Platform.build(build())
run = clinic.begin(
    principal=PHYSICIAN, workload=WORKLOAD, purpose="treatment", subject="PT-1001"
)
chart = run.act("chart.read_summary", {"patient_id": "PT-1001"})
print("the agent sees:", chart.output["next_appointment"])

# A token the model made up means nothing.
made_up = {
    "patient_id": "PT-1001",
    "channel": "patient-portal",
    "body": "See you on [PHI:aaaaaaaaaa].",
}
try:
    run.act("patient.send_portal_message", made_up, key="message-1")
except PolicyDenied as refusal:
    print("made-up token:", refusal)
```

```text output
the agent sees: [PHI:jmfpakcooa]
made-up token: invalid_request
```

The same value gives the same token within one run, so the agent can see that two fields match. A token from
another run is refused. When a workflow ends, its tokens are dropped and the run can start nothing new.

Before any rule, limit or person looks at the action, the guard puts the real values back.

For some labels even the token would say too much. There the agent sees `[withheld]`.

## A right guess looks like a wrong one

An agent that cannot read a value can still guess. It can write 32 possible diagnoses into one message and
see whether the message is refused. In an earlier build it was refused exactly when one of them was right.
Six calls were enough to find a hidden medication among 64.

So the guard compares what an agent writes only with values that this agent was **shown in clear**. If it
was shown a value and types it out again without its token, the guard recognises it and treats it by its
label. If it writes a value it was never shown, nothing changes that the agent could notice: no refusal, no
label, no token. The match goes into the protected record. A person can count them. One is usually innocent,
because users type such things into their request. Many, from one person about one patient, look like
guessing.

This gives up no protection, because the agent cannot copy a value that nobody showed it. What stays open is
in the [threat model](../threat-model.md#guessing-a-hidden-value), and the options we did not take are in
[decision 0016](../decisions/0016-a-guess-is-not-confirmed.md).

### If the agent guesses

An agent that was not shown a value may still write it: "is it 1971-02-11?". The guard does not
react to a right guess in any way the agent can see. There is no token, no label and no refusal
that a wrong guess would not get. It writes a protected event, and `hidden_values_written(store)`
counts them for each person and subject, for somebody to look at.

This takes away the *confirmation*, not the guess. Know what it leaves open:

- A capability, fact or rule whose *result* depends on the hidden value confirms it. A lookup by
  birth date is such a capability.
- Values are matched exactly. A value that was shown and is then said in other words is not
  recognised. After a restart, or in a second process, the exact words are not recognised either.
  Then only the mark below controls what happens to it.
- A run and every run it starts count as one reader. What one was shown, all were shown.
- The time an answer takes is not covered.

## If a model may see the value

You can clear a model for a label, in its `ModelCard`. The provider's agreements must cover it, and a
provider that keeps your data or trains on it is never cleared.

Then the run is marked: it has seen this label in clear. From that moment it can only send to places that
accept the label. The mark never comes off. A model that has read a diagnosis can repeat it in words that no
pattern will find, so the control is on where the text may go.

Rules look at the mark too. When such a run changes something and gives a text with it, a `deny` or
`require` rule for the label applies, also when nothing in the text is recognised. The check whether an
*argument* accepts a label does not look at the mark. It would stop nearly every write of the run. So if a
label must never get into some record, write a rule for it.

## Patterns are a backstop

The framework also looks for the shape of US social security numbers, card numbers, bank routing numbers,
email addresses, US phone numbers, and a card security code next to its name. It catches some accidents. It
does not find names, addresses or diagnoses. Do not call it detection of health information, and do not
build a control on it.

## What goes into the record

| Part | Holds | Who can read it |
|---|---|---|
| Open | Ids, codes, counts, times. A fixed list for each kind of event | Whoever can read the store |
| Protected | Arguments, exact reasons, facts, results | `store.protected()` asks who signed in and why, and refuses another tenant. Each read is an event, and so is a refusal for another tenant |
| Approval packet | What the approver is shown, in clear | `platform.approvals.look()` asks the same, and refuses another tenant. Each look is an event, and nobody can vote without one |

The queue, `platform.approvals.pending(reader=...)`, shows no values, and only the reader's own tenant.
Which roles of that tenant may read any of this is for your screen to decide. The guard reads packets for its own work
without an event, through `store.approval()`. Your own screens should use `look`.

A field that is not on the list for its event is an error, not a warning. In 0.1 a social security number
could end up in the open log. [Every event and its open fields](../reference/events.md).

## Memory and retrieval

`run.retrieve` filters by tenant, right, purpose, person, case, class and label *before* it searches. So a
result count cannot hint at a document the person may not see. A document that is handed out in clear marks
the run, like any other clear value.

- A document about a person or a case goes only to a run that names this person or case.
- A document whose class is not on the card of your app's `agent_model` is left out. If the app names no such
  model, your own code is the reader and gets it.
- After that, no model whose card is lower gets anything from this run. That includes the judge, because an
  agent can copy the page into the letter that the judge reads. So the judge's card names the classes too.
  The store keeps the class next to the labels of the run, so this also holds after a restart and in
  another process.

`run.remember` keys every note to its tenant and its run, person or case. The note keeps the labels and the
class of what its run has read, and a run that reads the note has read them too. It refuses a card security code.
Working notes go when the run ends. The memory in this repository lives in the process. For real use,
connect your own.

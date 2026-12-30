# Protected data
<a name="level-4-protected-data"></a>

For builders and auditors. Which values can a model see or send on?

![A clinic agent drafts a reminder using a token. The guard restores the date for review, rejects unknown tokens and checks again before the portal handler runs.](../charts/l4-data.svg)

A clinic gives its agent a **token**, a placeholder for the appointment date.
The agent can copy it into a reminder. The guard checks whether the real date
may go to the patient portal. A **label** says what kind of data a value holds.
A **mark** records the kinds of data the run has read. Both matter because an agent can repeat a fact
in different words. The clinic is a local example.

## Labels come from the source

Declare each output with a profile label or explicitly choose `OPEN`. The clinic
[labels the appointment](../../apps/patient_access/capabilities.py) as protected
health information. A detector looking at a date cannot tell whose visit it describes.

The [guard](../../src/causeway/gateway/transaction_guard.py) checks the returned record.
A read with a subject binding must return the subject. A multi-tenant read must also
return its tenant. Missing required values or a mismatch stop release. Read these ids
from the record. Copying them from the request would defeat the check.

[Output selection](../../src/causeway/protect/outputs.py) starts with the declared fields.
Policy, a `fields` request and the handler's [grant](../guides/connect-your-systems.md#credentials)
can each narrow that set. An omitted selection leaves the other limits in force.
An empty `fields` list is refused. An unlabelled nested record drops out because
nothing declares its contents. Leaving a field out does not remove the subject check.

## The agent works with tokens

The vault keeps the value for this run. Here a coordinator asks for just the
appointment, then tries an invented token before using the real one.
Use the sample clinic's clock so that the staff sign-ins are current.

```python run
from apps.patient_access.app import COORDINATOR, PHYSICIAN, WORKLOAD
from causeway.contracts.human import DecisionOutcome
from apps.patient_access.capabilities import READ_CHART, SEND_MESSAGE
from causeway.errors import ApprovalRequired, PolicyDenied
from apps.patient_access.scenarios import Clinic

with Clinic().platform as clinic:
    run = clinic.begin(
        principal=COORDINATOR, workload=WORKLOAD, purpose="treatment", subject="PT-1001",
        capabilities=frozenset({READ_CHART, SEND_MESSAGE}),
    )
    chart = run.act(READ_CHART, {"patient_id": "PT-1001", "fields": ["next_appointment"]})
    token = chart.output["next_appointment"]
    print("The agent sees", token)
    for key, date in (("invented", "[PHI:aaaaaaaaaa]"), ("reminder", token)):
        message = {
            "patient_id": "PT-1001", "channel": "patient-portal",
            "body": f"Your next visit is {date}. Bring your meter.",
        }
        try:
            run.act(SEND_MESSAGE, message, key=key)
        except PolicyDenied as refusal:
            print(key, refusal)
        except ApprovalRequired as wait:
            print(key, "needs a clinician")
            packet = clinic.approvals.look(
                wait.approval_id, reader=PHYSICIAN, reason="check the visit reminder",
            )
            clinic.approvals.vote(
                approval_id=packet.approval_id, approver=PHYSICIAN,
                outcome=DecisionOutcome.APPROVED, packet_digest=packet.packet_digest,
                now=clinic.clock(),
            )
            sent = run.act(SEND_MESSAGE, message, key=key)
            print("Verified", sent.verified)
```

```text output
The agent sees [PHI:hokejifime]
invented invalid_request
reminder needs a clinician
Verified True
```

The [vault](../../src/causeway/protect/vault.py) can issue equal tokens for equal record
values under the same label in a run. It tags agent-written values separately. A token
from another run cannot restore a value here. Some labels hide even the match. The
agent sees `[withheld]` and has no token to copy.

When the vault searches for copies, an accent typed separately counts the same
as one built into a letter. For example, both spellings of “Café” match.
“Cafe” stays distinct. The vault keeps the original spelling for the handler.
It looks for known values in other text from four characters on, counting
combining marks separately. Label short values wherever they occur.

For a new action the guard restores the value before checking the arguments, facts
and limits. In the [full reminder scenario](../../apps/patient_access/scenarios.py)
the packet shows the clinician the actual date. The coordinator repeats the same request after
[approval](approvals.md). Only after fresh checks and a recorded start does the handler send the date.

Ending the run drops its vault. A restart also loses that local mapping. A matching
repeat can use a stored request even when a new use of the same token fails.
Keep the key and arguments as written. See [how a restart works](../decisions/0015-tokens-and-a-mark-on-the-run.md#what-it-costs).

## If a model may see the value

A [model card](model-budget.md) names the labels the agent may read in clear. With no agent card, the
guard starts with no clear labels. If the decision requires `redact_protected_fields`,
even a cleared agent gets a token or `[withheld]` for protected output. The
[general profile](../../src/causeway/profiles/general/profile.json) requires this for `personal`.

The store records labels shown in clear before releasing the result. Keeping a value
behind a token adds no clear label by itself. Even a masked read can still tie a later
note to the subject. A separate [judge call](judgment.md) uses the judge's own card
and can add clear labels to the same run.

For new requests, the guard, memory writer and model gateway [combine marks](../../src/causeway/protect/egress.py)
from the run with recent marks for the same tenant and principal. The
[store](../../src/causeway/stores/_sql.py) looks back 24 hours for matching subjects.
If either run names `NOBODY` (no particular subject), the subjects need not match.
The lookup uses the time of the mark. It can include a read made after the
second run began. It cannot predict a later read.

## Check where the words go

| Check | What must fit |
|---|---|
| Argument | The field must accept each carried label. The guard refuses data it may never store. |
| Ordinary outbound action | The capability must accept the carried labels and the run's clear labels. Two labels can share a sensitivity class and still require separate permission. |
| Destination | The channel must cover the class read and the classes of the labels involved, including declared and carried data. A set of destination names alone means `PUBLIC`. |
| Compiled statement | The registered slots and channel control what leaves. The destination check skips the run's read marks for these words. |

Put `accepts_labels` on a message body that sometimes carries protected data. A token
counts even when its value stayed hidden. A clerk who read a regulated document cannot
send ordinary prose to a public destination about the case. A [fixed statement](../guides/say-something-to-a-customer.md#fixed-words)
on an allowed channel can still go out.

Search terms sent outside also need a permitted destination. `destinations=INSIDE`
declares that text stays in your organisation. The handler must keep that promise.
Write policy for internal records that must never accept text from a marked run.

## Patterns and links

[Detectors](../../src/causeway/protect/detect.py) scan even `OPEN` results. They recognise
some numbers, addresses and credential shapes. In arguments they scan prose for numbers
and check ids for credentials too. An order number can resemble a card number. An
unfamiliar secret can slip through. Keep the labels.

A detected link in prose needs a usable host listed in the argument's `links`.
The agent's note for the reviewer cannot carry detected links. The review packet also flags possible links,
including bare sites and text like `Priority:high`. A colon alone does not trigger refusal.

Text for people rejects hidden formatting, with exceptions for joiners in some scripts
and emoji. Reviewers can see joiner positions. Incoming tool text is cleaned, with spaces
for hidden controls. Compare text that must stay exact inside the handler. The guard
screens a receipt's `external_ref` like an open field before returning it.

## If the agent guesses

A match against a value the agent never saw in clear does not by itself trigger
a visible refusal. That would confirm the guess. [Masking tests](../../tests/test_masking_attacks.py) cover replies
that echo a token and a guess together. Investigators can use
[`hidden_values_written`](../../src/causeway/evidence/replay.py) to count events that report a match. One event can cover several labels.
A lookup whose result depends on a guess can still reveal it. See the
[limits](../threat-model.md#guessing-a-hidden-value).

Use [`platform.approvals.look`](../../src/causeway/human/decisions.py) for a packet and
[`store.protected`](../../src/causeway/stores/_sql.py) for restricted event
detail. These paths record reads with a reader and reason. Your service
must check the reader's role. Direct access to working rows can bypass that record. Restrict store access separately.

## Memory and retrieval

A document can raise the run's class. A note can carry it into a later run.
Follow [the next reader](knowledge.md) or [check the evidence](evidence.md#reading-it).

[Back to one action](3-one-action.md) · [All pages](../index.md)

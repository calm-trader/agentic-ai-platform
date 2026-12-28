# One action, from proposal to receipt
<a name="level-3-one-action-from-proposal-to-receipt"></a>

For evaluators and builders. How does a proposal reach a result?

A yes lets the guard check the refill again. The guard records a start
before calling the handler, the function that changes the clinic record.

![A new refill reaches a prescriber only after the guard checks authority, the order and model signals. A repeat can leave the sequence early.](../charts/l3-one-action.svg)

A care coordinator asks for a refill of an existing prescription. The
prescriber decides whether to approve the request. The clinic still
has to check the order when it acts. This example runs against
[synthetic clinic records](../../apps/patient_access/records.py).

## Before anyone votes

**Identify the request.** The agent supplies a tool name, arguments and
a key to use again if the call repeats. The run supplies the
[signed authority](delegation.md). A run groups work for one requester.
The guard verifies the signature and scope, finds the tool and checks
whether an operator has stopped work.

For a new call it restores hidden values, validates the arguments and
builds the [intent](contracts.md), the record of what the agent wants to
do. The [refill declaration](../../apps/patient_access/capabilities.py)
binds the patient, prescription and pharmacy to specific arguments.
A different patient fails the subject check. The guard also checks what
[data may leave](data.md).

**Check for a repeat.** The guard can recognise an exact repeat
with [tokens for hidden values](data.md) in the same run before restoring them. A held key with different arguments
can stop here. A matching call may pick up a wait or return an earlier
result. Only a new proposal needs a new action record.

**Ask the clinic.** The [rules](../../apps/patient_access/policy.json)
let a coordinator request a refill for treatment. The guard checks the rules
before it asks for facts. Is the coordinator on the care team? Does the
prescription still qualify? The [clinic provider](../../apps/patient_access/facts.py)
answers from its records. If policy already refuses, the guard skips the judge.

For this write, a [judge](judgment.md) scores the risk of hidden
instructions and disclosure. The example uses an offline judge.
The guard applies the [decision](decision.md),
checks the run and limits, then saves a packet for a prescriber.
The packet shows the patient, drug, dose and refills left.
`ApprovalRequired` means the action is waiting. A refusal and an
expired request have [different histories](states.md#after-a-person-says-no).

## What happens after a yes

![The guard obtains a grant before the store spends approval. The handler works outside that transaction, so a lost reply can leave the refill in doubt.](../charts/commit-action.svg)

While this step waits, it can still read or return a reply locally.
A new write or [statement with delivery](../../src/causeway/sdk/speech.py)
must wait.
A vote alone sends nothing. Repeat the call in the same run with the
same key and arguments. [The run](../../src/causeway/sdk/run.py)
recognises the pending call. The guard resumes the stored action.

- **Before the start**, it checks for a stop and verifies the original
  authority. It compares the build, checks the [votes and preview](approvals.md)
  and looks for conflicts.
  It reads facts again, applies policy with the earlier signals and
  checks the switches. A credential broker issues a short-lived grant
  to use this tool on this prescription.
- **At the start**, the [store](../../src/causeway/stores/_sql.py)
  checks the run, votes, limits and deadlines under lock. It spends
  approval and records `started` in one transaction. A stop recorded
  while the broker was working can still win.
- **After the start**, the guard checks grant expiry once more.
  The [handler](../../apps/patient_access/capabilities.py)
  compares the order with the approved preview and checks that it still
  qualifies. It subtracts one refill and records the request by key.
  The verifier checks that the key is present. The guard filters the
  output and saves the outcome.

If the order has changed, this handler can report `NotExecuted` before
it writes. If it writes and the reply is lost, the caller may have no
receipt. **Check the external record before doing anything more.**
A failed verification also needs [investigation](crash-and-recovery.md).

The [guard reference](../reference/guard-steps.md) lists the
<!-- fact:steps.entry.count -->19<!-- /fact --> entry steps and
<!-- fact:steps.commit.count -->12<!-- /fact --> commit steps, including
checks for [lists](lists.md) and statements.

## Words to a person

The verifier finds the request key. The sample saves the prescription id,
without contacting a pharmacy. It proves neither delivery to the pharmacy
nor dispensing. A registered statement can say exactly what
the record supports. Sending it to the portal is another action.
[How to choose the words](../guides/say-something-to-a-customer.md)

## Follow a refill request

The [clinic helpers](../../apps/patient_access/scenarios.py) catch the
pause, open the packet and cast the vote. Try this from the checkout.

```python run
from apps.patient_access.app import COORDINATOR, PHYSICIAN, REFILL
from apps.patient_access.scenarios import Clinic
from causeway.errors import PolicyDenied

clinic = Clinic()
run = clinic.run(COORDINATOR, "treatment", "PT-1001")
ask = {"patient_id": "PT-1001", "prescription_id": "RX-3001", "pharmacy": "pharmacy-harbor"}
pause = clinic.waits(run, REFILL, ask, "refill-1")
print(run.report().lines[0].outcome, len(clinic.records.refills))
clinic.decide(pause.approval_id, PHYSICIAN)
print("After the vote", len(clinic.records.refills))
receipt = run.act(REFILL, ask, key="refill-1")
print("After resume", len(clinic.records.refills), receipt.verified)
print(run.say("refill_asked", action=receipt.action_id, channel="patient-portal").text)
print([line.outcome.value for line in run.report().lines])

try:
    run.act(REFILL, ask | {"patient_id": "PT-1002"}, key="refill-2")
except PolicyDenied as refusal:
    print("Different patient", refusal.public_code, len(clinic.records.refills))
else:
    raise AssertionError("the run is for one patient")
```

```text output
waiting 0
After the vote 0
After resume 1 True
Refill asked for.
['done', 'done']
Different patient not_permitted 1
```

The [report](reports.md) shows the refill request and its confirmation
separately. A portal delivery cannot tell you who read it. The last
request changes the patient. The run still covers only the original
patient, so the clinic records no second refill.

## What the agent is told

The [tool adapter](../../src/causeway/adapters/tools.py) gives short
answers. An uncertain write needs special care.

| Code | What to do |
|---|---|
| `not_permitted` | Stop. Follow any specific instruction about a stale request. |
| `denied` | A person refused. Tell the requester. |
| `invalid_request` | Check the arguments and the tool schema. |
| `token_expired` | Read the record again and repeat with the new token. |
| `needs_approval` | Wait for a reviewer. |
| `limit_reached` | Check the limit or run budget. |
| `unavailable` | Check the system and the action record before retrying. |
| `duplicate` | Check the original action id. No second effect ran. [Another run](../../tests/test_guard_failures.py) gets no output from the first. |
| `outcome_unknown` | The adapter says `unknown`. Stop and investigate. |

The reply status can differ from the [stored state](states.md). A call
still in progress can give `outcome_unknown`. A person can confirm delivery
of a single action and get `done` with `verified=False` or `None`.
Check `verified` and `next` before claiming success. For `part_done`,
report the counts and stop.

For an expired token, `run.act` raises `PolicyDenied` with the specific
reason and public code `invalid_request`. A [workflow](runtime.md)
can resume from `blocked`. An authorised operator can look up a recorded
reason with [Platform.why](contracts.md#who-may-read-the-reason).

[All pages](../index.md) · [The parts](2-the-parts.md) · [States and keys](states.md) · [The ten rules](what-cannot-go-wrong.md)

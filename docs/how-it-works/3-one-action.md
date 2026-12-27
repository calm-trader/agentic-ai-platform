# Level 3: one action, from proposal to receipt

![One action goes down through the entry steps, may wait for a person, and then goes through the commit steps to a receipt. Each step can stop it.](../charts/l3-one-action.svg)

The names on the chart are the names in the code. There are
<!-- fact:steps.entry.count -->19<!-- /fact --> steps on the way in and
<!-- fact:steps.commit.count -->12<!-- /fact --> around the effect. [Each step in one
line](../reference/guard-steps.md).

## Before anyone votes

The guard verifies the [delegation](delegation.md) and checks the stop switches.
It can recognise an [exact repeat with tokens](../decisions/0015-tokens-and-a-mark-on-the-run.md#what-it-costs)
before restoring values. For a new proposal it restores tokens and checks the arguments.
Bindings tell it where to read the subject, resource, amount, currency and destination. A caller cannot give the guard one amount and the handler another.

After matching the subject, `resolve_statement` looks up any cited action. The guard then checks
[what may leave](data.md), the key and whether this is a repeat. Some refusals happen before
there is a stored proposal.

The guard checks the rules before asking for facts. For an argument with `resolves` it asks the
named provider about each reference. An unresolved reference stops the request. If the facts
already rule it out, the judge sees nothing.

The [decision](decision.md) may call for a person. The packet shows the actual values, preview,
number bounds, links, open outcomes for the subject, [earlier noes](states.md#after-a-person-says-no)
and any emergency exceptions.
The agent's note is separate.

While an action waits its step can read and reply. It cannot queue or start
another effect. A statement with a delivery callback has to wait too.

## What happens after a yes

| Point | What the guard checks |
|---|---|
| Resume | The envelope was valid at proposal time. The capability version and build still match |
| Votes | Enough current votes, no conflict, the same action and the same release or preview |
| Fresh decision | Resolve statements again, fetch facts again and apply current policy. Reuse the earlier judge signals |
| Credential | Check audience, environment, resource, key, invocation scope, allowed fields and expiry within 15 minutes |
| Start transaction | Check the run, open payments, later undo, switches, conflicts, limits, votes, build and expiry of facts, grant and any waiver. Spend approval and record `started` |
| Handler | Call the other system. For a list, check for a stop and use a separate grant and key per item |
| Result | `check_result` compares record ids. Verify the effect, restrict the output and record the outcome |

Only the start is atomic. The remote call can succeed while its reply is lost.
[Crash and recovery](crash-and-recovery.md) shows why that needs a separate state.

## Words to a person

| Route | Where the words come from |
|---|---|
| `run.say` | A registered statement, either fixed or about one stored action |
| `run.quote` | One current, reviewed public passage for this tenant or shared with all tenants |
| A message capability | Text for a person, normally reviewed on each call |

A domain rule must allow the compiled capability. For a statement about an action, the tenant,
subject, capability and [outcome](states.md) must match. A read more than five minutes old is
too old. A completed effect needs a verified receipt.

The agent supplies no slot values. The source binds the resource, amount
and currency. They must fit the run. A confirmation spends no money.
The proposed list gives the number requested. Only a receipt can say how
many finished. A named output needs a matching pattern and a done result.
Check [what an undo changes](states.md#what-an-undo-changes) before citing the action.

The guard checks permission to return `text` before delivery. The preview
and sender get the rendered words. Show `Said.text` to the intended reader.
A repeat may confirm delivery with the words withheld. Give the agent
`Said.for_agent` so protected slots stay masked.

An explicit `Statement.approval` asks for review. An inherited approval names who can vote if
needed. With no delivery callback, success means the words were returned. With one, the built-in
check requires an external reference. Neither proves a person read the message.

A quotation goes to the reply channel. The citation must identify one unlabelled public passage
with a current `reviewed_until` date. It must fit the purpose and have no subject, resource or
entitlement restriction. A review date cannot establish that the passage is true.

## Follow a refill request

The sample clinic's `waits` helper proposes the action and catches the request for approval.
Its `decide` helper opens the packet and casts a vote. A coordinator can then report a request
to the pharmacy. There is no evidence of dispensing.

```python run
from apps.patient_access.app import COORDINATOR, PHYSICIAN, REFILL
from apps.patient_access.scenarios import Clinic

clinic = Clinic()
run = clinic.run(COORDINATOR, "treatment", "PT-1001")
ask = {"patient_id": "PT-1001", "prescription_id": "RX-3001", "pharmacy": "pharmacy-harbor"}
pause = clinic.waits(run, REFILL, ask, "refill-1")
print(run.report().lines[0].outcome)
clinic.decide(pause.approval_id, PHYSICIAN)
receipt = run.act(REFILL, ask, key="refill-1")
print(run.say("refill_asked", action=receipt.action_id, channel="patient-portal").text)
print([line.outcome.value for line in run.report().lines])
```

```text output
waiting
Refill asked for.
['done', 'done']
```

The report has two lines because sending the confirmation was itself an action. `run.report()`
takes no text. It uses each proposal's stored summary and version. A recorded policy
or delegation refusal before proposal gets a line without the submitted values.
Look in the [evidence](evidence.md) for the reason.

## What the agent is told

| Code | Meaning |
|---|---|
| `not_permitted` | Stop. If the tool says the request is stale, follow its instructions for a new request |
| `denied` | A person said no. Do not ask again. Tell the person you work for |
| `invalid_request` | Check the arguments against the tool's schema |
| `token_expired` | The tool adapter could not restore a token. Read the record again, then make the same call |
| `needs_approval` | A person has to decide. Nothing has happened yet |
| `limit_reached` | Too much or too often in this period |
| `unavailable` | A system could not answer. Later may work |
| `duplicate` | A request already holds this key |
| `outcome_unknown` | Tool status `unknown`. It may have happened. A person has to find out |

For `token_expired`, `run.act` raises `PolicyDenied` with that `reason_code` and
`invalid_request` as the public code. A workflow stays `blocked` and can resume.

A more precise refusal can disclose private information. `platform.why` gives the recorded reason
to a reader who supplies a reason for looking. That look is recorded too.

[The parts](2-the-parts.md) · [States and keys](states.md) · [The ten rules](what-cannot-go-wrong.md)

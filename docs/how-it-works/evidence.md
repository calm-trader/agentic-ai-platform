# Evidence
<a name="level-4-evidence"></a>

For auditors. Which parts of a history can I check?

![An anchor signed at the start covers the proposal and decision. A later result can vanish while that anchor still matches.](../charts/l4-evidence.svg)

An open event holds facts such as a time and an action id. The store
keeps sensitive details, such as the arguments, in a separate protected
record. Only the reference and a digest of that record go into the chain.

To check “the pharmacy received the request”, get the pharmacy's record too.
Causeway links the open part of each event to the one before it. A signed
**anchor** kept elsewhere lets you check how far that chain had reached.

## What to look for

Start with the run id and follow one action id. A run may include a refused attempt,
a wait for a person and a repeat of the same request. Counting events can overstate the work.

| Question | Evidence to compare |
|---|---|
| Which rules and build were in use? | Check `platform.started` for the app, policy, profile, code digests and waivers. An earlier call can finish after a [switch](../guides/releases.md). Check the action's own build and decision too. |
| Who wanted what? | Read `delegation.minted` and `tool.action_proposed`. The proposed arguments are protected. A refusal can precede any action row. |
| Who agreed? | Compare each vote's packet digest with the digest of the review packet, the information prepared for the reviewer. A queue entry alone says nothing about who opened it. See [approvals](approvals.md). |
| Which decision let work begin? | `tool.action_started` names the decision and any waiver used. This decision can differ from the one before a wait. Its grounds are protected. |
| What reached the other system? | Compare the outcome and any `human.settlement` or `tool.action_reconciled` with the target's own record. A start alone leaves delivery open. |


## The chain

A hash, also called a digest here, is a short value computed from the data. Each link includes the previous
hash, a sequence number and the event fields. The store
also saves the event's own hash, so a simple edit to the last event can be detected.
[The link check](../../src/causeway/evidence/chain.py) recomputes each hash in order.

`store.verify()` also compares the remaining protected values against the digests in
the chain. Each digest includes a random value called a salt, stored with the detail.
A missing value needs a disposal record. So does an action marked as cleared.
The [store check](../../src/causeway/stores/_sql.py) goes further here than an export
reader can. The export contains neither the protected values nor their salts.

## The anchor

[Anchoring](../../src/causeway/evidence/anchor.py) reads the last position and hash,
checks the chain, then signs that position, hash and time. An event added during this
work may already be beyond the signed position. Keep the signed note where a writer
of the store cannot replace it. The Python call
`verify_anchor(store, held, signer)` requires both the signed note
and the signer. Use `store.verify()` for a check without an anchor.

Compare the hash **at the signed position**. A longer history can match. A shorter
history can agree with itself but fail that comparison. A cut after the signed position
can escape both checks. Try the [shortened export](../guides/hand-evidence-to-an-auditor.md#3-the-auditor-checks-it)
and see the [anchor tests](../../tests/test_evidence_chain.py).

## What it cannot prove

A signed history can contain a wrong answer. Code outside the guard can act without
leaving an event. The chain does not cover arbitrary edits to the working rows for
actions, approvals or runs. Restrict the file and signing key separately. With a shared
secret every verifier can also sign.

## Reading it

The drawing assumes someone took an anchor just as the read started.
Anchoring is a separate operation. Here is the read itself, using the sample clinic.
`reconstruct` checks the whole chain before selecting this run. It groups open events
without rerunning the handler.

```python run
from apps.patient_access.app import PHYSICIAN, WORKLOAD, build
from causeway.evidence import reconstruct
from causeway.sdk import Platform

with Platform.build(build()) as clinic:
    run = clinic.begin(
        principal=PHYSICIAN, workload=WORKLOAD, purpose="treatment", subject="PT-1001",
        capabilities=frozenset({"chart.read_summary"}),
    )
    receipt = run.act("chart.read_summary", {"patient_id": "PT-1001"})
    story = reconstruct(clinic.store, run.run_id)
    for event in story.timeline:
        print(event.event_type)
    action = clinic.store.action(receipt.action_id)
    print("timeline", story.actions[receipt.action_id]["status"])
    print("row", action.status, "verified", action.receipt.verified)
    print("possible changes", len(story.possible_side_effects))
```

```text output
delegation.minted
tool.action_proposed
policy.evaluated
tool.action_started
tool.action_observed
tool.action_succeeded
timeline succeeded
row succeeded verified None
possible changes 0
```

The read succeeded. Reads need no positive verification verdict. Reads can expose
information even when the list of possible changes is empty.

Compare the [stop drill](../guides/operate-and-handle-incidents.md#try-the-stop-and-hold).
Its next read is refused before a proposal. Look for `policy.denied`
even when there is no action row.

Start with `to_reconcile` for possible lost results. A person can confirm delivery
while verification is still pending. The action stays unverified.
A recovered read that needed no verifier carries no unanswered
check after erasure. Check the receipt before using the [run report](reports.md).
For models, `open_model_calls` lists calls without a recorded end. A call alone
cannot prove an answer.

### Follow the person

Use `history_for` with `subject_ref`, the value computed from the tenant
and subject with a secret key. Take it from an event about that person.
A missing or malformed reference stops the request. The history includes
possible access through a queue and recorded packet openings. A later model call
without a subject may concern that person. The history marks the possibility.
It cannot identify every person whose data was in a prompt.

History groups possible spellings like a hold. It includes the other parties
declared on an action, even after its text is gone. Older actions recorded
only the primary subject. Check possible matches before releasing details.
A match in this ledger gives no permission to read another chart.

For a disclosure, keep the time and sequence of the first record. Use
`protected_ref` for the latest confirmed detail if there is one.
Without confirmation the reference can still point to the initial estimate. Delivery can be known before the
fields sent are known. Until then, keep the wider list under review. An uncertain
disclosure appears as `may_have_been_disclosed`. Without a report, the
estimate covers the fields approved for sending, even if the receipt names
different fields. An explicit empty report means no fields were sent.

The latest decision for each action counts. A no removes that disclosure
from this view. A later conflict brings back the possible exposure at its
original position. The earlier items and the original events stay.
See [how the histories are assembled](../../src/causeway/evidence/replay.py).

### Control who opens the detail

Use `platform.approvals.look` for a packet and `platform.why` for a refusal.
Provide the reader and reason. The [review service](../../src/causeway/human/decisions.py)
records an opening. A direct `store.approval` read bypasses that record.
Your application must check reader roles and restrict store access.

The [store view](../../src/causeway/evidence/view.py) omits arbitrary append.
Application notes use `run.record` with names under `app.` and protected content.
See the [open field catalogue](../reference/events.md).

## Keeping and deleting

[Disposal](../guides/disposal.md) can remove detail while preserving the event links.
Ask what was held and which copies still exist.

[All pages](../index.md) · [Check an export](../guides/hand-evidence-to-an-auditor.md)

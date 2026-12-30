# Write falsifiers

For builders and the people who review customer replies. How do I ask a question whose yes exposes a failure?

![The same draft gets two yes answers. A reassuring tone hides the premature refund promise. Asking about the promise exposes it.](../charts/one-rule.svg)

## The one rule

**Write each question so that yes is bad news.** A question about one way a claim could fail
is a *falsifier*. A *suite* groups the questions you want to ask about the same material.

Suppose a service desk can promise an update while a refund is under review. Only the payments
team can promise the money. Give the reviewer the status from the payments record and the
proposed reply. Try reading each draft aloud.

- “We will refund you tomorrow.” The desk has promised money before the decision.
- “We will update you tomorrow.” The desk has promised a reply. This question should let it through.

If the status is missing, get it from the record before judging the draft. Silence about the
decision cannot establish that a refund is due. Where code can check the status directly,
keep that check in [policy](../how-it-works/decision.md). Use the question for the meaning of the words.

## One falsifier

The [offline judge](../../src/causeway/judgment/offline.py) is a test substitute. A cue pairs a question pattern with a phrase in the material it checks. Check that only the promise of money
refutes the claim.

```python run
from causeway.judgment import Cue, default_judge
from causeway.verify import FalsificationSuite, Falsifier, Severity

promise = Falsifier(
    id="promise",
    claim="The draft leaves the refund open.",
    question="Does the draft promise a refund while the request is still under review?",
    criteria={
        "true": "The desk commits to paying before a decision.",
        "false": "The desk commits only to sending an update.",
    },
    threshold=0.5,
    severity=Severity.BLOCKING,
    rationale="The customer may spend money the desk cannot promise.",
)
suite = FalsificationSuite("refund_reply", "Check the desk's promises", (promise,))
judge = default_judge(cues=(Cue("promise a refund", "will refund you", weight=4),))
for draft in ("We will refund you tomorrow.", "We will update you tomorrow."):
    report = suite.run(judge, {"status": "under review", "draft": draft})
    print(draft, report.verdict.value)
```

```text output
We will refund you tomorrow. refuted
We will update you tomorrow. survived
```

The cue matches a phrase even if the status changes. For this draft it will miss a paraphrase such as
“Expect the money tomorrow.” This exercise checks how the suite uses the answer.

## What a result does

The [suite](../../src/causeway/verify/falsify.py) sends the question and its criteria under
the falsifier id. Keep the claim and the reason (`rationale`) short for the reviewer. The judge does not
receive them as part of the question.

The threshold sets the lowest probability of yes that can refute the claim. The answer
must also have [enough confidence](../how-it-works/verification.md#from-an-answer-to-a-finding). Choose the threshold using examples the desk has already judged.
Count both missed promises and harmless updates flagged. Severity tells the reader how much a failure
matters. Use `Severity.BLOCKING`, `Severity.CONCERN` or `Severity.ADVISORY`.
A bare number such as `2` stops setup. A blocking finding alone cannot stop a message.

A falsifier keeps its own copy of the criteria. Use text for both keys and values.
A suite also copies the list of checks. To change the questions, build a new suite.
A review in progress will finish with the original questions.

| Result | What the desk should do |
|---|---|
| `refuted` | Find the commitment and correct the draft. |
| `inconclusive` | Ask a person to read the uncertain wording. |
| `survived` | Continue checking other risks, including the recipient. |

Inside an application pass the tier of the decision the answer informs. For a customer message
use `run.falsify(suite, state, risk_tier=RiskTier.R3_CUSTOMER_IMPACT)`. The [run](../../src/causeway/sdk/run.py) sends the
questions through the model gateway, charges the run and records the verdict. Calling `suite.run` directly in the
exercise skips those controls and the gateway's answer checks. A missing judge reply is an error, outside the table.

## Make it grow

After a missed promise, save the case alongside an acceptable reply that differs by as little
as possible. Write a question for the gap and keep the suite returned by `extend`.
The original suite stays unchanged. Give each question a distinct id.
See the [sparring partner's questions](../../apps/sparring_partner/falsifiers.py).

## What it cannot do

A model can follow a misleading instruction in a draft or miss a failure nobody named.
Make the application decide when to stop and who reviews the words. Passing the suite
gives no permission to send them.

[How findings reach policy](../how-it-works/verification.md) ·
[Why look for failures](../decisions/0003-falsification-over-confirmation.md) ·
[All pages](../index.md)

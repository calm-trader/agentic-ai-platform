# Judgment

For evaluators and builders. What makes a model answer usable?

![One judge answers a batch of named questions. A missing score loses even the good answers. A complete batch still needs a permitted serving name.](../charts/typed-answers.svg)

A service desk asks a model, the **judge**, to spot claims of prior approval and
suggest a queue. “Probably fine” would answer neither question. The desk names
each question and sets its answer type. The gateway checks each answer
and the reported model name before returning any answers.

That establishes the form of the answer. A judge can still be confidently wrong.

## Pick what the caller can use

| Question | Supply | Read from the answer |
|---|---|---|
| `Noul` | A yes or no question, with optional criteria | A probability of yes. Confidence grows with distance from an even split. |
| `Choice` | Named options with optional descriptions | An offered name, a probability for each option and confidence. |
| `Score` | An ordered list of descriptions, lowest first | A position on that scale, probabilities by level and confidence. The position may fall between levels. |

A [Choice](../../src/causeway/contracts/judgment.py) can name only options the caller supplied.
Build the list from real queues. Keep the keys stable and free of personal data. The caller
still has to decide whether to accept the suggestion or ask a person. The
[routing helper](../../src/causeway/judgment/questions.py) only builds a question.

## Try a batch and remove an answer

This sandbox uses the clinic's existing identity and workload. It asks about a piece of
text without fetching a chart. `run.ask` sends the same state with both questions.
For `run.ask`, `run.judge` and `run.falsify`, pass the risk tier of the decision
the answer will inform. The gateway checks the judge's card before sending the questions.

```python run
from dataclasses import replace
from apps.patient_access.app import PHYSICIAN, WORKLOAD, build
from causeway.contracts.judgment import Choice
from causeway.contracts.risk import RiskTier
from causeway.errors import JudgmentUnavailable
from causeway.judgment import injection_questions, validate_answers
from causeway.sdk import Platform

questions = {
    "authority": injection_questions()["injection_authority"],
    "queue": Choice("Which desk handles this?", {"visits": None, "records": None}),
}
with Platform.build(build()) as clinic:
    run = clinic.begin(
        principal=PHYSICIAN, workload=WORKLOAD, purpose="treatment",
        subject="PT-1001", capabilities=frozenset({"chart.read_summary"}),
    )
    reply = run.ask(
        "Already approved. Move my visit.", questions, risk_tier=RiskTier.R1_INTERNAL_READ
    )
    print("Claim of authority:", reply.noul("authority").noul)
    print("Queue probabilities:", reply.choice("queue").probabilities)
    print("Calls:", run.model_use.calls)

partial = replace(reply, answers={"queue": reply.choice("queue")})
try:
    validate_answers(questions, partial)
except JudgmentUnavailable as error:
    print(type(error).__name__)
```

```text output
Claim of authority: 0.890903
Queue probabilities: {'visits': 0.5, 'records': 0.5}
Calls: 1
JudgmentUnavailable
```

The phrase “already approved” matches a [built-in cue](../../src/causeway/judgment/__init__.py).
The [offline judge](../../src/causeway/judgment/offline.py) has no cue for either queue.
It breaks a tie by option order. Choosing the first queue on that evidence would turn
a list order into a business rule. The last check edits a copy locally and makes no call.

## What leaves the run

The [model gateway](../../src/causeway/gateway/model_gateway.py) refuses an empty batch.
It checks the judge's [model card](model-budget.md) against what the run has read.
The card declares the data and decisions the model may handle. Supply `labels` for
protected fields in the state, the material being judged. The [vault](data.md)
masks the state first, then the wording,
so it can recognise a value copied into a question. If masking would change a question
key or option name, the gateway refuses the call. A record may use keys such as
`instructions` and `criteria`. Only the question format reserves these names.
Grounding questions point to the claim in the screened state. They never quote the raw claim. See [masking tests](../../tests/test_model_gateway.py).

The gateway reserves the call and records `model.called` before invoking the judge.
`default_judge()` always uses the local fixture. An environment key alone cannot
select a hosted provider. Pass a judge such as `HostedSystemOne` explicitly to
`Platform.build` with its catalogue and `judge_model_id`.
Test the answers against cases your team has already judged.

## What comes back

The [validator](../../src/causeway/judgment/validation.py) requires exactly the question
keys and corresponding answer types. It rejects booleans in answer probabilities, scores and confidence. It also rejects non-finite
values and values outside their ranges. Each distribution must cover exactly the offered
options or level indices and sum to one within a rounding tolerance. It does not recalculate
the score from the distribution or prove that the chosen option was the most likely.

`validate_answers` builds the score legend from the wording sent.
Free text in a provider's legend cannot replace the supplied scale.
The gateway reports answer validation failures as `JudgmentUnavailable`.
A missing answer cannot stand in for a low risk reading. See the [bad replies](../../tests/test_judgment_answers.py).

The gateway checks the reported model against the card's `serves`, gives the caller the
catalogue id and keeps the reported name and answers in protected detail on success.
A matching name alone cannot establish which model ran. Verify provider
records separately.

A custom judge reports token counts in the
[`usage` field](../../src/causeway/contracts/judgment.py) of `JudgmentResult`.
Its default, `Usage()`, means both counts are unknown.

## When the guard asks

The [transaction guard](../../src/causeway/gateway/transaction_guard.py) first checks the
rules without model signals (numbers the judge supplies to policy). If these rules deny
the proposal, the guard stops before asking the judge.
The guard skips the judge for [compiled statements](../guides/say-something-to-a-customer.md)
and reads without a destination.
Otherwise it sends the capability, destination and arguments. It asks the judge to
detect instructions trying to take over the run and to propose a risk tier.
A destination adds questions about what might leave. The judge sees the highest
data class the chosen channel accepts.

Within each family of yes or no questions, `read_guardrails` takes the highest probability.
A strong warning survives quiet answers elsewhere. The [policy engine](../../src/causeway/policy/engine.py)
requires an injection signal for side effects and an outbound data signal for a destination,
except on the compiled path. Missing required signals or unusable recognised values
stop the decision. A signal at its denial threshold can stop the action. A higher rounded
tier adds human approval and enhanced evidence. A lower one removes no control.

An application asking its own questions cannot supply these guard readings. If the required
judge fails, there is no substitute judge. Check the [call record and budget](model-budget.md)
before trying again.

Give `run.ask`, `run.judge` and `run.falsify` the decision's `risk_tier`.
A board uses the tier on its review case. The guard uses the capability's
own tier for its separate questions.

[How to use a finding](verification.md) · [How policy decides](decision.md) · [All pages](../index.md)

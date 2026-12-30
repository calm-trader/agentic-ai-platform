# Verification

For builders and auditors. How does a finding become advice for the next action?

![A suite supervisor contributes findings to a board. The recorded outcome stays separate from the concern and confidence an application may send to policy.](../charts/suite-board.svg)

A team reviewing a model change sees an improvement. Did the team give the old model a
fair trial? A *falsifier* asks about a specific failure, such as giving the old model less
training data. A *suite* groups those questions. A *board* combines the views of automated
reviewers called supervisors.

The application can stop here or attach the board's advice to
an action. Policy can then require review. The board cannot supply a human approval. A capability's [effect verifier](3-one-action.md)
has a different job. It checks what happened after the handler ran.

## From an answer to a finding

`run.falsify` sends the suite as a batch of [yes or no questions](judgment.md). Each answer
produces a finding. A refutation requires **both** a probability of yes at least as high as
the author's threshold and confidence of at least 0.2. Confidence here is twice the
distance from 0.5. An answer near a tie can cross a low threshold and still be undecided.
Read the computed [confidence](../../src/causeway/contracts/judgment.py).
The suite and the supervisors convert decimal thresholds to the same floating-point
numbers used for answers. For example, `Decimal("0.7")` and `0.7` give the same
cutoff. Floating-point rounding puts the confidence for 0.6 just below 0.2.

Try an even split on the [sparring partner's suite](../../apps/sparring_partner/falsifiers.py).
The local fixture gives every question the same answer. Read the columns as probability
of yes, threshold, whether the answer was decisive, and verdict. Then try
answers that lean strongly towards no and towards yes.

```python run
from dataclasses import replace
from apps.sparring_partner.falsifiers import MODEL_CHANGE_SUITE
from causeway.judgment import OfflineSystemOne

judge = OfflineSystemOne(noul_bias=0)
for strict in (True, False):
    suite = replace(MODEL_CHANGE_SUITE, inconclusive_when_uncertain=strict)
    report = suite.run(judge, {"proposal": "Change the baseline."})
    finding = next(f for f in report.findings if f.falsifier_id == "weak_baseline")
    print(finding.probability, finding.threshold, finding.decisive, report.verdict.value)

for bias in (-2, 2):
    report = MODEL_CHANGE_SUITE.run(OfflineSystemOne(noul_bias=bias), {"proposal": "Change"})
    print(report.verdict.value)
```

```text output
0.5 0.45 False inconclusive
0.5 0.45 False survived
survived
refuted
```

The [suite](../../src/causeway/verify/falsify.py) returns `refuted` if any finding qualifies,
even an advisory one. Otherwise an undecided answer gives `inconclusive` by default.
Turning off `inconclusive_when_uncertain` permits `survived` in that same case.
The undecided findings remain available.

With `run.falsify`, the gateway rejects missing or invalid answers before returning a report.
This example calls `suite.run` directly with a local test judge. That path
skips gateway validation.

Severity changes the weight of a finding. Suite concern takes the largest weighted
probability across **all** findings, including ones below threshold. Suite confidence
takes the lowest confidence. Read the findings alongside the verdict. Even a surviving
claim can contribute concern.

## Choose the reviewers

Pass a `ReviewCase` and a nonempty list of supervisors to `run.deliberate`. Put the proposal
in the case's `subject` field. Set its risk tier and supply any claims, sources and
destination details the reviewers need. The case tier controls vetoes and sets the
[tier used to ask the judge](judgment.md#when-the-guard-asks).
The reviewers receive the same case and can use the same judge. Their errors can be related.

| [Supervisor](../../src/causeway/verify/roles.py) | What it does |
|---|---|
| `SafetySupervisor` | Looks for instructions in untrusted text and, for a destination, possible leaks. |
| `GroundednessSupervisor` | Asks about support for each supplied claim. With no claims, it returns clear without consulting a model. |
| `RiskSupervisor` | Compares the proposed tier with the case tier. A gap can raise concern. |
| `DomainSupervisor` | Takes the highest probability across the team's failure questions. |
| `PolicySupervisor` | Translates a supplied policy decision without calling a model. A denial gives a block. |
| `FalsificationSupervisor` | Runs its suite afresh. Blocking refutations give a block. Other refutations and inconclusive results give concern. A surviving claim gets a clear vote. |

Give claims short, public keys such as `hours`. The grounding question refers to
`claims.hours`. The text appears in the state, where the gateway can mask it using
`labels={"claims.hours": frozenset({"personal"})}`. Put evidence in `sources`.
The supervisor keeps the draft separate under `proposal`. If you call
`groundedness_questions(claims)` directly, include the same `claims` mapping
in the state you send to the judge. In local tests, a cue can still match the
referenced claim. The offline judge sees only the version it received, which
may be masked.

## Read the board outcome

Give each supervisor a distinct id and return that id in its verdict.
The [board](../../src/causeway/verify/supervisors.py) collects the verdicts before deciding.
It calculates a weighted mean of concern. The highest concern from a supervisor with a
specific finding sets a floor under that mean. Quiet reviewers cannot average away a named
objection. Confidence is the lowest member confidence. Disagreement is the spread between
the highest and lowest concerns.

The board applies these rules in order.

1. A block from a member gives `block` if the case tier reaches that member's `veto_from` tier.
2. Any remaining block or concern gives `review`. The same holds for concern at or above
   the review threshold, confidence below its minimum, or disagreement at or above its threshold.
3. Otherwise the result is `clear`.

With `run.deliberate`, the review threshold, minimum confidence and disagreement
threshold are each 0.5.

A member without a veto can still raise the floor. See the [board tests](../../tests/test_supervisors.py).

## Follow a case to the guard

The [sparring workflow](../../apps/sparring_partner/workflow.py) checks only the
proposal summary for hostile instructions. If it looks hostile, the workflow stops.
Otherwise it retrieves standards and runs the suite on the summary, claims,
experiment references and standards. It carries the summary into the review case.
Its [chosen board](../../apps/sparring_partner/supervisors.py)
includes a supervisor that runs the same suite again. Budget for both calls. The first
report and the board's findings can differ.

A board block or a blocking refutation in the first report makes the case “blocking”.
The app still requests an action to **open a review case**. Opening a case does not
deploy the proposed change. After the case opens, an advisory rating goes straight
to the report. Other ratings lead to a separate request to notify the owner.

If you pass `board` to [`run.act`](../../src/causeway/sdk/run.py), the run sends
`board.advice()` to the guard. The [policy engine](../../src/causeway/policy/engine.py)
requires human approval for a review or a block. High concern or low confidence
can also add human approval. If a block should stop the action entirely, check
the outcome in your application before requesting the action.

## Check what was recorded

Look for `judgment.falsification` with suite, verdict and refutation count, and
`judgment.board_deliberated` with outcome and member count. Protected details include
refuted ids for the former and the reasons, member positions and finding codes for the latter.
A board event proves neither a vote nor delivery. Follow the [action record](evidence.md).

[Write a falsifier](../guides/write-falsifiers.md) · [Check model use](model-budget.md) ·
[All pages](../index.md)

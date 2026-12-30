# Model calls and token budgets

For builders and operators. What may a stand-in see and what does another attempt cost?

![A timeout keeps its reservation. NotSent releases tokens. A stand-in needs fresh checks and a reservation for the same run and the UTC day it starts.](../charts/model-attempts.svg)

A desk asks a model to draft a reply. The client times out. The provider might already have
the request. Trying a different provider can disclose the same data again and consume a
second allowance. The gateway checks each model separately. A stand-in with
broader permission may see text the first model received only as placeholders.
Each attempt reserves tokens, the units used to count model input and output.

`run.complete` can use a declared stand-in for a text reply. The [judge](judgment.md)
has no such route. The offline judge is a sandbox fixture.

## Who can receive the draft

A model card declares who serves the model, what it can read and which
decisions it may inform. List alternatives in the requested card's `fallbacks`, in order.
The [catalogue](../../src/causeway/registry/models.py) checks the cards at build time.
Remove or replace links to retired stand-ins before startup. You can keep
a retired card for history. Set the same explicit `residency` on both cards.
The build stops if a stand-in is missing or fails the card comparison. The substitute must match kind and
residency, cover the agreements and permitted labels, and reach at least the same risk
tier. It cannot introduce retention or training the first card excluded. Explicit
class sets must cover the original set. If either card leaves the set implicit, both
must. A validated card needs a validated substitute. A smaller call ceiling
is allowed. Check the limits on each card.

The [gateway](../../src/causeway/gateway/model_gateway.py) checks the run, risk tier,
data class and, in production mode, profile requirements. A global or tenant stop
ends the request. Switching off one model can leave another eligible. A call at a
tier with a side effect needs current validation. The card uses today's UTC date
from the platform clock. Tell `run.complete` the risk tier
its answer will inform. The default is an internal read.

The next model needs clearance for what the run has read in clear. The gateway masks
the original messages again for the selected card. Check every provider against
what it could see. If the selected model lacks clearance for a previous read,
the gateway stops the request. See [how marks work](data.md#if-a-model-may-see-the-value).

## Does another attempt fit?

[Platform.begin](../../src/causeway/sdk/platform.py) opens the run budget in the store.
Helpers, the application and the guard's judge draw from it. Reopening the budget can
lower its limits. It cannot replenish it.

| Limit | What is left |
|---|---|
| Run calls | `max_calls` less `calls` and `refused_calls` in `run.model_use`. A refusal counted in `refused_calls` costs a call slot but no tokens. |
| Run tokens | `max_tokens` less `tokens`. Open reservations count. |
| UTC day | `Daily.runs` limits new runs per tenant and principal. `Daily.model_tokens` covers reservations and settled usage across that person's runs for the day. |

For a completion, the gateway looks for a model whose `max_call_tokens` fits both token
balances. It can skip even the requested model for one that fits. Without a ceiling,
a sandbox call reserves all remaining run tokens. Production configuration requires
a ceiling for each usable model. `BudgetExhausted` signals a run limit. `LimitReached` can signal a daily
limit. Starting another run cannot restore the day's balance.

## Try a timeout locally

These cards name local test routes. The client deliberately fails the first call.
In this fresh store the person has used no tokens today.

```python run
from dataclasses import replace
from apps.patient_access.app import PHYSICIAN, WORKLOAD, build
from causeway.errors import LimitReached
from causeway.gateway.model_gateway import ModelReply
from causeway.registry.models import ModelCard, ModelCatalog, ModelKind
from causeway.runtime.budgets import RunBudget
from causeway.sdk import Platform
from causeway.sdk.app import Daily
from causeway.sdk.platform import offline_catalog

class DeskClient:
    def complete(self, model_id, messages, *, max_tokens):
        print("Reserved for", model_id, max_tokens)
        if model_id == "first":
            raise TimeoutError()
        return ModelReply("Draft ready", 10, 5, served_by=model_id)

spec = replace(build(), daily=Daily(model_tokens=2000))
catalog = ModelCatalog(offline_catalog(spec).all())
for route, backups in (("first", ("spare",)), ("spare", ())):
    catalog.register(ModelCard(
        route, "1", "local", kind=ModelKind.SYSTEM_TWO, serves=frozenset({route}),
        max_call_tokens=1000, fallbacks=backups, residency="local",
    ))
with Platform.build(spec, catalog=catalog) as clinic:
    run = clinic.begin(
        principal=PHYSICIAN, workload=WORKLOAD, purpose="treatment", subject="PT-1001",
        capabilities=frozenset({"chart.read_summary"}),
        budget=RunBudget(max_model_tokens=2500),
    )
    reply = run.complete("first", DeskClient(), [{"role": "user", "content": "Draft a greeting"}])
    use = run.model_use
    print("Answered by", reply.served_by, "after", use.calls, "calls")
    print("Charged", use.tokens, "tokens")
    print("Run left", use.max_tokens - use.tokens, "Day left", spec.daily.model_tokens - use.tokens)
    try:
        run.complete("spare", DeskClient(), [{"role": "user", "content": "Try again"}])
    except LimitReached as error:
        print("Refused", error.reason_code, "Calls", run.model_use.calls)
```

```text output
Reserved for first 1000
Reserved for spare 1000
Answered by spare after 2 calls
Charged 1015 tokens
Run left 1485 Day left 985
Refused daily_tokens Calls 2
```

Another reservation of the same size fits the run but exceeds the day's balance. In a shared store,
`run.model_use` alone cannot tell you the day's balance. Other runs count too.
See the [fallback tests](../../tests/test_model_fallback.py).

## Settle each attempt

| What the client reports | Charge and next step |
|---|---|
| A permitted name and credible counts | Charge input plus output, even above the reservation. An overrun can stop the next call. |
| A usable reply with unknown token counts | Charge the larger of the reservation and the known count. |
| Timeout or malformed completion | Charge at least the reservation and any higher measured use. Another eligible model may be tried. |
| `NotSent` | Release the tokens for the run and day. The call counts. Another completion may be tried. |
| An otherwise valid reply with a name outside `serves` | Discard the answer, charge at least the reservation and stop. Investigate `model_changed`. |

Raise `NotSent` only if **no attempt left the client**, including internal retries.
A final connection error cannot establish that. A missing or empty `served_by`
in `ModelReply` is a client configuration error. The gateway stops without trying
a stand-in. Fix the client before trying again.

A `ModelReply` subclass may carry extra fields for the client. The run gets a plain
reply with the text, counts and serving name. Report positive input and nonnegative
output counts as integers. Leave an unknown count out. On a refusal, protected
detail records each credible count separately. A missing or invalid count stays
unknown. The rejected answer text stays out of the record.

The [gateway](../../src/causeway/gateway/model_gateway.py) counts retryable failures
locally by tenant, client type and model. A successful reply resets that model's count.
A serving-name mismatch leaves it unchanged. After <!-- fact:model.rest.failures -->3<!-- /fact -->
retryable failures without a success, the gateway prefers another route for
<!-- fact:model.rest.seconds -->60<!-- /fact --> seconds after the latest retryable failure.

A resting model can still get the first attempt if it is the only one that fits.
The gateway skips resting models
after a failed attempt in the same request.

## Reconcile a lost reply

The [budget code](../../src/causeway/gateway/model_budget.py) records the day and run
reservations together with `model.called` before sending.
`instead_of` identifies a substitution. Match `call_id` to `model.answered` or
`model.refused` for the final charge. Settlement adjusts the original day even
after midnight. If the stand-in starts on the next UTC day, its reservation
counts against that new day.

Check `open_calls` for starts without an end and `unmeasured_calls` for calls that
ended with incomplete counts. A rejected answer can still have both counts. `NotSent` settles at zero. An open call keeps its run reservation. The record
alone cannot distinguish a busy provider from a lost process or prove delivery.
Ending the run closes its open calls as lost at their reserved cost. A late answer
adds evidence without changing that cost. Compare provider records before retrying.

Set client timeouts, enforce the combined input and output ceiling and monitor
money separately. Token accounting cannot cap a provider invoice.

[Connect a client](../guides/connect-your-systems.md#the-judge-model) ·
[Read the evidence](evidence.md) · [All pages](../index.md)

# The parts inside
<a name="level-2-the-parts-inside"></a>

For engineering leads and application teams. Which parts does an application team supply?

![The team declares its work in AppSpec and selects a profile. Platform.build checks these inputs together with site services before a run can start.](../charts/l2-parts.svg)

Your team describes the work in `AppSpec`. It supplies the rules, the code that
calls the shop and the records to check. `Platform.build` joins them to the
services that check each request.

In the
[general starter](../../src/causeway/templates/general/app.py), a customer service
agent can look up an order. A refund needs a returnable order and another
person's approval. The [shop](../../src/causeway/templates/general/facts.py) checks the balance
when it pays. It refuses a refund larger than the amount left.

## What the team writes

An [AppSpec](../../src/causeway/sdk/app.py) brings these choices together.
The application factory returns it so the platform and the checks can use
the same declarations.

| Decision | Where the team records it |
|---|---|
| Who owns this work and when is review due? | `UseCase` gives the owner, impact and review date. Version the application as its code, prompts and workflows change. |
| Which organisations can use it? | List the tenants (customer organisations) or choose `MANY` to admit any customer tenant. The name `platform` is reserved. List the roles your sign-in service can assign. |
| What can an agent request? | Define a `Capability` for each operation. Register a `Statement` for approved wording such as a refund confirmation. |
| Who can request a refund? | A [domain policy pack](../../src/causeway/templates/general/policy.json) names roles, purpose, required facts and review. |
| Who knows if the order qualifies? | A [fact provider](../../src/causeway/templates/general/facts.py) answers from the shop. A closed return window stops this request before review. |
| How will people test it? | Give a working `Sample` for each ordinary capability that policy can allow. Test another customer's order too. |

A [workflow](runtime.md), a graph of steps, is optional. Use one when the application must
remember where a longer job stopped. Choose daily limits for new runs
and model tokens per person or service in a tenant. Payment limits belong to the
[decision rules](decision.md#money-over-time).

## How a tool describes its arguments

The [refund capability](../../src/causeway/templates/general/capabilities.py)
binds the order id as the resource and the customer id as the subject.
It binds an exact amount and fixes the currency. That tells the guard
which values to check against authority, records and limits.

The team chooses the patterns, allowed values and [output labels](data.md).
A valid order number alone says nothing about ownership.
[Build a capability](../guides/build-a-capability.md) explains the field
choices and how to check a real result.

## What the platform connects

The team selects a [profile](../../src/causeway/profiles/__init__.py).
It supplies common purposes, data labels, guardrails, retention rules
and deployment requirements. Application rules operate within those
constraints.

[Platform.build](../../src/causeway/sdk/platform.py) compiles statements
into capabilities before freezing the registry. It checks rules against
that registry and connects record lookups, approvals and the model
gateway to the transaction guard. See the
[component reference](../reference/components.md) for package ownership.

## What has to be true at start

A workflow naming an unknown capability stops startup. So can an ordinary
write that could proceed on the agent's word alone.
[Startup tests](../../tests/test_platform_start.py) also cover a durable
store paired with a temporary signing key. A different environment needs
a separate store.

A team preparing a deployment must [connect its services](../guides/connect-your-systems.md)
and supply [release evidence](../guides/take-it-to-production.md).
The guard evaluates each refund when the agent requests it.

## What a model card proves

A model card lists the serving names the gateway should accept. It cannot
detect every change behind a familiar name or establish the quality
of the validation study. See [judgment](judgment.md) and the
[model checks](../../src/causeway/gateway/model_gateway.py).

[All pages](../index.md) · [Who talks to whom](1-who-talks-to-whom.md) · [Next, one action](3-one-action.md) · [Development cycle](../development-cycle.md)

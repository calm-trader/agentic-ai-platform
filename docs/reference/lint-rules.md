# Lint rules

[Up: all pages](../index.md) · The code: [`causeway.lint`](../../src/causeway/lint)

`causeway lint --app your_app.app:build` reads your source code and your declarations. It looks for
two things: ways around the guard, and declarations too weak to mean anything. There are
<!-- fact:lint.count -->38<!-- /fact --> rules.

<!-- fact:lint.table -->

| Rule | Kind | What it finds |
| --- | --- | --- |
| `CWL001` | error | source that could not be checked |
| `CWL002` | error | waiver without a reason |
| `CWL003` | warning | waiver that does nothing |
| `CWL004` | warning | code this checker cannot read |
| `CWL101` | error | network use outside a handler |
| `CWL102` | error | subprocess use outside a handler |
| `CWL103` | error | raw socket use outside a handler |
| `CWL104` | error | database use outside a handler |
| `CWL105` | error | cloud or service SDK use outside a handler |
| `CWL106` | error | mail or messaging use outside a handler |
| `CWL107` | error | model vendor SDK use outside a handler |
| `CWL108` | error | credential read from the environment |
| `CWL109` | error | dynamic import |
| `CWL110` | error | code built at run time |
| `CWL111` | error | unsafe deserialisation |
| `CWL112` | error | handler called directly |
| `CWL113` | error | authority object built by hand |
| `CWL114` | error | reaching into the guard or store |
| `CWL115` | error | store database opened directly |
| `CWL116` | error | platform refusal swallowed |
| `CWL117` | error | retry after an unknown outcome |
| `CWL118` | error | error turned into success |
| `CWL119` | error | NotExecuted without proof |
| `CWL120` | error | protected arguments written to a log |
| `CWL201` | error | generic capability |
| `CWL202` | error | free text an approver cannot judge |
| `CWL203` | error | irreversible below R3 |
| `CWL204` | error | protected output with no label |
| `CWL205` | warning | handler returns an undeclared field |
| `CWL206` | warning | capability may write a fact it does not declare |
| `CWL207` | error | no reconciler at R3 or above |
| `CWL208` | error | amount with no cumulative limit |
| `CWL209` | error | pattern that accepts prose |
| `CWL210` | error | use case owner is not a person's role |
| `CWL211` | error | use case review is overdue |
| `CWL212` | warning | requester role can also approve |
| `CWL213` | warning | capability no rule allows |
| `CWL214` | error | read that must have an idempotency key |

<!-- /fact -->

To allow one line on purpose, say why on that line:

```python
client.post(url)  # causeway: allow CWL101 -- posts to the build server, no customer data
```

A waiver without a reason is itself an error, and the report counts waivers.

What it cannot do: it reads code, it does not run it. Code that hides on purpose can hide from
it. The linter finds mistakes and shortcuts. It does not stop an attacker who can write code. See
the [threat model](../threat-model.md).

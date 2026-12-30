# Lint rules

[Up: all pages](../index.md) · The code: [`causeway.lint`](../../src/causeway/lint)

`causeway lint --app your_app.app:build` reads your source code and your declarations. It looks for
two things: ways around the guard, and declarations too weak to mean anything. There are
<!-- fact:lint.count -->45<!-- /fact --> rules.

An error fails lint. A warning asks for review and lets lint pass.
For rules with both results, read the finding for the declaration you checked.

- `CWL204` can warn about missing labels on a write that returns a reference.
  The same missing labels on a read are an error. An unlabelled output
  that looks personal can also be an error.
- `CWL216` warns about an unknown role on an allow rule or an approval.
  On a deny or require rule it is an error because the rule would protect nobody.
- `CWL219` warns about a short counting window without an amount.
  A short window for adding up money is an error.

<!-- fact:lint.table -->

| Rule | Kind | What it finds |
| --- | --- | --- |
| `CWL001` | error | source that could not be checked |
| `CWL002` | error | waiver without a reason |
| `CWL003` | warning | waiver that does nothing |
| `CWL004` | warning | code this checker cannot read |
| `CWL005` | error | app code that was not read |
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
| `CWL121` | error | callback that always gives the same answer |
| `CWL122` | error | model text sent to a person |
| `CWL123` | error | prose used as code |
| `CWL201` | error | generic capability |
| `CWL202` | warning | protected text in an approval |
| `CWL204` | error or warning | protected output with no label |
| `CWL205` | warning | handler returns an undeclared field |
| `CWL206` | warning | capability may write a fact it does not declare |
| `CWL207` | error | no reconciler at R3 or above |
| `CWL210` | error | use case owner is not a person's role |
| `CWL211` | error | use case review is overdue |
| `CWL212` | warning | requester role can also approve |
| `CWL213` | warning | capability no rule allows |
| `CWL214` | error | read that must have an idempotency key |
| `CWL215` | error | read that can change something |
| `CWL216` | error or warning | rule for a role nobody has |
| `CWL217` | warning | threshold that changes nothing |
| `CWL219` | error or warning | limit that starts again too soon |
| `CWL220` | warning | takes something away with no notice asked for |
| `CWL221` | warning | payment destination or lookup excluded from party checks |

<!-- /fact -->

To allow one line on purpose, say why on that line. This example
checks the contents of a file without importing it or sending a request.

```python run
from pathlib import Path
from tempfile import TemporaryDirectory
from causeway.lint import lint_paths

source = """import requests
requests.post(url)  # causeway: allow CWL101 -- build status only, no customer data
"""
with TemporaryDirectory() as folder:
    path = Path(folder) / "status.py"
    path.write_text(source, encoding="utf-8")
    report = lint_paths([path])
    assert report.ok and report.waivers[0].used
```

A waiver without a reason is itself an error, and the report counts waivers.

## What it reads

It reads every Python file in the folder of the module `--app` names, or in the paths you give.
Name more folders as paths of `causeway lint`, or with `--source` of `causeway gate`.

- Name a `.py` or `.pyw` file to check one file. Naming another kind of file, including
  a notebook or JSON, leaves the check open with `CWL004` and exit code 2. Move notebook
  code into Python files to check it.
- `CWL005` fails the run when part of the app was left out: a callback, the file of the factory, or
  a module that a read file imports from its own top-level package.
- A folder called `build`, `dist`, `venv` or `node_modules` is read when it has an `__init__.py`.
  Otherwise it is skipped, and so is a hidden folder. If a skipped folder holds Python,
  notebooks or compiled code, the check stays open. Cached bytecode in `__pycache__` is ignored.

## What only your team knows

Set two fields of `AppSpec`. `causeway gate` prints a note while either is empty.

```python run
from dataclasses import replace
from causeway.templates.general.app import build

spec = replace(
    build(),
    extra_outbound={"office_client": "CWL101"},  # your in-house client, by import name
    roles=frozenset({"care_agent", "refund_approver"}),  # every role your sign-in gives
)
```

A client in `extra_outbound` is then treated like `requests`: outside a handler it is an error, and
a call that is not plainly a read makes a read capability fail with `CWL215`. A role that is not in
`roles` fails with `CWL216` in a deny or require rule, because that rule would stop nobody.

## Refusals and retries

`CWL116` and `CWL117` look at `guard.submit`, and at `act` on a run and `dispatch`, also through your own
helpers. What they ask for:

- Keep the refusal: use the exception, for example its `action_id`, or let it go on up. `except Exception`
  around an action is always reported.
- **Keep the same key for a retry.** The guard answers the same key from its record.
  A key made from the number of the attempt, the clock or a random id is a second payment.
- `except ApprovalRequired` without a name is fine when the same call follows later, because the run
  remembers what it waits for. Code that expects a refusal and fails without one is fine too. So is a test.

`CWL121` reports a verifier or reconciler that has one answer for everything. A reconciler that always says
`False` lets an unknown payment go out again. One that always says `None` is honest, and allowed. A verifier
that calls something and then returns `True` is allowed too, because that call may raise.

`CWL219` reports a capability whose longest limit has a window under one hour. A limit of a few seconds adds
nothing up over a day. As a second limit, beside a longer one, it is fine. It is an error for money and a
warning for a count. One hour is our choice. An hourly limit can still be used 24 times a day, and no rule
can say what is too much for your business.

`CWL220` works under a profile that asks for a notice, such as `government`. It reports an action that is R3 or
cannot be undone, whose name says that it takes something away (suspend, deny, reduce, recover), and that a rule
allows for a purpose with no notice. It reads only the name and the first word of the summary. An action with
another name is not reported.

## What it cannot see

It reads code, it does not run it. Even with a clean report, a handler declared as a read can still:

- call a client library that is in neither list, or a client object whose type is not written down,
  under a verb the linter does not know, such as `core.refund(...)`;
- change your own system in memory, in a file, or through the save method of an ORM object;
- send a read request that changes something on the other side, or run a `SELECT` that calls a function
  with an effect;
- take money under a name that does not sound like money, take it as text, or take no amount at all
  and pay the whole sum.

It also cannot see:

- a new key that comes from a function of your own, or a retry in a helper that is given a function to
  call;
- an answer of `dispatch` that nobody looks at. `dispatch` returns a refusal and does not raise it;
- a verifier that works out an answer without asking anybody, such as `return result is not None`.

`CWL215` looks at handlers. It does not look at verifiers, reconcilers, previews or fact providers.
It also reports a search that is sent as a write request. Say that in a waiver.

A deny list of names is a net for mistakes and shortcuts. It does not stop someone who writes code
to get past it. Credentials that only the guard holds, network rules and separate processes do. See
the [threat model](../threat-model.md).

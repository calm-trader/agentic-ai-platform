# What the first version got wrong

**For:** anyone who wants to know whether we look for our own mistakes.
[Up: all pages](index.md) · [How this was built](how-this-was-built.md)

Version 0.1 had the same idea as this one, a good README and a green test suite. Then we attacked it.
Eleven attacks worked. A second reviewer, asked only to break it, found seven more.

The tests had been green because they checked that the code did what its authors thought. Nobody had
written down what an attacker would try.

## Eleven holes, each found by running code

| | What went wrong in 0.1 | Why | What holds now | Shown by |
|---|---|---|---|---|
| 1 | A limit of 500 let 1,000,000 through | The limit read a value the caller passed on the side | The guard reads each bound value out of the arguments that will run | `CW-ARG-02` |
| 2 | A run for treatment was used for marketing | The purpose could be given again with each call | The purpose is in the signed envelope and can only narrow | `CW-POL-06` |
| 3 | A decision written by hand was accepted | "Decide" and "execute" were two public calls | There is no call that takes a decision. See below | This page |
| 4 | A person approved their own request | Nobody compared the two names | The approver must be someone else, with the role and two factors | `CW-HUM-02`, `CW-HUM-03` |
| 5 | A payment timed out after it landed. The same key paid again | A failure freed the key | A timeout is "unknown". It keeps its key until the other system answers | `CW-RUN-07` |
| 6 | An action ran, and only then someone saw that it had no check | The rule was applied after the effect | It cannot be registered. See below | This page |
| 7 | The rule said "hide protected fields". Nothing was hidden | The duty was on the list, and no code did it | Every duty has code, and a duty without code is a refusal | [`test_guard_obligations.py`](../tests/test_guard_obligations.py) |
| 8 | Joining two rule files made one of them weaker | The later file replaced the tier of the earlier one | Joining takes the stricter value of each | [`test_policy_properties.py`](../tests/test_policy_properties.py) |
| 9 | The disk was full, and a payment left no trace | The record was written after the effect | "Started" is written before, in one transaction | `CW-RUN-06` |
| 10 | An envelope for one patient allowed an action that named nobody | No value was read as "no problem" | A bound on a value nobody stated is a no | [`test_policy_engine.py`](../tests/test_policy_engine.py) |
| 11 | After a restart, the log no longer verified | The log was a text file that forgot where it ended | The store keeps the chain. The text file is an export only | [`test_store_processes.py`](../tests/test_store_processes.py) |

You can run all eleven, against 0.1 and against this version, side by side. It needs the git history,
because it takes the 0.1 code from there:

```console
$ make holes
```

An attack counts as closed only when the attack fails and the honest use next to it still works.
The code is in [`tools/holes`](../tools/holes), and [`test_holes.py`](../tests/test_holes.py) runs it
with the other tests.

Look at 5, 9 and 11 together. All three come from one mistake: we had thought about what the system
does, and not about what it knows after something breaks.

## Seven more, from a reviewer who was asked to break it

| | What went wrong in 0.1 | What holds now |
|---|---|---|
| A | A proposal made by hand declared a prohibited action as harmless, and it ran | A caller cannot make a proposal. The tier comes from the registry |
| B | An approval that took more than ten minutes was worthless | The approval carries the authority for its one action |
| C | The caller wrote the text the approver saw: "Routine $50 goodwill refund" for a wire of 950,000 | The guard makes the packet from the action and from your systems |
| D | One envelope could be used again and again | It proposes one action and is spent |
| E | The caller could say "no sign of an injection" | The guard asks the judge itself. A caller can only add worry |
| F | Social security numbers were in the open log | A fixed list of open fields for each event. Others are an error |
| G | A four-digit argument could be worked out from its fingerprint | The fingerprint in the record is salted |

## Two that you can see here

```python run
from causeway.contracts.risk import RiskTier
from causeway.errors import CausewayError
from causeway.gateway.transaction_guard import TransactionGuard
from causeway.registry.capability import ArgumentSpec, ArgumentType, Capability

# 3. Everything the guard offers. Nothing here takes a decision and runs it.
#    "simulate" returns a decision and runs nothing.
print([name for name in vars(TransactionGuard) if not name.startswith("_") and name.islower()])

# 6. A side effect that nobody can check, and nobody can undo.
try:
    Capability(
        id="wire.send",
        version="1",
        owner="Payments",
        domain="payments",
        summary="Send a wire",
        risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
        arguments=(ArgumentSpec("to", ArgumentType.STRING, "Payee", pattern=r"PAY-\d+"),),
        handler=lambda intent, grant: None,
    )
except CausewayError as problem:
    print(problem)
```

```text output
['entry_steps', 'commit_steps', 'submit', 'resume', 'simulate', 'recover', 'reconcile', 'vault', 'forget']
capability 'wire.send': a side effect needs a verifier; declare a compensation, or say irreversible=True; R3 and above must name who can approve
```

## What was wrong in the documentation

The old pages were wrong too, in small ways that cost trust. The quickstart stopped with a
`NameError`. A page said "about 400 lines" where there were 1,138. A command told you to check a file
that no step had made. One sentence claimed that twenty questions cost about as much as one, and
nobody had measured it.

Now a script fills in every count and runs every example. A test fails when a page is out of date.
[`docs/tools/facts.py`](tools/facts.py), [`tests/test_docs.py`](../tests/test_docs.py).

## What we expect

A second attack, on 0.2 before its release, [found about 30 more](what-the-second-attack-found.md).

There are holes in 0.2 that we have not found. The [threat model](threat-model.md) lists the ones we
know and did not close. If you find another, a small failing example is the best present.

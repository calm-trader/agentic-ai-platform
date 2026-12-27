# starter-app

A client service agent that can read a fee and refund it. The agent proposes. Rules
decide, a person approves each refund, and everything leaves a record.

After a verified refund, `run.say("refunded", action=receipt.action_id)` confirms the amount
from the record. A waiting refund or another customer's receipt cannot supply it.

Read in this order: `capabilities.py` (what can happen), `policy.json` (who may, and when),
`facts.py` (what policy asks your systems), `app.py` (all of it as one value).

Two files are for people. `intake.toml` is the page your owner agrees to: what the agent may do,
who approves, what must never happen. `policy_cases.json` says who gets a yes and who gets a no.
Causeway's skills (the `skills/` folder of its repository) check that both still match the code.

Run these from the folder above this one:

```
pytest starter_app
causeway capabilities --app starter_app.app:build
causeway policy simulate --app starter_app.app:build fee.refund --all-facts
causeway lint --app starter_app.app:build
causeway conformance --app starter_app.app:build
causeway controls --app starter_app.app:build
causeway serve-mcp --app starter_app.app:build --session starter_app/session.json
```

`--app` imports and runs this code. `session.json` says who the MCP server acts for. If you add
`"attested": true` to its workload, you vouch that the agent runs from a reviewed image. Nothing
checks it, and policy believes it.

## Make it yours

1. Put your own system behind `Bank` in `facts.py`. Leave `BankFacts` answering yes or no.
2. Add a capability: one narrow action, its arguments, a verifier, a reconciler.
3. Add the rule that allows it. Without one it is refused.
4. Add a `Sample` in `app.py`, a test for the refusal you care about most, and run the list above.
5. Put your own owner, people and capabilities in `intake.toml`, and a yes and a no for each
   capability in `policy_cases.json`.

## Not done yet

`BankFacts` does not answer `inside_information_barrier`, which the financial profile asks
about deal information. Actions that need it are refused.

The store is in memory and the signing key is made up at each start. For real use, build a
`Platform` with `environment="production"`, a durable store, your own keys and a validated
judge model. It will not start until the profile's requirements are met.

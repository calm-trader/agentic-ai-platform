# starter-app

A visit assistant that can look up a patient's next visit and write to them about it. The
agent proposes. Rules decide, a person approves each message, and everything leaves a record.
The agent works with tokens: it can put the time of a visit in a message without reading it.

Read in this order: `capabilities.py` (what can happen), `policy.json` (who may, and when),
`facts.py` (what policy asks your systems), `app.py` (all of it as one value).

Run these from the folder above this one:

```
pytest starter_app
causeway capabilities --app starter_app.app:build
causeway policy simulate --app starter_app.app:build patient.send_message --all-facts
causeway lint --app starter_app.app:build
causeway conformance --app starter_app.app:build
causeway controls --app starter_app.app:build
causeway serve-mcp --app starter_app.app:build --session starter_app/session.json
```

`--app` imports and runs this code. `session.json` says who the MCP server acts for. If you add
`"attested": true` to its workload, you vouch that the agent runs from a reviewed image. Nothing
checks it, and policy believes it.

## Make it yours

1. Put your own system behind `Clinic` in `facts.py`. Leave `ClinicFacts` answering yes or no.
2. Add a capability: one narrow action, its arguments, a verifier, a reconciler.
3. Add the rule that allows it. Without one it is refused.
4. Add a `Sample` in `app.py`, a test for the refusal you care about most, and run the list above.

## Not done yet

`ClinicFacts.not_connected` lists questions the healthcare profile asks that nothing here
answers, such as consent for substance use records. Actions that need one are refused.

The store is in memory and the signing key is made up at each start. For real use, build a
`Platform` with `environment="production"`, a durable store, your own keys and a validated
judge model. It will not start until the profile's requirements are met.

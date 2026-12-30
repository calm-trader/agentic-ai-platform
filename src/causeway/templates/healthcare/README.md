# starter-app

Send one request per record. Direct calls use a key personal to the caller.
Declare `case=Case("request", "request_id", "REQ-#+")` from `causeway.sdk`.
Give the exact number in `initial`. Keep the kind, subject, step and part stable.
Offer read tools only. Read a model proposal as data and use `run.act(..., part="send")`.
After a crash close the run and start the same case with the new worker’s rights.
If a part is taken, ask the case owner. A refusal follows the request across runs.
After each effect, read what the next step needs through an authorised lookup
in the system that owns the record. Do this from the first run. Never depend
on the private output of an earlier receipt.

A visit assistant that can look up a patient's next visit and write to them about it. The
agent proposes. Rules decide, a person approves each free text message, and everything leaves a record.
The agent works with tokens: it can put the time of a visit in a message without reading it.

The fixed reminder uses `run.say("reminder", channel="portal")`. The patient comes from the
run. The nurse must be on the care team and the patient must have chosen the portal.

Read in this order: `capabilities.py` (what can happen), `policy.json` (who may, and when),
`facts.py` (what policy asks your systems), `app.py` (all of it as one value).

Two files are for people. `intake.toml` is the page your owner agrees to: what the agent may do,
who approves, what must never happen. `policy_cases.json` says who gets a yes and who gets a no.
Causeway's skills (the `skills/` folder of its repository) check that both still match the code.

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
5. Put your own owner, people and capabilities in `intake.toml`, and a yes and a no for each
   capability in `policy_cases.json`.

The invented records last for one process. In your system, use one transaction to
check the key and full request, then the recipient, staff assignment and channel,
and record the result. Every writer must use the same lock. Keep the result for retries.

## Not done yet

If a new rule can ask for another fact, add its name and its lookup in `facts.py`.
The app will refuse to start without a provider for it.

The store is in memory and the signing key is made up at each start. For real use, build a
`Platform` with `environment="production"`, a durable store, your own keys and a validated
judge model. It will not start until the profile's requirements are met.

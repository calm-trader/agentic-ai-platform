# starter-app

A casework assistant that can look up what a claimant's case still needs and write to ask for
it. The agent proposes. Rules decide, a person approves each letter, and everything leaves a
record.
The agent works with tokens: it can name a missing document in a letter without reading it.

After the letter goes out, `run.say("letter_sent", action=receipt.action_id)` confirms it.
The case assignment still matters. The supervisor need only approve the letter itself.

Read in this order: `capabilities.py` (what can happen), `policy.json` (who may, and when),
`facts.py` (what policy asks your systems), `app.py` (all of it as one value).

Two files are for people. `intake.toml` is the page your owner agrees to: what the agent may do,
who approves, what must never happen. `policy_cases.json` says who gets a yes and who gets a no.
Causeway's skills (the `skills/` folder of its repository) check that both still match the code.

Run these from the folder above this one:

```
pytest starter_app
causeway capabilities --app starter_app.app:build
causeway policy simulate --app starter_app.app:build claimant.send_letter --all-facts
causeway lint --app starter_app.app:build
causeway conformance --app starter_app.app:build
causeway controls --app starter_app.app:build
causeway serve-mcp --app starter_app.app:build --session starter_app/session.json
```

`--app` imports and runs this code. `session.json` says who the MCP server acts for. If you add
`"attested": true` to its workload, you vouch that the agent runs from a reviewed image. Nothing
checks it, and policy believes it.

## Make it yours

1. Put your own system behind `Agency` in `facts.py`. Leave `AgencyFacts` answering yes or no.
   **Replace `ai_uses` first.** It says that your agency approved this use of AI. That is invented.
   It has an end date, 90 days after you made this app. From then on every letter is refused and
   the tests that send one fail, until your own AI use inventory answers.
2. Add a capability: one narrow action, its arguments, a verifier, a reconciler.
3. Add the rule that allows it. Without one it is refused.
4. Add a `Sample` in `app.py`, a test for the refusal you care about most, and run the list above.
5. Put your own owner, people and capabilities in `intake.toml`, and a yes and a no for each
   capability in `policy_cases.json`.

## Before you add an action that takes something away

For a change to a right in a decision, appeal, match or fraud check, the profile asks for a
notice with reasons and appeal rights. It also asks for both match checks unless the case
record confirms `no_match_used`. This app runs as service to the claimant, and
`claimant_service` asks for none of them. A capability that stops, reduces or refuses a benefit
must not be allowed here. Allow it only under `eligibility_determination` or `continuing_review`.
No linter or check finds this mistake for you.

## Not done yet

The government profile wants a fresh step-up sign-in and an attested workload before a letter
goes out. `session.json` claims neither, so over MCP the agent can read a case and not write.
Add `authenticated_at` and `attested` once your sign-in and your deployment can stand behind them.

If a new rule can ask for another fact, add its name and its lookup in `facts.py`.
The app will refuse to start without a provider for it.

The store is in memory and the signing key is made up at each start. For real use, build a
`Platform` with `environment="production"`, a durable store, your own keys and a validated
judge model. It will not start until the profile's requirements are met.

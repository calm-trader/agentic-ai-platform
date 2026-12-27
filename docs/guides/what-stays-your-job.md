# What Causeway covers, and what stays your job

**For:** whoever decides that an application may go live. No code needed.
[Up: all pages](../index.md) · Next: [Take it to production](take-it-to-production.md)

A working demo is not a service. This page goes through what a service needs and says who does it.
Causeway has never run in production, so read "covered" as "built and tested", not as "proven in use".

| Mark | Means |
|---|---|
| **Covered** | The framework does it, and a test attacks it |
| **Shared** | The framework does a part and refuses to start, or tells you, without yours |
| **Yours** | The framework does nothing here |

## Access

| Topic | Who | What that means |
|---|---|---|
| API keys | Shared | The agent never gets one. The guard asks [your broker](connect-your-systems.md#credentials) for a grant per action. Keep the keys in a key service |
| Sign-in | Shared | Production does not start without your [sign-in check](take-it-to-production.md#verify-the-person) |
| Roles and approvals | Covered | A [policy pack](write-a-policy-pack.md) says who may do what. Nobody approves their own request |
| Separate tenants | Shared | The store and the guard keep them apart in code. There is no row-level security, because the store is one SQLite file. If you write a store on a database server, turn it on there |
| SQL injection | Shared | Our store passes values as parameters. Your handlers have to do the same |
| Signed webhooks | Covered | [Take in a webhook](connect-your-systems.md#take-in-a-webhook) |

## The AI part

| Topic | Who | What that means |
|---|---|---|
| Prompt injection | Covered, for actions | Text can ask for an action. The rules, the facts and a person decide. A detector helps, and nothing depends on it. [What can still happen](../threat-model.md#what-is-left) |
| Token budgets | Covered | Per run, and per person and day |
| Cost in money | Yours | We count tokens. Multiply by the price list of that day, and set a ceiling with the provider too |
| A provider that fails | Covered, if declared | [The next model answers](connect-your-systems.md#when-a-provider-fails), under the same rules. The judge has no stand-in: without it the guard refuses |
| Streaming | Yours | A reply comes in one piece, because it is checked as a whole |

## Running it

| Topic | Who | What that means |
|---|---|---|
| Limits per minute | Yours | We limit runs and tokens per day, and actions per record or person. Put a limit on requests in front of your web server |
| Telemetry | Shared | The [record](../how-it-works/evidence.md) has the time, tokens and outcome of every call. There is no export to OpenTelemetry |
| Error tracking | Yours | Send the logger `causeway.store` to whoever is on duty. The errors are written so that they hold no personal text |
| Backups | Shared | [`causeway backup`](operate-and-handle-incidents.md#back-up-and-restore) makes and checks a copy. You run it, encrypt it and practise the way back |
| Going back a release | Covered | [Under a new version](operate-and-handle-incidents.md#old-and-new-workers-at-the-same-time). There is no way back for the framework itself on the same store |
| More than one machine | Yours | [What breaks beyond one](../decisions/0018-one-machine.md) |

## Money and personal data

| Topic | Who | What that means |
|---|---|---|
| No payment twice | Covered | One key, one payment, also after a timeout. Your payment system has to accept the key |
| Privacy | Shared | Masking, purposes, holds and [deleting on time](operate-and-handle-incidents.md#deleting-on-time) are here. Backups and your own systems are yours. The profiles map laws of the United States. Nobody has mapped the GDPR |

## Not here at all

Search engine optimisation, web analytics, the layout on a phone, and SPF, DKIM and DMARC for your
mail belong to the application and its domain. The same goes for load tests, a status page and support.

[Take it to production](take-it-to-production.md) · [Map to your regulator](map-to-your-regulator.md)

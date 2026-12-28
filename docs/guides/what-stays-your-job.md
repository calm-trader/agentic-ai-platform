# What Causeway covers, and what stays your job

For managers deciding whether to run a service. What must my organisation supply and run?

Causeway checks requests against the rules and services you supply.
Your organisation owns those services and the results in its records.
Causeway has never run in production.

Before enabling refunds, compare the production checks for the general
profile with the evidence each owner must supply.

| Owner | What Causeway checks | What only your site can show |
|---|---|---|
| Identity team | The [platform](../../src/causeway/sdk/platform.py) requires a sign-in verifier and checks proof of sign-in. | A current session works and a revoked session fails at sign-in. |
| Record owner | A site broker is required. The guard checks its [grant](../../src/causeway/gateway/credentials.py) against the order, request key and operation. | Your payment service accepts the grant for that order and refuses it for another customer’s order. |
| Model owner | The [general profile](../../src/causeway/profiles/general/profile.json) rules out the offline judge. The platform checks model cards against the profile. | Which local cases the judge gets wrong and how the app handles a timeout. |
| Operator | The store must report that it survives a restart. The [SQLite backup tool](../../src/causeway/stores/sqlite.py) checks the copy and stops work in it. | A restored copy stays stopped while you account for payments made since the backup. |
| Release reviewer | The [proof check](../../src/causeway/sdk/release.py) compares the build and requires passing results for lint, conformance and controls. | Who ran the checks, which they skipped and who accepted each gap. |

The [sample handler](../../src/causeway/templates/general/capabilities.py)
accepts a grant but does not enforce it. Test that limit at your payment service.
Rehearse a lost reply with the [sample refund](quickstart.md).
Compare the approved amount with the shop’s posting. If delivery is
uncertain, keep that payment on hold.

**Covered** names a check the framework performs. **Shared** means a
team must also supply a service or enforce part of the rule. **Yours**
means your organisation owns the work. Assign a person to each shared
or site task before enabling a real handler.

## Access

| Job | Responsibility | What to demonstrate |
|---|---|---|
| Sign-in | Shared | The identity team [checks sessions](take-it-to-production.md#verify-the-person) and supplies current roles. Only readers from the same tenant (customer organisation) can open the review packet. The review screen restricts readers within the tenant. |
| Decision | Covered | The [approval service](../../src/causeway/human/decisions.py) checks the reviewer against the requirement and excludes the requester. A supervisor with the right role can still make a poor decision. |
| Credentials | Shared | Your [broker](connect-your-systems.md#credentials) issues a grant of limited rights. The guard checks it before passing it to the handler. The service owner keeps keys and direct access to the payment system away from the agent. |
| Tenant records | Shared | The record owner tests an order from another customer. The shop must check ownership at the write and use safe database queries. A file shared by tenants needs restricted access. |
| Incoming events | Shared | The integration team verifies [signed deliveries](signed-webhook.md) and checks the underlying record. A valid delivery can arrive again. |

## The AI part

| Job | Responsibility | What to demonstrate |
|---|---|---|
| Instructions inside documents | Shared | The guard checks actions routed through it. The app team tests misleading text and [isolates untrusted code](../threat-model.md) from privileged services. |
| Model failure | Shared | For text generation, the [gateway](../../src/causeway/gateway/model_gateway.py) can try an approved substitute listed in the requested model’s [`fallbacks`](../../src/causeway/registry/models.py). Test the substitute on your data. The judge has no automatic substitute. |
| Token use | Covered | The [budget](../how-it-works/model-budget.md) limits calls in a run and charges tokens against run and daily allowances. It can charge the whole reservation when usage is unknown. A provider that uses more than promised can exceed the limit. |
| Cost and response time | Yours | The model owner sets provider spending limits and timeouts, checks invoices and measures delays. Test the judge on real kinds of requests with known answers. |

## Running it

| Job | Responsibility | What to demonstrate |
|---|---|---|
| Traffic and alerts | Yours | Operators set request rates, watch failures and practise [stopping work](operate-and-handle-incidents.md). Decide who responds when a payment stays uncertain. |
| Recovery | Shared | The [SQLite store](../../src/causeway/stores/sqlite.py) checks a backup and sets the global stop switch in the copy. Operators protect copies, [restore one](backup.md) and account for later payments. |
| Release | Shared | The [startup checks](../../src/causeway/sdk/platform.py) compare the production build and its proof. The release owner examines omissions and plans for [older workers](releases.md). |
| More machines | Yours | The supplied store runs on [one machine](../decisions/0018-one-machine.md). Test any replacement under concurrent writes and restarts. |

## Money and personal data

| Job | Responsibility | What to demonstrate |
|---|---|---|
| Repeated payment | Shared | A [request key](../how-it-works/states.md#the-key) connects retries. The payment system must recognise that key and support lookup. A new key can mean new work. |
| Audit | Shared | The auditor compares the [event chain](hand-evidence-to-an-auditor.md) with a signed checkpoint kept elsewhere and the shop's own register. |
| Retention | Shared | The records team sets retention and holds, runs [disposal](disposal.md) and manages separate exports and backups. Map each [profile obligation](map-to-your-regulator.md) to a local owner. |

## Not here at all

Your team provides the review screen, customer support, incident
communications and service monitoring. Ask the service owner to walk
through a refusal and show how a customer reaches someone who can help.

[Take it to production](take-it-to-production.md) · [All pages](../index.md)

# Where Causeway reads values

The last column names the readers in `causeway.strict`. Function paths start at
`causeway`. The gate reads this table and checks the paths against the source.

| Door | Function | Kinds of values | Reader before 0.4 | Reader now |
|---|---|---|---|---|
| Application | sdk.app:AppSpec.__post_init__ | app, build and tenant ids | check_identifier and strip | identifier |
| Approval settings | contracts.human:ApprovalRequirement.__post_init__ | count, time window, switch, queue | type and duration | integer duration boolean text |
| Policy file | policy.pack:_read_waiver | calendar day | day | day |
| Run budget | runtime.budgets:RunBudget.__post_init__ | counts and active time | checks only | integer duration |
| Model card | registry.models:ModelCard.__post_init__ | model and build ids, call tokens | checks only | identifier integer |
| Action limits | contracts.limits:Limit.__post_init__ | quantities and time window | type | integer duration |
| Retrieval | knowledge.retrieval:RetrievalGateway._prepare | page count | type | integer |
| Daily limits | gateway.model_budget:ModelBudgets.__init__ | per-person counts | type | integer |
| Session file | adapters.session:_principal | principal and sign-in time | _moment | identifier moment |
| Release file | sdk.release:read_proof | release time | _made_at | moment |
| Evidence anchor | evidence.anchor:read_anchor | signed time | fromisoformat | moment |
| Sign-in | sdk.platform:_People.sign_in | token and principal from SignInVerifier | check_reader | text identifier |
| Person | contracts.identity:check_principal | person, role and tenant ids | check_id | identifier |
| Workload | contracts.identity:WorkloadIdentity.__post_init__ | agent and build ids | unchecked | identifier |
| Delegation | contracts.delegation:Delegation.__post_init__ | audience and tenant ids | equality | identifier |
| Case | runtime.workflow:Case.number | case number | type and form | text |
| Arguments | registry.capability:ArgumentSpec.normalise | string, number, switch, choice | inline conversion | optional_text whole decimal boolean choice |
| Payment | registry.capability:Capability.normalise | argument map and money with currency | check_amount | mapping minor_units |
| Fact source | gateway.facts:FactDirectory._fetch | FactProvider answer and observation time | isinstance | moment |
| Fact | contracts.facts:Fact.__post_init__ | truth, source and reference | type and strip | boolean text |
| Preview | gateway.transaction_guard:TransactionGuard._preview | preview fields and words | type | mapping |
| Handler | gateway.transaction_guard:TransactionGuard._run_handler | Handler result | isinstance | record |
| Result | registry.capability:CapabilityResult.__post_init__ | tenant id | inline conversion | identifier |
| Output field | gateway.transaction_guard:TransactionGuard._reply | returned data, field names | _plain_output | output text |
| Verification | gateway.transaction_guard:TransactionGuard._verify_effect | Verifier answer | check_answer | boolean |
| Lookup | gateway.transaction_guard:TransactionGuard._ask_reconciler | Reconciler answer | isinstance | record boolean |
| Model | gateway.model_gateway:ModelGateway._attempt | ModelClient reply text | encode | optional_text |
| Usage | judgment.validation:checked_usage | token counts | _count | integer |
| Judge | gateway.model_gateway:ModelGateway._ask_judge | SystemOne answer | validate_answers | text share |
| Independent judge | judgment.validation:ask | SystemOne answer outside a run | direct access | text share |
| Wire judge | judgment.validation:read_reply | model, answers and probabilities | _number and type | mapping text share |
| Typed judge | judgment.validation:validate_answers | model, choices and probabilities | type and _within | text choice share |
| Vote | human.decisions:HumanDecisionService.vote | packet digest, rationale and instant | equality and utc | digest optional_text moment |
| Settlement | human.decisions:HumanDecisionService.settle | yes or no, reason and instant | type | boolean text moment |
| Stored row | stores.codec:loads | stored JSON and tagged instants | parse_json and utc | parse_json moment |
| File | strict:read_json | JSON object or array | parse_json | parse_json |
| Command line | cli.look:simulate | JSON arguments, purpose | parse_json and name | parse_json name |
| MCP | adapters.mcp:_decode | JSON request | json.loads | parse_json |

Use the permanent id issued by the directory, in composed Unicode (NFC).
Use single ordinary spaces inside an id, a straight apostrophe and a plain hyphen.
For public app and workload names the error shows the corrected spelling.
For a private id it describes the required form without printing the id.
Keep case for access. When counting people or separating duties, Causeway folds
case and treats I, i, İ and ı alike. Different alphabets remain distinct even
when letters look alike. The sign-in system must keep those accounts apart.
A word mixing Latin, Cyrillic or Greek letters in a person's id is refused.

A party named in a request can be free text, such as an address on several lines.
For conflicts, holds and limits, comparisons treat runs of whitespace as a space,
dashes as hyphens and curly apostrophes as straight ones. The handler receives the
original text. A party match never grants access.

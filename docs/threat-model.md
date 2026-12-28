# Threat model

For evaluators, operators and auditors. What must the deployment isolate
for the guard’s checks to matter?

Keep agent code away from the service's store, credentials and direct
access to the payment system. A separate process helps only if the host
also restricts what that process can reach.

![Agent code sharing the guard’s rights can go around it. A pipe carries requests between processes. The host must restrict files, keys and network routes. Handlers inside the guard remain trusted.](charts/where-to-run.svg)

## What one process means

A model can be fooled by a document. With only a narrow tool interface
it can ask for whatever the tool expresses. The guard can still refuse.
But a mistaken request within the rules can succeed. A reviewer might
also believe the document.

Now give the agent Python execution in the same process. It may be able
to call the payment client directly, read a token vault or change a
callback. There need be no action or evidence event for a direct call.
An audit of Causeway alone would miss it.

### Needs isolation outside Python, which this version does not give

| Owner | Boundary to enforce | What to check |
|---|---|---|
| Host operator | Separate operating system identities for agent and service | The agent cannot read keys, service configuration, session files or the store |
| Network operator | Limit who can reach the downstream service | The agent cannot make the same change directly |
| Records team | Enforce scope and ownership at the receiving system | A grant for one record cannot change its neighbour |
| Release owner | Protect factories, packages, settings and build output | Identify who can change a handler or replace the proof |
| Auditor | Keep anchors outside the store writer’s reach | Verify an export independently and compare with outside records |

The [Model Context Protocol (MCP) server](../src/causeway/adapters/mcp.py) can carry tools over a pipe.
The [session](../src/causeway/adapters/session.py) says who is asking
and which tools and subject the run covers. A second
process under the same account can still read the same files. Separate
accounts with the same network and credential rights can still do the
same work. Check the [site wiring](guides/connect-your-systems.md) before
giving a service access.

Handlers and packages inside the service share its rights. A grant is
the broker's permission for one call. The guard [checks that grant](../src/causeway/gateway/credentials.py)
against the request.
The receiving system must enforce the rights behind the credential.
For example, the guard can reject a grant naming the wrong order.
A grant naming the right order can still hide a credential that works on
others. Check this with the records team.

## For an action that goes through Causeway's guard

### Cannot be written

| No place in the public interface for | Test |
|---|---|
| A decision handed in, or a second amount beside the arguments | [test_action_digest_binding.py::test_nobody_can_hand_the_guard_a_decision](../tests/test_action_digest_binding.py) |
| Model words or slot values in a statement request | [test_speech.py::test_no_argument_holds_words](../tests/test_speech.py) |
| A caller's version of the outcome in a closing report | [test_report.py::test_report_equals_record](../tests/test_report.py) |
| A later build's wording in place of the original action summary | [test_report.py::test_historical_report](../tests/test_report.py) |
| A second payment charged by a confirmation | [test_speech.py::test_a_confirmation_does_not_spend_again](../tests/test_speech.py) |
| A `Text` value meaning a command | [test_interface.py::test_choices](../tests/test_interface.py) |
| A lasting note through the task-note writer | [test_memory_plane.py::test_no_public_method_writes_a_lasting_note](../tests/test_memory_plane.py) |
| A platform event written through the application's store view or note writer | [test_true_numbers.py::test_an_application_cannot_record_a_platform_event](../tests/test_true_numbers.py) |

### Refused before the action starts

Use these tests to check a particular assumption. The [control guide](how-it-works/what-cannot-go-wrong.md) connects each family to a reported incident.

| Refusal | Test |
|---|---|
| A tier below what the capability touches | [test_registry_touches.py::test_the_highest_floor_counts](../tests/test_registry_touches.py) |
| Money without a total over at least 30 days | [test_registry_touches.py::test_money_needs_a_long_total_per_currency](../tests/test_registry_touches.py) |
| An ordinary change with neither a person nor a specific fact | [test_grounds.py::test_a_bare_allow_does_not_start](../tests/test_grounds.py) |
| An unattended payment without a fact covering its amount | [test_grounds.py::test_money_without_a_person_needs_the_amount](../tests/test_grounds.py) |
| A missing label choice | [test_registry_strings.py::test_outputs](../tests/test_registry_strings.py) |
| An effect with a number outside its declared range | [test_registry_touches.py::test_effect_bounds](../tests/test_registry_touches.py) |
| An ordinary id pattern admitting white space or unbounded letters | [test_registry_strings.py::test_id_syntax](../tests/test_registry_strings.py) |
| An unlabelled id pattern matching a sample card, social security number or key | [test_registry_strings.py::test_secret_id](../tests/test_registry_strings.py) |
| An id pattern matching a sample address without a destination binding or address declaration | [test_registry_strings.py::test_addresses](../tests/test_registry_strings.py) |
| A document with no tenant choice | [test_retrieval_gateway.py::test_no_tenant_no_chunk](../tests/test_retrieval_gateway.py) |
| A run with no declared scope | [test_begin_required.py::test_begin_names_the_scope](../tests/test_begin_required.py) |
| A statement that an unverified payment is complete | [test_speech.py::test_done_needs_a_verified_receipt](../tests/test_speech.py) |
| A quotation without a current public review | [test_speech.py::test_quote_is_exact_and_needs_a_current_review](../tests/test_speech.py) |

#### Permission and competing requests

| Refusal | Test |
|---|---|
| An unresolved reference | [test_guard_steps.py::test_reference_unresolved](../tests/test_guard_steps.py) |
| A new confirmation after an undo or while it is still open | [test_speech.py::test_done_ends_at_the_declared_undo](../tests/test_speech.py), [test_done_is_not_said_while_its_undo_is_open](../tests/test_speech.py) |
| Another effect while one waits in the workflow step | [test_speech.py::test_while_waiting](../tests/test_speech.py) |
| Waiving review for a list without item checks | [test_guard_items.py::test_waiver_cannot_replace_item_checks](../tests/test_guard_items.py) |
| A second payment on the same resource and currency while delivery is uncertain | [test_limits.py::test_payment_waits_for_an_open_outcome](../tests/test_limits.py) |
| A vote carried across a change to an imported local module | [test_code_digest.py::test_a_changed_import_ends_an_approval](../tests/test_code_digest.py) |
| Resuming a waiting approval on a different build | [test_guard_last_moment.py::test_a_new_build_ends_what_waits](../tests/test_guard_last_moment.py) |
| A grant whose declared scope or fields exceed the request | [test_guard_results.py::test_a_wider_grant_never_reaches_the_handler](../tests/test_guard_results.py) |

#### Data, deployment and budgets

| Refusal | Test |
|---|---|
| A destination below the run's class | [test_protect_egress.py::test_class_above_destination](../tests/test_protect_egress.py) |
| A send barred by another run's mark | [test_guard_steps.py::test_marks_are_read_when_the_arguments_are_fixed](../tests/test_guard_steps.py) |
| A search that sends data above the destination's clearance | [test_guard_steps.py::test_search_marks](../tests/test_guard_steps.py) |
| A detected link in outbound prose to an unlisted host | [test_protect_egress.py::test_only_the_named_host_may_receive_a_link](../tests/test_protect_egress.py) |
| Production startup without proof covering the deployed code | [test_platform_start.py::test_production_needs_a_proof_for_this_code](../tests/test_platform_start.py) |
| Required checks recorded as open in the proof | [test_platform_start.py::test_an_open_condition_is_no_proof](../tests/test_platform_start.py) |
| A sandbox credential broker in production | [test_platform_start.py::test_sandbox_broker_in_production](../tests/test_platform_start.py) |
| A principal without proof of sign-in in production | [test_platform_start.py::test_a_typed_principal_in_production](../tests/test_platform_start.py) |
| Omitting the default review without a waiver | [test_registry_touches.py::test_each_kind_asks_a_person](../tests/test_registry_touches.py) |
| Starting under a waiver that has just expired | [test_begin_action.py::test_a_waiver_that_ended_before_the_start](../tests/test_begin_action.py) |
| A fresh tool allowance from reopening the run | [test_guard_run.py::test_reopening_keeps_the_tightest_tool_budget](../tests/test_guard_run.py) |
| A new run over the daily ceiling | [test_true_numbers.py::test_run_201_is_refused](../tests/test_true_numbers.py) |
| A judge call without room in the daily token budget | [test_true_numbers.py::test_a_judge_call_reserves_against_the_day](../tests/test_true_numbers.py) |

A [dated waiver](../src/causeway/policy/pack.py) can lift default review for a
named capability. Other demands for a person still apply. An ordinary
unattended payment needs a record fact covering the amount.

### Only detected

Some issues can surface in code review or a [gate report](../src/causeway/cli/proof.py).
Look at dynamic imports, unbound ids and statement slots that can carry
outside text. Read the choices behind `OPEN`, `SHARED`, `MANY`, `NOBODY`,
`INSIDE` and `holds_address`. A wide choice can be deliberate. Check the
reason for it. A variable can hide the actual run scope from the scan.

[Lint](../src/causeway/lint/__init__.py) can flag some direct displays of model
answers. A queue, file write or callback can escape the check. A handler
can do extra work and a verifier can accept the wrong result. The team
may never detect either mistake.

## Checks that come later

| When | What the check can do | Test |
|---|---|---|
| Before releasing a read | Withhold a different person's record | [test_guard_results.py::test_another_persons_record_is_not_released](../tests/test_guard_results.py) |
| After a write | Mark a reported mismatch unverified. The change may have landed | [test_guard_results.py::test_a_wrong_write_is_unverified](../tests/test_guard_results.py) |
| During recovery | Keep a failed check even when delivery is confirmed | [test_guard_results.py::test_landed_is_not_verified](../tests/test_guard_results.py) |
| Between list items | Stop before the next call. An item in flight can finish | [test_guard_items.py::test_a_switch_between_items_ends_part_done](../tests/test_guard_items.py) |
| On a model reply | Drop an answer from an unexpected model name. The input already left | [test_model_gateway.py::test_model_changed](../tests/test_model_gateway.py) |

## What is left

**People and records.** The [review service](../src/causeway/human/decisions.py)
records who asked to open a packet. It cannot establish that
they read it carefully. People can collude. Staff and customer identifiers
may refer to the same person without matching. A fact provider can answer
from the wrong record.

**Identity and address changes.** For payments and certain labelled sends,
the guard checks for matching address changes or possible restorations
in the last <!-- fact:address.hours -->72<!-- /fact --> hours. A warning
can require review. A send outside those conditions can still go to a
new address. Declaring `names_party=False` can exclude an argument that
actually names the payee. Check the [party rules](how-it-works/parties.md)
and [address tests](../tests/test_address_votes.py).

**Declarations.** A personal output labelled open can escape detection.
A shared document may contain private words. An internal search can
send text outside. A change to someone’s rights can be misdeclared as
a reversible edit. An allowed message can contain a false promise.
A note retained without review can carry a document’s instruction into
later work. Check the [knowledge path](how-it-works/knowledge.md).

**Release evidence.** The [proof](../src/causeway/sdk/release.py) is unsigned.
A person with write access could fabricate it. The [gate](../src/causeway/cli/check.py)
can pass with skipped work or open conditions. Inspect whether it ran
real handlers on a test system. Even then, it covers only the cases tried.
A validation entry cannot establish that a provider’s report exists.
Startup accepts [extra packages in the proof](../tests/test_platform_start.py).
It does not require a recent proof. A vote has a separate, stricter
[build comparison](how-it-works/approvals.md).

**Storage and keys.** An [anchor](../src/causeway/evidence/anchor.py) is a signed
checkpoint of the event chain. Keeping it separately can expose changes
to covered events. It cannot reveal an edit to a
working approval row, an omission before recording or deletion of events
added after the anchor. Protect the vote signing key and keep independent
custody of the anchor. With a shared signing secret, a verifier also has
the power to sign.

**Recovery.** Competing lookups can leave a result unresolved. Read the
current record before [settlement](how-it-works/states.md#getting-out-of-unknown).
The [backup command](guides/backup.md) checks for leftover database files.
A manual copy beside another database’s journal can be damaged. Compare
work since the copy with the outside system before enabling any new calls.

**Cost and timing.** A delay or an exhausted allowance can disclose
information. [Budgets](how-it-works/model-budget.md) cannot control provider
prices or spending under another identity.

## Guessing a hidden value

A match against a hidden value does not by itself tell the agent that a guess was right.
[The data checks](how-it-works/data.md) leave several ways to learn or disclose a value.

1. **The system can confirm the guess.** A lookup by birth date or a fact that depends on the
   value can change the answer. An argument accepting the label can still reveal whether the
   value has the right form.
2. **Matching has limits.** The [vault](../src/causeway/protect/vault.py)
   can recognise changes in case, formatting and some spellings of numbers.
   A paraphrase can escape it. After a restart or in a different process,
   even the original words may go unrecognised. Stored marks still restrict destinations.
3. **A run and its helpers count as one reader.** What one saw, all are treated as having seen.
4. **Tokens can reveal equality.** A token stands in for a protected value.
   Equal stored values with the same label can get the same token in one run.
   The vault distinguishes the agent's own words.
5. **The guard knows only what it showed.** A user or the model's training can supply a value
   by another route.
6. **The source of a prompt matters.** `run.ask` treats supplied words as yours. If your workflow
   inserts an agent's guess, a correct guess can mark the run and a later refusal can reveal it.
   `ModelGateway.complete` does the same outside assistant messages.
7. **An open output can echo an argument.** The guard tries to return typed words as typed
   and tokens as tokens. A stored value equal to a whole argument can then appear in clear.
   An item in a list counts when the whole list returns. A short word inside a longer one can
   escape matching. A changed number or a fragment can get its own token. An unrelated value
   equal to a token's contents can get the same token. Reordered or joined words can defeat
   the comparison. A plain yes or no comes back as it is.
8. **A labelled echo can confirm equality.** Keep a field that merely echoes input separate
   from a field read from a record. Label every protected field at its source.

## What we did not look at

Physical access, the operating system, the interpreter, side channels and the provider's own
security are outside these tests. The team wrote this account of its own checks.
Causeway has never run in production. Power loss, real services behind the
example apps and interoperability with an independent MCP library remain
untested here. The [pipe tests](../tests/test_adapters_mcp.py) use the project’s own client.

[Ten rules and reported cases](how-it-works/what-cannot-go-wrong.md) ·
[Earlier review](what-the-second-attack-found.md) · [Follow-up review](what-the-security-team-found.md) ·
[All pages](index.md)

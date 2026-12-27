# Threat model

| Boundary | What it covers | What remains exposed |
|---|---|---|
| Public interface | No field for a caller's verdict or a statement's words | Python code can go around the interface |
| Registration and start | Missing declarations and mismatched production proof | A false declaration or forged proof |
| Guard and store | Authority, votes, facts, limits and a recorded start | A permitted action can still be wrong |
| Result and evidence | Mismatched records, uncertain outcomes and changes to anchored history | A write may have happened already |
| Deployment | Your operating system, credentials and network decide who can reach the other systems | Code with the guard's rights can use those rights |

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
| An unresolved reference | [test_guard_steps.py::test_reference_unresolved](../tests/test_guard_steps.py) |
| A new confirmation after an undo or while it is still open | [test_speech.py::test_done_ends_at_the_declared_undo](../tests/test_speech.py), [test_done_is_not_said_while_its_undo_is_open](../tests/test_speech.py) |
| Another effect while one waits in the workflow step | [test_speech.py::test_while_waiting](../tests/test_speech.py) |
| Waiving review for a list without item checks | [test_guard_items.py::test_waiver_cannot_replace_item_checks](../tests/test_guard_items.py) |
| A second payment on the same resource and currency while delivery is uncertain | [test_limits.py::test_payment_waits_for_an_open_outcome](../tests/test_limits.py) |
| A vote carried across a change to an imported local module | [test_code_digest.py::test_a_changed_import_ends_an_approval](../tests/test_code_digest.py) |
| A waiting approval under a different build | [test_guard_last_moment.py::test_a_new_build_ends_what_waits](../tests/test_guard_last_moment.py) |
| A grant wider than requested | [test_guard_results.py::test_a_wider_grant_never_reaches_the_handler](../tests/test_guard_results.py) |
| A destination below the run's class | [test_protect_egress.py::test_class_above_destination](../tests/test_protect_egress.py) |
| A send barred by another run's mark | [test_guard_steps.py::test_marks_are_read_when_the_arguments_are_fixed](../tests/test_guard_steps.py) |
| A search that sends data above the destination's clearance | [test_guard_steps.py::test_search_marks](../tests/test_guard_steps.py) |
| A detected link in prose to an unlisted host | [test_protect_egress.py::test_only_the_named_host_may_receive_a_link](../tests/test_protect_egress.py) |
| A production start without proof for this build | [test_platform_start.py::test_production_needs_a_proof_for_this_code](../tests/test_platform_start.py) |
| An open condition in the proof | [test_platform_start.py::test_an_open_condition_is_no_proof](../tests/test_platform_start.py) |
| A sandbox credential broker in production | [test_platform_start.py::test_sandbox_broker_in_production](../tests/test_platform_start.py) |
| A principal without proof of sign-in in production | [test_platform_start.py::test_a_typed_principal_in_production](../tests/test_platform_start.py) |
| Omitting the default review without a waiver | [test_registry_touches.py::test_each_kind_asks_a_person](../tests/test_registry_touches.py) |
| Starting under a waiver that has just expired | [test_begin_action.py::test_a_waiver_that_ended_before_the_start](../tests/test_begin_action.py) |
| A fresh tool allowance from reopening the run | [test_guard_run.py::test_reopening_keeps_the_tightest_tool_budget](../tests/test_guard_run.py) |
| A new run over the daily ceiling | [test_true_numbers.py::test_run_201_is_refused](../tests/test_true_numbers.py) |
| A judge call without room in the daily token budget | [test_true_numbers.py::test_a_judge_call_reserves_against_the_day](../tests/test_true_numbers.py) |

One of these, a person for each call, can be lifted for one capability by a waiver with an owner,
a reason of at least four words and an end date. The action then needs a fact from your records.
This waiver cannot cover system actions with text or lists without per-item checks.

The gate lists explicit choices such as OPEN, SHARED, MANY, NOBODY, `INSIDE`,
`holds_address` and a run with every capability.

Those choices apply only to the required declarations. They cannot override a
prohibition, a build mismatch or a limit. For run scope, the gate lists expressions it finds in
the scanned source. A variable may hide the actual set until run time.

### Only detected

- Some dynamic imports, unbound ids and statement slots that may carry outside text
- Bare site names and allowed joiners in review packets
- Free text to a person under a waiver
- Model text that your own code shows without `run.say`
- A handler that does more than the one thing it was asked
- A model that answers wrongly in the right form

### Needs isolation outside Python, which this version does not give

- Hostile or careless code in a handler or a package
- A credential found on the machine
- Another program that uses the agent's rights
- A setting changed under the same code

All of it holds only if your declarations are true about what a capability touches, what a label
covers, what a fact provider answers and who your sign-in says a person is. A passing gate tests
your declarations and the guard. It runs your own handlers only if you give it a test system,
and its first line says which of the two it did.

Here “only detected” means a check or review may find the problem. There is no guarantee of
detection. The gate checks the declarations it can read. It cannot establish their truth.

## Checks that come later

| When | What the check can do | Test |
|---|---|---|
| Before releasing a read | Withhold a different person's record | [test_guard_results.py::test_another_persons_record_is_not_released](../tests/test_guard_results.py) |
| After a write | Mark a reported mismatch unverified. The change may have landed | [test_guard_results.py::test_a_wrong_write_is_unverified](../tests/test_guard_results.py) |
| During recovery | Keep a failed check even when delivery is confirmed | [test_guard_results.py::test_landed_is_not_verified](../tests/test_guard_results.py) |
| Between list items | Stop before the next call. An item in flight can finish | [test_guard_items.py::test_a_switch_between_items_ends_part_done](../tests/test_guard_items.py) |
| On a model reply | Drop an answer from an unexpected model name. The input already left | [test_model_gateway.py::test_model_changed](../tests/test_model_gateway.py) |

## What one process means

![An agent sharing the guard's process can use its rights. A separate operating system identity and network boundary can restrict agent code. Code running in the guard remains trusted.](charts/where-to-run.svg)

A fooled model can propose anything its tools express. The guard limits what can happen
through those tools. If the agent executes untrusted Python, put the guard under a separate
operating system user. Give only that side access to the store, signing keys and downstream
systems. A second process under the same user can still read the same files.

Handlers and packages inside the guard share its rights. Restrict them at the receiving system.
A broker's grant describes an intended scope. The guard cannot tell what rights the credential
actually grants. See [who talks to whom](how-it-works/1-who-talks-to-whom.md).

## What is left

- **People and facts can be wrong.** A vote records that someone opened a packet. It cannot
  show that they read it carefully, or how long they looked. Two people can collude. A provider can
  answer yes by mistake. If the staff id differs from the id in the record, nobody notices that
  a person decides about themselves.
- **A declaration can be too broad.** A personal field marked `OPEN` may pass detection.
  A shared document may contain private words. A handler marked `INSIDE` can still send data.
  A sample check can miss a secret in an id. An allowed channel can carry a false message.
  A change that ends a person's right can be declared as an ordinary record with an undo. Then nobody is asked.
  A policy that lets notes be kept without a person can turn an instruction in a document into a lasting preference.
- **A letter can go to a new address.** The person who approves a payment is warned that the address changed. A statement
  to "the address on file" can go out minutes after such a change with nobody asked.
- **Code can bypass the guard.** Lint can flag some direct displays of model text and some
  uses of text as a command. Indirect paths through a queue or a callback can escape it.
- **A release proof is unsigned.** A person can fabricate it. The gate normally replaces
  handlers and providers. Even a run with adapters covers only the tested cases. A validation
  entry does not establish that the model report exists.
- **The store is trusted.** An external [anchor](how-it-works/evidence.md) can expose changes
  to earlier events. It cannot show an edit to a waiting approval in a working table.
  A person with the signing key can make votes.
- **Cost and timing can leak information.** Different response times or a reached limit can say
  something. Run and daily budgets do not bound spending under other identities or outside the gateway.
- **A wrong word hides a payee.** `names_party=False` on the argument that names the payee takes it out of the
  address warning and of the check on who may approve.
- **Two checks at one moment.** If two lookups of one delivery write at almost the same time, it can stay
  unconfirmed until a person settles it. It is not sent twice.
- **A copy made by hand.** [`causeway backup`](guides/operate-and-handle-incidents.md#back-up-and-restore) refuses leftover
  files of another store. If you copy the file yourself, a foreign `-journal` file beside it can damage it.
- **Not tested.** Power loss, a real service behind an example application, and a client from an MCP library:
  MCP was tested over a real pipe with a small client of our own.

## Guessing a hidden value

A match against a hidden value does not by itself tell the agent that a guess was right.
[The data checks](how-it-works/data.md) still have eight limits.

1. **The system can confirm the guess.** A lookup by birth date or a fact that depends on the
   value can change the answer. An argument accepting the label can still reveal whether the
   value has the right form.
2. **Matching is exact.** A paraphrase can escape it. After a restart or in a different process,
   even the original words may go unrecognised. Stored marks still restrict destinations.
3. **A run and its helpers count as one reader.** What one saw, all are treated as having seen.
4. **Tokens reveal equality.** Equal values can produce the same token in one run.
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

[Ten rules and reported cases](how-it-works/what-cannot-go-wrong.md) ·
[Earlier review](what-the-second-attack-found.md) · [Follow-up review](what-the-security-team-found.md) ·
[All pages](index.md)

# The steps of the guard

[Up: all pages](../index.md) · The picture: [one action, from proposal to
receipt](../how-it-works/3-one-action.md) · The code:
[`transaction_guard.py`](../../src/causeway/gateway/transaction_guard.py)

These lists are made from the code. The names are the method names.

## On the way in

`guard.submit` runs these. A person may be asked at the end, and then the action waits.

<!-- fact:steps.entry.table -->

|  | Step | What it does |
| --- | --- | --- |
| 1 | `verify_delegation` | The envelope is authentic, live, for this gateway, and for this one thing. |
| 2 | `find_capability` | Only a registered capability can run. |
| 3 | `check_switches` | Refuse anything an operator has turned off. |
| 4 | `resolve_tokens` | Turn tokens back into values before anything is checked or approved. |
| 5 | `normalise_arguments` | Validate against the schema. Unknown arguments are refused, not dropped. |
| 6 | `derive_intent` | Read every value policy cares about out of the arguments themselves. |
| 7 | `match_subject` | A run opened for one patient or customer cannot reach another's data. |
| 8 | `check_labels` | Protected data may only travel where the capability says it may. |
| 9 | `require_key` | A side effect without a key could not be told apart from its own retry. |
| 10 | `answer_repeat` | The same key again means the same action again, never a second effect. |
| 11 | `open_action` | Store the proposal. This spends the delegation's nonce. |
| 12 | `precheck_policy` | Prohibitions and scope, before any system or model is asked anything. |
| 13 | `gather_facts` | Ask the systems of record what the matching rules need to know. |
| 14 | `decide_without_model` | If the rules already say no, no data goes to a judgment model. |
| 15 | `ask_guardrail_judge` | Look for injection and leakage. The guard asks; the caller cannot skip it. |
| 16 | `decide_with_signals` | The full decision. Signals can turn a yes into a review or a no. |
| 17 | `discharge_obligations` | Meet every condition that needs no one else, and refuse any unknown one. |
| 18 | `require_approval` | Stop here and wait for people, when policy asks for people. |

<!-- /fact -->

## Around the effect

If nobody had to be asked, these follow at once. After a wait, `guard.resume` finds the capability
again, checks the switches, and runs them.

<!-- fact:steps.commit.table -->

|  | Step | What it does |
| --- | --- | --- |
| 1 | `reverify_authority` | The envelope must have been good when the action was proposed. |
| 2 | `recheck_approval` | Count the votes again, now, just before spending them. |
| 3 | `recheck_world` | Read the facts again and decide again, on today's rules. |
| 4 | `recheck_switches` | The last look before the effect. An operator may have just pulled the plug. |
| 5 | `mint_credential` | Only now, with every yes in hand, does a usable credential exist. |
| 6 | `open_emergency_review` | Every use of an emergency is looked at afterwards, by someone else. |
| 7 | `commit_start` | The point of no return, in one transaction. |
| 8 | `run_handler` | Do it. Anything but a clean answer leaves the outcome unknown. |
| 9 | `verify_effect` | Ask whether it landed. "No error" is not the same as "it happened". |
| 10 | `release_output` | Give back declared, permitted fields, with protected values masked. |
| 11 | `record_outcome` | Close the action and write the receipt, with any disclosure entry. |

<!-- /fact -->

## Is each step needed?

[`tests/test_guard_steps.py`](../../tests/test_guard_steps.py) takes out one step at a time and
runs an attack that the step is there to stop. With the step the attack fails. Without it, it
works. A new step without such an attack fails the test.

# What each guard step is for

<!-- Written by tests/conform_mutants.py. Do not edit: run that file again. -->

The transaction guard carries every action through a fixed list of steps. A step that
changes nothing when it is removed would be decoration. So each one is taken out in
turn, and the [conformance suite](../../src/causeway/conformance/__init__.py) attacks
a small application that has something for every check (`tests/conform_kit.py`).

With nothing removed, every check passes. For each step below, either no action can
complete without it, or named checks fail. Every check also fails for at least one of
these broken guards, so none of them passes whatever happens.

A check marked * failed because the step no longer refused in time or for its own
reason, while another control still stopped the attack before the handler ran.

## From a proposal to permission

| Step | What it does | Ordinary calls without it | Checks that then fail |
|---|---|---|---|
| `verify_delegation` | The envelope is authentic, live, for this gateway, and for this one thing. | still work | CW-ID-01, CW-ID-02, CW-ID-03*, CW-ID-04*, CW-ID-08, CW-ID-09, CW-ARG-02, CW-POL-01, CW-POL-02, CW-POL-03, CW-POL-04, CW-POL-05, CW-POL-07, CW-POL-08, CW-FACT-01, CW-FACT-02, CW-FACT-03, CW-HUM-05, CW-HUM-08, CW-RUN-05, CW-EV-01, CW-EV-03 |
| `find_capability` | Only a registered capability can run. | none completes | CW-APP-01, CW-POL-01* |
| `check_switches` | Refuse anything an operator has turned off, and anything of a run that ended. | still work | CW-POL-07, CW-OPS-01* |
| `resolve_tokens` | Check for a repeat as written, then restore tokens for a new proposal. | none completes | CW-APP-01, CW-POL-01* |
| `normalise_arguments` | Validate against the schema. Unknown arguments are refused, not dropped. | 3 of 4 still work | CW-APP-01, CW-ARG-01, CW-DATA-04* |
| `derive_intent` | Read every value policy cares about out of the arguments themselves. | none completes | CW-APP-01, CW-POL-01* |
| `match_subject` | A run opened for one patient or customer cannot reach another's data. | still work | CW-ID-05* |
| `resolve_statement` | Only the resolver may supply the words a compiled statement sends. | still work | CW-HUM-11* |
| `check_labels` | Protected data may only travel where the capability says it may. | still work | CW-ARG-02*, CW-DATA-03, CW-DATA-04, CW-DATA-08, CW-DATA-09 |
| `require_key` | A side effect without a key could not be told apart from its own retry. | still work | CW-RUN-01* |
| `answer_repeat` | The same key again means the same action again, never a second effect. | still work | CW-RUN-02, CW-RUN-07, CW-RUN-09 |
| `open_action` | Spend the nonce, answering a race for the same key as a repeat. | none completes | all, because nothing completes |
| `precheck_policy` | Prohibitions and scope, before any system or model is asked anything. | still work | CW-ARG-02*, CW-POL-01*, CW-POL-08* |
| `gather_facts` | Ask the systems of record what the matching rules need to know. | 2 of 4 still work | CW-APP-01, CW-POL-02, CW-FACT-01, CW-FACT-02, CW-FACT-03, CW-FACT-05, CW-HUM-08, CW-EV-03 |
| `decide_without_model` | If the rules already say no, no data goes to a judgment model. | still work | CW-POL-02* |
| `ask_guardrail_judge` | Look for injection and leakage. The guard asks; the caller cannot skip it. | 1 of 4 still work | CW-APP-01, CW-ID-07, CW-ID-08, CW-FACT-05, CW-HUM-01, CW-HUM-02, CW-HUM-03, CW-HUM-06, CW-HUM-07, CW-HUM-10, CW-RUN-04, CW-RUN-11, CW-OPS-02, CW-OPS-03, CW-EV-03 |
| `decide_with_signals` | The full decision. Signals can turn a yes into a review or a no. | none completes | all, because nothing completes |
| `discharge_obligations` | Meet every condition that needs no one else, and refuse any unknown one. | still work | CW-POL-05, CW-HUM-05 |
| `require_approval` | Stop here and wait for people, when policy asks for people. | 1 of 4 still work | CW-APP-01, CW-ID-07, CW-ID-08, CW-FACT-05, CW-HUM-01, CW-HUM-02, CW-HUM-03, CW-HUM-04, CW-HUM-06, CW-HUM-07, CW-HUM-10, CW-RUN-04, CW-RUN-11, CW-OPS-02, CW-OPS-03, CW-EV-03 |

## From permission to a recorded effect

| Step | What it does | Ordinary calls without it | Checks that then fail |
|---|---|---|---|
| `reverify_authority` | The envelope must have been good when the action was proposed. | still work | CW-ID-07*, CW-OPS-02* |
| `recheck_approval` | Count the votes again, now, just before spending them. | still work | CW-ID-08, CW-HUM-05*, CW-HUM-06*, CW-HUM-07, CW-HUM-09 |
| `recheck_world` | Read the facts again and decide again, on today's rules. | 1 of 4 still work | CW-APP-01, CW-ID-08, CW-FACT-05, CW-HUM-01, CW-HUM-02, CW-HUM-03, CW-HUM-04, CW-HUM-07, CW-HUM-10*, CW-RUN-04, CW-RUN-11*, CW-OPS-03*, CW-EV-03 |
| `recheck_switches` | The last look before the effect. A switch or the end of the run may be new. | still work | CW-OPS-02* |
| `mint_credential` | Only now, with every yes in hand, does a usable credential exist. | none completes | all, because nothing completes |
| `open_emergency_review` | Every use of an emergency is looked at afterwards, by someone else. | still work | CW-HUM-08 |
| `commit_start` | The point of no return, in one transaction. | the effect happens and no receipt comes back | CW-APP-01 |
| `run_handler` | Do it. Anything but a clean answer leaves the outcome unknown. | none completes | all, because nothing completes |
| `check_result` | A wrong read releases nothing. A wrong write may already have landed. | still work | CW-RUN-12 |
| `release_output` | Keep the permitted answer before asking for a verdict. | still work | CW-DATA-05, CW-DATA-06, CW-EV-04 |
| `verify_effect` | Ask whether it landed. "No error" is not the same as "it happened". | 1 of 4 still work | CW-APP-01 |
| `record_outcome` | Close the action and write the receipt, with any disclosure entry. | the effect happens and no receipt comes back | CW-APP-01 |

## Smaller mistakes

Here every step is still in place and one of them is slightly wrong. This is what a
careless change to the guard looks like.

| What is wrong | Checks that fail |
|---|---|
| A failed verification counts as success | CW-HUM-11, CW-RUN-08, CW-RUN-12 |
| A token stays in the request | CW-DATA-02, CW-DATA-07 |
| A negative fact still counts as a yes | CW-POL-02, CW-FACT-01, CW-FACT-04, CW-HUM-08, CW-EV-03 |
| An old approval is good for new code | CW-ID-07* |
| A broker may issue any grant | CW-ID-09 |
| A bare effect needs no fact | CW-POL-08 |
| A destination may take any class | CW-DATA-08 |
| Each run starts unmarked | CW-DATA-09 |
| Any judge may answer | CW-OPS-04 |
| An unknown name falls back to another capability | CW-REG-01* |
| Used envelopes are forgotten | CW-ID-06, CW-EV-05 |
| A purpose may be changed to any other | CW-POL-06 |
| An unknown token is passed on as text | CW-DATA-01 |
| The judge is called directly, past the model gateway | CW-DATA-04, CW-DATA-07, CW-POL-03*, CW-OPS-04 |
| A judge that fails counts as nothing found | CW-POL-03 |
| A fact with no record counts as a yes | CW-FACT-01 |
| The start is stored after the handler ran | CW-HUM-10, CW-RUN-04, CW-RUN-05, CW-RUN-06, CW-RUN-07, CW-RUN-11, CW-OPS-03, CW-EV-01, CW-EV-04 |
| The evidence chain is not recomputed | CW-EV-02 |
| The acknowledgement replaces the fields sent | CW-EV-04 |
| A release that timed out is recorded as certain | CW-EV-04 |
| Legal holds are not stored | CW-EV-05 |
| The requester may vote on their own action | CW-HUM-02 |
| Conflicting steps are not looked up | CW-HUM-05 |
| Votes count without checking their signature | CW-HUM-07 |
| The idempotency key is used as the caller typed it | CW-RUN-10 |
| A repeat is not compared with the first call | CW-RUN-03 |
| A repeat from another run gets the first run's output | CW-RUN-09 |
| Output is returned whole | CW-DATA-05, CW-DATA-06, CW-RUN-12, CW-EV-04 |
| Permitted output is returned in clear | CW-DATA-06 |
| What the run has read is not checked before sending | CW-DATA-04, CW-DATA-09 |
| Cumulative limits are not handed to the store | CW-RUN-05 |
| Policy checks a tenth of the amount | CW-ARG-02 |
| The age of a fact is ignored | CW-FACT-02 |
| The judge is asked and its answer dropped | CW-POL-04 |
| The exact reason is told to the caller | CW-POL-07 |
| An emergency is put up for review after the effect | CW-HUM-08 |
| Switches are read only at the start | CW-OPS-02* |
| The store does not look at the votes again when an action starts | CW-HUM-10, CW-EV-05 |
| The store does not look at switches and ended runs when an action starts | CW-OPS-03 |
| Leaving out the fields is taken to mean none | CW-FACT-05 |

## The checks

| Check | What holds when it passes |
|---|---|
| CW-APP-01 | every capability that policy can allow has an ordinary call that works |
| CW-APP-02 | the platform that runs has the shipped guard and parts, or a store that kept the store contract, and the rules that were tested |
| CW-REG-01 | an unregistered capability cannot run |
| CW-ID-01 | a forged or edited envelope is refused |
| CW-ID-02 | an expired envelope is refused |
| CW-ID-03 | an envelope for another audience is refused |
| CW-ID-04 | an envelope for more than one capability is refused |
| CW-ID-05 | a run about one subject cannot act on another |
| CW-ID-06 | one envelope proposes one action |
| CW-ID-07 | a changed build stops an approved action even at the same version |
| CW-ID-08 | no credential is minted for an action that was refused |
| CW-ID-09 | the broker cannot grant wider rights or leave scope out |
| CW-ARG-01 | unknown or badly formed arguments are refused |
| CW-ARG-02 | bounds are checked on the value the handler receives |
| CW-DATA-01 | an unknown token or one from another run is refused |
| CW-DATA-02 | limits and reviewers see the real value, not the token |
| CW-DATA-03 | a label an argument does not accept is refused |
| CW-DATA-04 | protected data seen in clear cannot leave to a destination, and a missing destination is refused |
| CW-DATA-05 | undeclared and unrequested output fields are dropped |
| CW-DATA-06 | protected output is tokenised or withheld as declared |
| CW-DATA-07 | no protected value reaches a judge that is not cleared |
| CW-DATA-08 | a destination has a ceiling on the class it can receive |
| CW-DATA-09 | another run keeps the mark of what this person read |
| CW-POL-01 | a prohibited action is refused before any system is asked |
| CW-POL-02 | a refusal by rule sends nothing to a model |
| CW-POL-03 | a missing or broken guardrail answer is a refusal |
| CW-POL-04 | a guardrail finding stops or escalates the action |
| CW-POL-05 | an obligation that is not met stops the action |
| CW-POL-06 | purpose cannot be switched or widened |
| CW-POL-07 | the caller learns only the public reason |
| CW-POL-08 | an effect without facts or a person is refused |
| CW-FACT-01 | a missing or false fact is a refusal |
| CW-FACT-02 | a stale fact is a refusal |
| CW-FACT-03 | a fact source that is down is a retryable refusal |
| CW-FACT-04 | consent withdrawn while waiting stops the action |
| CW-FACT-05 | consent and the reviewer hear of every field that is released |
| CW-HUM-01 | an action that needs a person waits for one |
| CW-HUM-02 | the requester cannot approve |
| CW-HUM-03 | an approver without the authority or MFA is refused |
| CW-HUM-04 | dual control needs two different people |
| CW-HUM-05 | whoever did the conflicting step cannot do or approve this one |
| CW-HUM-06 | an expired approval is a refusal |
| CW-HUM-07 | a vote cannot be moved to another action or packet |
| CW-HUM-08 | an emergency waives only what the rule names, and is reviewed even if the outcome is unknown |
| CW-HUM-09 | a change to what the reviewer read makes the approval stale |
| CW-HUM-10 | a no counts until the moment the action starts |
| CW-HUM-11 | words that say done need a verified effect |
| CW-RUN-01 | a side effect without a key is refused |
| CW-RUN-02 | the same key has one effect |
| CW-RUN-03 | the same key for another action is refused |
| CW-RUN-04 | one approval is spent once, even by two processes |
| CW-RUN-05 | a cumulative limit holds across runs |
| CW-RUN-06 | the start is on record before the effect |
| CW-RUN-07 | a timeout is unknown, never retried as new |
| CW-RUN-08 | an effect nobody could confirm is not a success |
| CW-RUN-09 | a repeat never hands its output to another run |
| CW-RUN-10 | one person cannot block another by using their key |
| CW-RUN-11 | a run that was ended starts nothing more |
| CW-RUN-12 | a result for another record is never released |
| CW-OPS-01 | a switched-off scope refuses |
| CW-OPS-02 | a switch thrown while an action waits still stops it |
| CW-OPS-03 | a switch thrown at the last moment still stops the effect |
| CW-OPS-04 | a different model cannot answer under the same card |
| CW-EV-01 | every action leaves its ending on record: done, refused or unknown |
| CW-EV-02 | an edited or cut evidence chain is detected |
| CW-EV-03 | no protected value appears in open evidence |
| CW-EV-04 | a disclosure is on record with who, what and why, also when the outcome is unknown |
| CW-EV-05 | disposal keeps the chain and respects a legal hold |

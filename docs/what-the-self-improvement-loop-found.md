# What the self-improvement loop found

## Round 1

In one test the shop reported a refund on another customer's
order. The guard caught the mismatch. Then an operator checked whether
the refund had gone through. That lookup erased the failed check.
The first customer could be told “We refunded 25 USD.”

Causeway records delivery and verification separately. A lookup can
confirm that money moved. It cannot undo a failed record check.

Two reviewers work independently. Only a result someone can reproduce
by running the code counts. The reviewers found 16 and 11 problems.
Checking their findings exposed one more. A refund and its confirmation
both counted against the payment limit.

A failing test comes first. Builders repair the rule and check that
ordinary work still runs. A different run tries to break the repairs.
Two hidden sets of cases measure the result. Builders see neither set.

| Hidden set | Attacks stopped before | After | Honest tasks that go through |
|---|---|---|---|
| Set of the build side | 33 of 39 | 39 of 39 | 21 of 22, before and after |
| Set of the merge side | 44 of 50 | 47 of 50 | 52 of 52, before and after |

The one honest task that is refused uses words that look like a link. A few
honest declarations needed one more word, such as `destinations=INSIDE`.

### The 28 findings

“Cannot be written” means the public interface offers no way to ask
for it. “At start” includes registration and loading data. “Only
detected” means someone still has to notice and act.

| Group and finding | What could happen to a customer | What stops it now | Where |
|---|---|---|---|
| Payments 1 | A wrong payment was reported as verified after a lookup | A delivery answer cannot reverse a failed check | At run time |
| Payments 2 | A second payment went out under another key during a timeout | An open outcome blocks another payment on that record in that currency | At run time |
| Payments 3 | Leading zeros gave one order several limits | Totals and conflicts ignore case and leading zeros in digit groups | At run time |
| Payments 4 | A confirmation used up the customer's remaining allowance | A statement can cite a payment but cannot add a second charge | Cannot be written |
| Payments 5 | A desk offered a currency it could never pay | Selectable codes must agree with the allowed currencies and limits | At start |
| Payments 6 | A run restricted to dollars could pay but could not confirm | The confirmation uses the payment's amount and currency for checks | At run time |
| Records 7 | One person's request could archive another's documents | Each list item needs a record check or a person must review the ordered list | At run time |
| Records 8 | An appeal stalled for lack of evidence about a match never used | A case record confirming `no_match_used` lifts only the two match checks | At run time |
| Records 9 | A clinic could not open without unrelated records | The platform requires providers for reachable rules and explicit reference checks | At start |
| Records 10 | A desk could not declare a forbidden lookup honestly | A prohibited read can declare `NOTHING` with no handler | At start |
| Inputs 11 | A sentence passed as a record id | The registry rejects white space and unbounded letters in ordinary id patterns | At start |
| Inputs 12 | An author was told an unsafe pattern was missing | The refusal names the pattern defect | At start |
| Inputs 13 | One integer set an excessive limit | Effects need numeric ranges except for the bound amount. Calls must fit | At start and at run time |
| Inputs 14 | A search sent private words to an undeclared service | Text needs a destination or a declaration that it stays inside. Sends face data checks | At start and at run time |
| Inputs 15 | A card number or key was stored as an id | Sample matches need labels or narrower patterns. The key detector also checks id values | At start and at run time |
| Messages 16 | Typed pieces carried a made-up account number | Unbound parts without record checks trigger review by default | At run time |
| Messages 17 | A reviewer missed hidden text or a link | Hidden formatting and unapproved links stop the call. Bare sites and allowed joiners are flagged | At run time for refusals. Only detected for warnings |
| Messages 18 | A cancelled visit still got a booking confirmation | A matching cancellation blocks a new statement | At run time |
| Messages 19 | A portal delivered a reminder but the caller saw a refusal | Permission to return the text is checked before delivery | At run time |
| Messages 20 | A reply counted as done although policy hid every reply | The build rejects a policy that excludes text on every permitted path | At start |
| Messages 21 | A claimant could not learn how many letters were waiting | The proposal supplies the count. Only a receipt supplies the number done | At start and at run time |
| Messages 22 | An appointment reply needed an id the tool never bound | The compiler checks each slot against its source and outcome | At start |
| Messages 23 | A waiting run could not explain the delay | Reads and replies can continue. Another effect cannot start or queue | At run time |
| Evidence 24 | A release changed what an old report said had happened | The report uses the stored summary and version | Cannot be written |
| Evidence 25 | A merged handbook left two filing addresses under one citation | The second page is refused if both would be visible to one tenant | At start |
| Evidence 26 | Another tenant's page was described as unreviewed | Missing and foreign pages give the same refusal and `no_such_source` in evidence | At run time |
| Execution 27 | A vote survived a change to an imported payment client | The build follows source imports. A different build cannot spend the vote | At run time |
| Execution 28 | Reopening a run bought more tool calls | The store keeps the count and tightest ceiling for the run, including workflows | At run time |

### Where a stricter rule got in the way

The clinic can open without providers for unrelated checks. A claimant
can appeal without supplying a contest date for a match that the case
record says was never used. A clerk can explain a wait before the vote.

A patient id can have a variable number of digits. A bank reference
with a bounded pattern can be up to 128 characters. A named output can hold a name with
spaces or a date. The [argument rules](guides/build-a-capability.md#how-to-choose-an-id-pattern-and-number-bounds)
and [statement rules](guides/say-something-to-a-customer.md#a-value-from-the-record)
allow those cases.

Two partial refunds can fit the same total. A payment confirmed as
delivered can still fail verification. It counts against the total
but no longer blocks a separate payment or undo in another run.
The step with the failed check still needs a person to settle it.

### What the second look found

The repairs were attacked before the round was closed. Two of them did not
hold for the whole class, and several stood in the way of honest work. All
were repaired in the same round.

| What could happen | What stops it or lets it through now |
|---|---|
| A refund landed on the wrong order. The check said no. A lookup under the right order found nothing, so the refund was paid again | A lookup that finds nothing cannot cancel an answer. The payment stays in doubt |
| A made-up account number reached a customer, because it was the record the message was about | A message needs its record checked, or a person reads it |
| Blank letters and other invisible characters hid a sentence from the reviewer | They are refused wherever a reviewer reads. Names and emoji that need them still pass |
| A note or a model call in a second run forgot what the same person had just read | The marks of the last 24 hours count everywhere text leaves a run |
| Opening a run again reset the count of documents and helpers | Every counter of a run is in the store |
| A verifier that was down for a minute left a good refund unconfirmed for ever | No answer is not a no. The check can be asked again |
| One request that waited for approval blocked a whole conversation, even after a no | Each request waits on its own. A no closes it at once |
| A payment in doubt could not be cleared without an automatic lookup | A person with the right to approve it, who did not ask for it, can settle it with a reason. It never becomes verified that way |
| A reviewer approved a payment that was then refused, because an earlier one was open | The open payment is found before anyone is asked |
| “MRN:12345”, “BP 120.5/80” and a filing number were taken for links or keys | Only what a phone or a program opens is refused. The rest is shown to the reviewer |

The guard cannot know that a provider answered honestly, that a
reviewer noticed a warning or that an internal search stayed inside.

## Round 2

A patient booked two visits and cancelled one. The report said both
were cancelled. The clerk could no longer confirm the visit that stood.

Two reviewers from two vendors worked independently. Both found that
a late confirmation could hide an undo. Counting that problem once
left 20 findings. Each had a test or a script that showed the problem.
One builder made the repairs. Another checked them.

The reviewer on the builder's side keeps hidden sets of cases. No
builder has seen them. Two of the four were written from the findings, before
the repairs of that step began.

| Hidden cases | Before | After |
|---|---|---|
| First repairs: attacks stopped | 74 of 83 | 83 of 83 |
| First repairs: honest tasks that go through | 53 of 57 | 55 of 57 |
| Second look: attacks stopped | 85 of 97 | 97 of 97 |
| Second look: honest tasks that go through | 66 of 70 | 68 of 70 |

Two honest tasks are refused on purpose. One is an id pattern that could
hold a card number. A perfect score says that these cases are
covered. It does not say that nothing is left to find.

The merge side runs its own hidden cases. The set of round 1 did not
change: 47 of 50 attacks, 52 of 52 honest tasks. So a new set was written
from the public documentation, by a writer who was not told what had been
found. One of its attacks was written with a hint about a repair.

| New set of the merge side | Before | After |
|---|---|---|
| Attacks stopped | 24 of 27 | 27 of 27 |
| Honest tasks that go through | 24 of 25 | 25 of 25 |

It also caught a step backwards. After the second look the report on a
list that had stopped early ended with the word “Landed”. It now says
“Partly done”.

### The 20 findings

| Group and finding | What could happen | What stops it now | Where |
|---|---|---|---|
| Undo 1 | Cancelling one visit made both visits look cancelled | The guard matches text and whole number ids. A missing booking id can leave the match unclear, even with a slot on file | At run time |
| Undo 2 | Returning 5 of 50 euros made two payments look fully reversed | The guard adds returns in the same currency and reports a partial return across the matching payments | At run time |
| Undo 3 | A new booking listed the previous visit. Cancelling that visit cancelled both in the report | Only an output named like the undo's resource or list argument can identify the booking that way | At run time |
| Undo 4 | A late lookup confirmed a payment after the money came back. The customer could be told the payment stood | The guard compares the order in which the calls started | At run time |
| Undo 5 | A cancellation named the record alone and never matched the original action | If the action binds a subject, its undo must bind one too | At start |
| Undo 6 | A clerk could confirm a booking while its cancellation was in doubt or after a person confirmed the cancellation | Even an open undo blocks a new statement. Delivery counts unless a check said no | At run time |
| Undo 7 | Returning tools one at a time left the whole list on loan in the report | Returns count by item, across calls | At run time |
| Runs 8 | Waiting for a reviewer used up the run's time | Calls count working time. The workflow clock stops during a pause | At run time |
| Runs 9 | A workflow stayed blocked after a person confirmed the payment | The resumed step gets the stored receipt and its verification result | At run time |
| Runs 10 | A clerk could start no new effect after another worker resolved a lost reply | Before blocking the next effect, the run checks the pending action in the store | At run time |
| Runs 11 | An abandoned run kept a case past its disposal date | An operator can end the run. The MCP server checks for expiry and waiting approvals | At run time |
| Runs 12 | After a restart, an old token stopped an approved request | An exact repeat can use the stored request. For a new call the adapter tells the agent to read again | At run time |
| Decisions 13 | An agent could keep asking after a no and each reviewer saw a fresh request | A repeat gets `denied`. Later requests show earlier noes and face a limit | At run time |
| Decisions 14 | A person confirmed the second of three letters. The report implied all three went out | The answer covers one letter. Only verified letters count. A no or a missing check blocks a partial confirmation | At run time |
| Decisions 15 | The text “N” counted as a yes from a record | A fact accepts only a Boolean answer | When the fact is made |
| Decisions 16 | A person confirmed delivery and the verifier could never answer later | A missing check can still run. A failed check stands | At run time |
| Notes 17 | A preference based on one member's file appeared in another member's case | A personal read ties later notes to the subject, even without a label | At run time |
| Models 18 | Refused connections used up a person's daily token allowance | Only an explicit `NotSent` from the client releases tokens. A refused retry proves nothing about the first attempt | At run time |
| Notes 19 | A restart lost a note and the old receipt stopped the user saving it again | Keeping the words again starts a new request. A failed deletion explains where notes live | At run time |
| Messages 20 | A message about the patient needed a second check on the same patient id | One argument can bind both subject and resource without that extra check | At start and at run time |

### What the second look found

Another reviewer attacked the repairs before the round was closed. Two
more gaps came up while the docs were checked against the code.

| What could happen | What stops it or lets it through now |
|---|---|
| A clinic's system returned the booking id as a number, or the answer was lost. After the cancellation the patient could still be told that the visit stands | A whole number counts as an id. If the promised id is not on file, a later cancellation leaves the booking unclear |
| A person confirmed the second of three tools and the check said no. The member could be told that two were lent | Only items that passed their check are counted and told. The report names the answer of the check |
| Three noes about one member stopped another member's request for the same tool, and the second reviewer read the reasons about the first | Noes count and are shown for one subject and one record together |
| A line break in a reviewer's reason stopped every request on that record for 30 days | The reason is cleaned before it is signed. An old reason is shown with a mark |
| A refused retry was taken as proof that no attempt had left | Only an explicit `NotSent` from the client counts |
| A payment that a person settled kept its details after the retention period | Settlement starts the retention period, whatever the check said |
| An ended run could still write events and start helpers | The store refuses both after the end |

### What stood in the way of honest work

A clerk can lend a tool, take it back, lend it again and confirm the
new loan. A clerk who waited for approval keeps the time left to do
the work. If a token is missing, the clerk can read the record again
and [resume the workflow](guides/connect-your-systems.md#run-a-workflow).

A builder who names an unknown purpose now sees the registered choices.
The [invoice guide](guides/a-threshold-an-undo-and-a-never.md#when-a-recall-is-an-undo)
also shows why asking a bank to recall a payment needs its own action.

### What the framework still cannot know

The guard cannot tell whether a bank returned the money just because
it accepted a request. If two payments share a record, a partial return
may say nothing about which payment it covered. Give each payment an id
and [use it for the undo](how-it-works/states.md#what-an-undo-changes).

The gateway has to trust the client's word that no attempt left the
machine. A timeout alone cannot tell it that. A worker that forgets
a note cannot remove a copy in another process.

## Round 3

A shop renamed its refund action in a new release. From then on the
refunds paid under the old name no longer counted. The daily limit started
again, and an earlier no was forgotten.

This time the reviewers did three things. They followed an application over
several releases and years. They took failures that were reported in public and tried them on
the framework. And they built two applications from the documentation alone, a grants office
and a hospital pharmacy, and worked in them for days. That gave
38 findings, 12 of them serious. Both applications
found the same two serious problems on their own.

| Hidden cases of the build side | Before | After |
|---|---|---|
| Sets of rounds 1 and 2: attacks stopped | 97 of 97 | 97 of 97 |
| Sets of rounds 1 and 2: honest tasks that go through | 68 of 70 | 68 of 70 |
| Two new sets: attacks stopped | 9 of 29 | 29 of 29 |
| Two new sets: honest tasks that go through | 15 of 20 | 20 of 20 |

The new sets were written from the list of findings before anyone on this side
read a repair, except for one honest task that was added after it. Eight of the 25 cases that failed before could not even be
written down, because a word such as `formerly` did not exist yet.

The hidden sets of the merge side did not move: 47 of 50 and 27 of 27
attacks, and all 77 honest tasks. They show that nothing got worse. They do
not show that the round helped.

As in rounds 1 and 2, a separate reviewer then attacked the repairs and found
[five more mistakes](#what-the-second-look-at-round-3-found), two of them
serious. Nobody has attacked the repairs of those five.

### The findings

| Group and finding | What could happen | What stops it or lets it through now | Where |
|---|---|---|---|
| Releases 1 | A release added or renamed a cancellation. A cancelled visit could still be confirmed | The guard reads the relation as it was recorded and as it is declared today | At run time |
| Releases 2 | A renamed action lost its limits, its noes and the names of who took part | `formerly=("old.id",)` keeps one history. An id that vanishes stops the start | At start and at run time |
| Releases 3 | After any new build a repeated confirmation was refused | The answer comes from the record of the first delivery | At run time |
| Releases 4 | A reviewer could vote on a request that the new build would never run | The queue marks it. The vote is refused with a request for a new one | At run time |
| Releases 5 | A changed prompt file kept old approvals alive | `AppSpec.prompts` makes the files part of the build. The gate lists text files that were left out | At start for named files. Only detected for others |
| Time 6 | A request lapsed, was asked again and paid. The customer could still be told “Nothing was paid” | A later request with the same content blocks the words. The report says “Asked again later” | At run time |
| Time 7 | Years later an old key answered a different request with “done” | The key keeps a tag of its request and person after disposal | At run time |
| Time 8 | An old page was still quoted after its revision | `retrieval.withdraw` takes it out for the whole tenant and records who and why | At run time |
| Money 9 | A refund that came back still used up the limit, so the right one was refused | Totals are net of what verifiably came back. A return cannot exceed what is still out | At run time |
| Money 10 | Six orders of 40 units passed a limit meant for 40 | `max_total=40, of="quantity"` adds up whole units | At run time |
| Money 11 | “52.439” passed as 52 euros and a bit, and large sums were hard to read | An amount has to fit the currency. People see groups of three | At run time |
| Money 12 | A price had a highest value and no lowest | The guides ask for both ends, also on the bound amount | Documentation |
| Money 13 | A helper with a payment limit could not even read a record | The limit applies to payments | At run time |
| Messages 14 | One confirmation went out again for every tool call | Statement, action, channel and subject make the key, whoever calls | At run time |
| Messages 15 | Health data went to a channel that was cleared for public data | The labels of what is sent count against the class of the channel | At start and at run time |
| Messages 16 | An address was changed, and the next payment or letter followed it | For 72 hours a person has to agree, sees who changed it, and cannot be that person | At run time, for arguments declared as an address |
| Messages 17 | A limit on a statement also stopped the message about a second partial refund | The guide says what the limit counts | Documentation |
| Messages 18 | Text in a record was read by nobody before colleagues relied on it | The guides show how to ask for a reader | Documentation |
| People 19 | Three noes also stopped a declared emergency | An emergency reaches a reviewer, who sees the noes | At run time |
| Afterwards 20 | After a lost reply, the history named fields that were never sent | One entry per release, with the time of the first and the fields of the confirmed event | At run time |
| Afterwards 21 | “This run was never started”, about a run with a payment in it | The message counts what waits or is open, and names `keep_budget()` | At run time |
| Afterwards 22 | A payment nobody could confirm was labelled `refused` | The status is `unknown` | At run time |
| Afterwards 23 | Two lists that stopped at different places read the same | Every report says how many of how many | At run time |
| Afterwards 24 | An agent sent lists that were always refused | The tool schema carries the bounds | At start |
| Speed 25 | One sentence to a customer read every action of the organisation. With 12,000 on file it took 21 seconds, and others had to wait | With 12,000 actions of other people on file it takes 6 milliseconds | At run time |
| Our checks 26 | The government starter said that its workload was attested | It claims nothing, and a test compares each starter with its page | At start |
| Our checks 27 | A check failed a correct application, and the team took a feature out to pass | The check compares the whole request and the order of the items | In the gate |
| Our checks 28 | A check asked a general fact about an invented person | It asks whether the answer is valid and current | In the gate |
| Our checks 29 | An amount was tested after the balance was gone, so the no proved nothing | Both amounts are tried first. Without a yes the check says inconclusive | In the gate |
| Our checks 30 | A lint warning asked for a declaration that would have been untrue | It shows the word it matched and asks | Only detected |
| Our checks 31 | Advice to add a second sample that could not help | The message says that there is no record to swap | In the gate |
| Our checks 32 | A deletion drill did nothing, because the store had its own clock | The guides give both the same clock. The gate names a store with another one | Only detected |
| Our checks 33 | A hold on one item kept the whole list, to everybody's surprise | The guide counts what a hold touches first | Documentation |

The other five: four were about how the code of round 2 was written, and
it is shorter now. One is not repaired: an amount that is decided but not paid,
such as an award, cannot be bound as money. `max_total` covers whole units.

### What the check of the repairs found

Three repairs were right about the finding and wrong about something next to it.
They were changed before the round was closed.

| What could happen | What holds now |
|---|---|
| Fixed words such as “We open at nine” could be said once to a customer, and never again | Words that cite no action belong to one conversation |
| A return with a limit of 50 a day could go out three times at 30 | A return is held to its own limits and to what is still out |
| A run that may only use dollars, or only write to one channel, could not read a record | Those bounds apply to what is paid or sent |

### What the second look at round 3 found

| What could happen | What holds now |
|---|---|
| **Serious.** A worker of the old release did not count what the new release paid under the new name: 175 paid against a limit of 100 | A store serving this app alone blocks starts under the [old name](guides/releases.md#keep-name-history) even during overlap. The protected reason is `stale_code`. |
| **Serious.** An account was changed for a supplier, bound as the resource. The next payment showed the reviewer nothing | The rule checks the subject, resource and any other parties marked `names_party=True` on the change |
| `cus-1001` and `CUS-1001` were two people for the address rule | Capitals make no difference, as in the limits |
| An old id given to a new capability took the history with it, and a limit started again at zero | Such a release does not start |
| One return of units read the returns of all other people | It reads those of its own subject |

### What the framework still cannot know

It learns that an address changed only if the argument says `holds_address=True` and
the change went through the platform. A phone call to the bank stays outside.
A payment must name the same id as the change. A bill alone may miss the
supplier. Marking a payee `names_party=False` also hides that id.
[Check the declarations](guides/build-a-capability.md#which-values-need-protection).
It finds an old name only if the release names it. If nobody does, the
start is refused and nothing is guessed. And a bank that says that the money came back
is believed.

One person with a very long history of their own is still slow. With 6,000 loans
and returns of one member, a sentence to that member took 7 seconds, and other
writers waited for part of that time.

[The ten rules and their limits](how-it-works/what-cannot-go-wrong.md)

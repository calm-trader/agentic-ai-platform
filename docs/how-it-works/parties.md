# Who can approve after an address change?

For builders and auditors. Whose address change requires an independent reviewer?

![The address list names S-7001 and the refund names s-07001. The guard matches them and refuses the vote of the reviewer who approved the change.](../charts/party-match.svg)

A supplier's address changes. Soon afterwards a refund for a
different member names the same supplier. The reviewer who approved the
change cannot approve the refund. Another authorised reviewer can.

In the [worked case](../../tests/test_named_parties.py), a refund for
S-7003 misses that warning. If the payment carries only a bill id, the
guard may miss the supplier too. Check ownership in the accounts system.

## Read the comparison

A **party** is a person or organisation an action names. A change
adds names to the store. A payment compares names with that history.
A vote decides whether work may proceed. Settlement records a person's
finding about whether a delivery in doubt actually happened.

| Value | Indexed on a change | Checked on a payment | Can exclude a voter | Can exclude a person settling |
|---|---|---|---|---|
| Subject or resource | Yes | Yes | Yes | Yes |
| Supplier marked `True` | Yes | Yes | Yes | Yes |
| Branch marked `False` | No | No | No | No |
| Menu choice with no declaration | No | Yes | Yes | Yes |
| Fixed destination alone | No | No | Yes | No |
| Unmarked menu field listed in `decider_arguments` | No | Yes | No | No |

This assumes each value occurs only there and the usual restrictions on
named reviewers apply. A bound destination follows its argument.

The [guard](../../src/causeway/gateway/transaction_guard.py) checks
every action that touches money. It also checks actions with a
destination when the request or earlier reads carry labels for
protected data.
For a [statement](../guides/say-something-to-a-customer.md)
the guard uses only the labels on its slots, the values inserted into
the text. A plain opening-hours reply
after a sensitive read does not trigger this warning.

## Name the parties at registration

Bind the owner as the subject of the address write and each undo.
Mark the field that stores an address or account with
`holds_address=True`. A direct write counts when the request includes
such a field. Bind the resource separately if the action also names a
record. Either id can match either role on the next action.

Use `ArgumentSpec.names_party` to describe the other values.

- Set `True` for an extra supplier id. This can include a destination,
  a choice from a menu or each entry in a list.
- Set `False` for a branch code, quantity or note that never identifies a
  party. A mistaken `False` can hide a supplier. A mistaken `True` can
  delay an unrelated payment.
- Omit it on a menu choice and the change adds no party for that
  choice. A payment still checks it. So do decisions unless an
  exception applies.

On address writes and their undo actions declared by this build, the
[registry](../../src/causeway/registry/capability.py) requires an answer
for strings, whole numbers and string lists without choices. This includes
free text and ids checked by a fact. Bound subjects and resources always
count and cannot say `False`. The address field itself needs no declaration.
Decimals and booleans cannot say `True`.

[The comparison](../../src/causeway/contracts/action.py) takes a whole
string or integer, including each list entry. A note equal to a reviewer
id can match. Mentioning it inside a sentence cannot. See the [fixed channel and supplier tests](../../tests/test_named_parties.py).

## Match for caution, check ownership exactly

Within a tenant, `party_key` groups spellings such as `M-01001` and
`m-1001` for warnings and [totals](../guides/build-a-capability.md#which-payments-share-a-total).
The key for signed-in people, `person_key`, folds case but keeps leading
zeros. A reviewer can match a named party by either comparison.

A grant or reply requires an [exact subject](../../src/causeway/contracts/identity.py).
Check the tenant, record type and actual owner again in the operation
that changes the record, including on an undo. A shared total gives
nobody access to another record. See the
[identity tests](../../tests/test_party_delivery.py).

## Check the time at the start

![A reviewer approves a payment after seeing a possible restoration. Another list item starts. The store blocks the payment because the packet missed that start.](../charts/address-window.svg)

The [store](../../src/causeway/stores/_sql.py) looks back **less than
<!-- fact:address.hours -->72<!-- /fact --> hours** from the check. At exactly that age the start drops out.
An action still running, in doubt, unverified, partly done or successful
can count. A proposal alone cannot. A finding that nothing ran removes
that start from consideration.

For a list, the store saves all declared parties at the first start.
It uses the later of that time and the last item start, even if that
item failed and only earlier items landed. The packet shows the age of
the attempt when the guard prepared it. That age does not update on screen. An incomplete list, a possible restoration or an unverified
change gets a warning that the address **may** have changed.
[Boundary cases](../../tests/test_returns.py) include a long pause
between items.

## Read the packet before voting

A `no_person` waiver can normally remove the built-in vote requirement.
A matching address change still requires review. Check the
address against an independent record. The requester and approvers of
the change cannot approve the payment, even if the change itself moved
money. The payment requester cannot approve it either.

Normally a named party cannot decide. If a field names the intended
reviewer, list the field in `decider_arguments` on the approval
requirement. The registry rejects a subject, resource, destination
or field checked by `resolves` there. Other occurrences of the same
id still count. The exception applies to votes and settlement, and
leaves the payment comparison intact.
`named_may_decide=True` lifts the named-party check more broadly.
Neither exception removes the [conflict or authority checks](../../src/causeway/human/decisions.py).

When recording the payment start, the store looks again under the
transaction lock. Every current warning must be covered by the packet.
A new matching change or a later start on a listed change can make
the decision stale. The store compares both the item start count and the
time, so it can spot two starts at the same time. Seek a fresh approval.
The store also checks the voters against
the people behind each change. [Tests cover both an old packet and a fresh vote](../../tests/test_address_votes.py).

## Keep the history across releases

An undo may restore an earlier address, even if the original request
omitted its optional address. Each start has its own clock. Reversing
a change leaves its warning in place.

The store and registry follow [old and current undo links](../../src/causeway/contracts/store.py),
including an undo of an undo. A later build can identify an earlier
start as a possible restoration. The proposal digest covers the [original party declarations](../../src/causeway/contracts/action.py). Changing them today cannot add a supplier that was
left out then. [Disposal](../guides/disposal.md) can leave keyed
references for matching.

[All pages](../index.md) · [Check an approval against a build](approvals.md)

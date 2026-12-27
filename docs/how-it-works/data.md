# Level 4: protected data

![A case number is swapped for a token before the agent sees it. The agent uses the token. The guard puts the value back, checks whether it may go there, and only then hands it to the target system and the reviewer.](../charts/l4-data.svg)

Two checks matter. A label follows a value. A mark follows what a run saw in clear, even if the
agent says it in different words.

## Labels come from the source

Give each output a profile label or explicitly choose `OPEN`. Use the source to decide. An appointment
in a chart may look like any other date. A detector cannot tell whose appointment it is.

Only declared outputs can reach the caller. A `fields` request and policy can each narrow the set.
Without a selection, expect every permitted field. Leaving a protected field out of the request
does not make a personal read anonymous.

A read that binds a subject must return the subject from the record. A multi-tenant app must also
return its tenant on reads. A mismatch or a missing required value releases nothing. Copying these
ids from the request would defeat the check.

## The agent works with tokens

In the [sample clinic](../../apps/patient_access/app.py) a physician asks for a chart summary.
The agent sees a token for the appointment. It cannot invent another token for the portal message.

```python run
from apps.patient_access.app import PHYSICIAN, WORKLOAD, build
from causeway.errors import PolicyDenied
from causeway.sdk import Platform

clinic = Platform.build(build())
run = clinic.begin(
    principal=PHYSICIAN, workload=WORKLOAD, purpose="treatment", subject="PT-1001",
    capabilities=frozenset({"chart.read_summary", "patient.send_portal_message"}),
)
chart = run.act("chart.read_summary", {"patient_id": "PT-1001"})
print("the agent sees:", chart.output["next_appointment"])

# A token the model made up means nothing.
made_up = {
    "patient_id": "PT-1001",
    "channel": "patient-portal",
    "body": "See you on [PHI:aaaaaaaaaa].",
}
try:
    run.act("patient.send_portal_message", made_up, key="message-1")
except PolicyDenied as refusal:
    print("made-up token:", refusal)
```

```text output
the agent sees: [PHI:jmfpakcooa]
made-up token: invalid_request
```

Equal values can have equal tokens within a run. A token from another run is refused. For some
labels even a token would reveal too much. The agent sees `[withheld]` instead.

The guard restores values before checking arguments, facts and limits. A reviewer sees the actual
values. Ending the run drops its tokens. See [how a repeat works after a restart](../decisions/0015-tokens-and-a-mark-on-the-run.md#what-it-costs).

## If a model may see the value

A model card can clear a model for particular labels. When the profile requires
`redact_protected_fields`, even a cleared model gets tokens for those fields
or sees `[withheld]`. The general profile does this for `personal`.

The store records what the run saw in clear
before releasing the result. A value that stayed a token adds no clear label. It can still
restrict [which runs can recall a note](#memory-and-retrieval).

The guard, memory writer and model gateway combine the run's mark with marks from the
last 24 hours for the same tenant and principal. The subjects must match, or either run can have
`NOBODY`. Starting another run before the first read does not avoid the check.

| Check before sending | What must fit |
|---|---|
| Argument | The argument accepts the labels it carries. Values that cannot be stored are refused |
| Capability | It accepts each carried label and the labels the run saw. Two labels in one class remain separate |
| Destination | Its class covers the run, the labels seen in clear, the argument labels and the capability's declared labels. A set of names alone means `PUBLIC` for each |
| Compiled statement | The channel must cover the declared slots. The run's own mark does not restrict the fixed words |

At startup each destination must be able to carry `Capability.labels`.
For a message that sometimes contains protected data, use
`accepts_labels` on its body. The guard checks the chosen channel
before asking a person. A token in a letter counts even if the model
never saw its value.

For example, a clerk who has read a regulated document cannot send an ordinary message to a public
destination about the same case. A [statement](3-one-action.md#words-to-a-person) about a verified
request can still go out on a permitted channel.

Search words sent outside face the same checks, even on a read.
`destinations=INSIDE` declares that text stays in your organisation.
It supplies no external destination. Only the handler can keep that promise.

Rules can also deny a write with text because of labels the run saw. The mark does not check
every field in your database. Write a rule for any record that must never receive those words.

## Patterns and links

Detectors scan even `OPEN` outputs. They recognise some numbers, addresses and credential shapes,
including bearer tokens, private key headers, signed token shapes and some
secrets written as a key name and a value. In arguments, number detectors
scan prose. The credential detector also scans ids. A 16-digit order id can
look like a card. Digits alone need a binding or a `resolves` fact. For other patterns
registration tries samples, but a different number or an
unfamiliar key can pass. A detector cannot replace a label.

The guard rejects a detected link in prose unless its host is in the argument's
`links`. A link without a usable host fails too. This includes image links
in markup. The agent's note may contain no detected link.

The [detector](../../src/causeway/protect/detect.py) recognises `//` followed
by a non-space, sites with paths, some look-alike punctuation and schemes
such as `tel:` and `mailto:`. A colon alone does not make a link.
`MRN:12345` and `Priority:high` both pass this check. The packet flags
`Priority:high` and bare sites such as clinic.example as possible links.

Text for a person, agent notes and previews reject hidden formatting,
including direction marks, blank fillers, ignorable characters and controls other
than tab and newline. Joiners can appear within words in scripts that use them
and in emoji. Variation selectors can follow Han characters, Mongolian letters
or emoji where appropriate. The packet shows allowed joiners and their positions.

What comes in is cleaned too. A tool answer or a page can hide an instruction
in characters that nobody sees. The guard takes them out before the model reads the
text and counts them in the protected record. A control character leaves a space. Ingestion drops soft hyphens and similar
marks and refuses a page with any other hidden character. If a field must
keep every character, such as a signed text, compare it inside the handler.

`external_ref` on a receipt is masked when it holds a labelled value or a pattern.
The store keeps the real one for undos, lookups and a verifier that asks later.

## If the agent guesses

A match against a value the agent never saw in clear does not by itself trigger a visible refusal.
The protected record can still show it. `hidden_values_written` counts these matches by person and
subject.

A lookup whose answer depends on the guess can reveal it. Matching also misses a paraphrase.
See the [limits of this check](../threat-model.md#guessing-a-hidden-value) and
[why the guard treats guesses this way](../decisions/0016-a-guess-is-not-confirmed.md).

## Memory and retrieval

Give each `Chunk` a tenant. Reserve `SHARED` for unlabelled reference material with no subject or
resource. Retrieval filters by tenant, rights, purpose, subject, resource and data access before
searching. A document read in clear marks the run. The judge also needs clearance for what the
run can show it.

Two pages with the same citation visible to one tenant are refused on ingestion,
including a shared page and a local one. For app knowledge this happens at build time.
[Withdraw an old page](../guides/say-something-to-a-customer.md#a-quotation)
to stop retrieval and quotation in your tenant.

A task note lasts for the run. A user preference or case note goes through `memory.keep`. The
application must own the memory domain, allow the action and supply a fact or a person.
`memory.forget` is a separate action. Both names belong to the framework.

A note carries the combined labels and class, including recent reads in other runs. A reader takes on those marks too.
A lasting note can outlive its run in the same process. See [which notes stay with the subject
and what happens on restart](../guides/connect-your-systems.md#the-store).

[Who can read the evidence](evidence.md#reading-it) · [Back to one action](3-one-action.md)

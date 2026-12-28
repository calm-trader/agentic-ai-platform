# Knowledge and memory

For builders and auditors. What may this run find or remember?

![Other tenants and withdrawals drop out first. Only permitted pages reach the matcher. An optional count of hidden local pages stays independent of the query.](../charts/search-access.svg)

A desk looks up visiting hours. A staff handbook and a restricted rota both mention
visits. Scoring both documents and hiding the rota later could reveal its contents
through the results. Causeway decides which pages the run may see **before** it
compares any words. Notes have a separate check. They can cross runs on the
same platform instance only if their owner and visibility rules allow it.

The built-in search works over pages in memory. It supplies neither a production index
nor a shared cache.

## Give each page a source

A [`Chunk`](../../src/causeway/knowledge/retrieval.py) is one searchable piece of text.
Supply the tenant (the organisation), source id and version, page id, owner,
classification and update time. The class sets the sensitivity level.
A [label](data.md) describes the kind of protected data.
The citation combines the source id, version and page id. Change the version when the
material changes. Readers need to know which wording supported a decision.

`Platform.build` loads `AppSpec.knowledge`. A trusted loader can also use
`platform.retrieval.ingest`. Two pages with the same citation visible to one tenant
conflict, including a shared and a local copy. Disjoint tenants can reuse a citation.

Reserve `SHARED` for unlabelled reference material without a subject or resource.
Shared pages can still require rights. A labelled page needs a subject or resource
and permitted purposes. Ingestion raises a low classification to the label's minimum.
It normalises line breaks, removes common invisible paste marks and refuses remaining
forbidden formatting. The loader still has to verify the source and assign honest labels.

## Search as the intended reader

Try both searches in a fresh clinic. The reader has one entitlement,
the right to use desk materials.
The rota requires that entitlement and another one.

```python run
from dataclasses import replace
from apps.patient_access.app import COORDINATOR, WORKLOAD, build
from causeway.contracts.identity import DataClass
from causeway.errors import PolicyDenied
from causeway.knowledge import Chunk, MemoryScope, SHARED
from causeway.sdk import Platform

reader = replace(COORDINATOR, entitlements=frozenset({"desk"}))
with Platform.build(build()) as clinic:
    guide = Chunk(
        "hours", "Visiting hours are posted at reception.", "handbook", "1",
        "desk", DataClass.INTERNAL, clinic.clock(), tenant=SHARED,
        entitlements=frozenset({"desk"}),
    )
    rota = replace(
        guide, id="rota", text="Visiting cover changes at noon.", tenant=reader.tenant,
        entitlements=frozenset({"desk", "staffing"}),
    )
    clinic.retrieval.ingest(guide)
    clinic.retrieval.ingest(rota)
    run = clinic.begin(
        principal=reader, workload=WORKLOAD, purpose="treatment", subject="PT-1001",
        capabilities=frozenset({"chart.read_summary"}),
    )
    for query in ("visiting", "cover"):
        result = run.retrieve(query)
        print(query, result.citations, "withheld", result.withheld)
    note = run.remember("next", "Check with reception")
    print("Task note class", note.data_class.value)
    try:
        run.recall("next", scope=MemoryScope.CASE, case_id="rota")
    except PolicyDenied as error:
        print("Case note", error.reason_code)
```

```text output
visiting ('handbook@1#hours',) withheld 1
cover () withheld 1
Task note class internal
Case note case_not_in_scope
```

The reader can find the handbook. The case lookup fails because the
run has no access to that case. The word “cover” occurs only in the rota, which
never reaches the matcher. The optional `withheld` count covers inaccessible local
pages regardless of the query. It excludes other tenants, shared pages, withdrawals
and labels whose fallback hides their existence. A gateway built with
`report_withheld=False` gives `None`. The [platform](../../src/causeway/sdk/platform.py)
uses the default count. See [the retrieval tests](../../tests/test_retrieval_gateway.py).

## Why a page might be missing

[`run.retrieve`](../../src/causeway/sdk/run.py) checks the global and tenant stops.
The [access code](../../src/causeway/knowledge/access.py) checks when the
run's [delegation](delegation.md), its signed authority, is valid.
For local and shared pages still in use, every applicable condition must hold.

- The principal (the requester) has **all** required entitlements. A listed purpose must cover the
  run's purpose, including an allowed narrower purpose.
- A named subject must match. A named resource, such as a case, must appear in the
  run's resources. A run restricted to resources can still read unlabelled reference
  material without a subject. It cannot use a personal page missing its resource.
- Explicit class constraints must include the page's class. Without them the ceiling
  is confidential for unlabelled pages and regulated for labelled ones. A configured
  agent model must also allow the class. Internal clearance covers public pages.
- A labelled page needs its label in `allowed_labels`. Asking for a label the agent
  cannot see in clear refuses the whole query. Without an agent card there are no
  cleared labels. Use a [capability returning tokens](data.md) for protected fields.

The matcher drops words of three characters or fewer, then counts distinct terms
that occur anywhere in the lowercased text. Page id breaks a tie. The
gateway selects positive matches up to the limit. If those matches take
the run over its retrieval budget, `run.retrieve` raises `BudgetExhausted`.
Only a successful search can tell you there were no matches.

## Follow the citation

A successful read returns clear text. The run records clear labels and raises its
class for unlabelled pages. A subject or resource read also marks the run for later
notes. The `retrieval.performed` event gives counts and keyed page tags. Its protected
detail holds the screened query and citations. `labelled_state()` pairs the sources
with field labels for a model call. A lower-clearance model can still be refused
because the run has already read the material.

Finding a page gives no permission to publish it. [Quoting a page](../guides/say-something-to-a-customer.md#a-quotation)
requires current public review through `reviewed_until`, inclusive by UTC date.
The page must fit the purpose and have no label, subject, resource or entitlement
requirement. An expired review can leave a page searchable.

To call `platform.retrieval.withdraw`, give the exact citation, your identity
and a reason such as “The clinic changed its hours”. The caller needs a recent
multi-factor sign-in and the [platform-approver role](../../src/causeway/human/decisions.py). Workers using the same store and tag key consult the
withdrawal record for that tenant. Even for a shared page this leaves other tenants
alone. Withdrawal stops future searches and quotations here. Check existing notes
and copies separately.

## Choose who can recall a note

![Task notes belong to the run. Preferences follow a user, case notes need a named case and enterprise entries need a curator. A restart loses every scope.](../charts/note-scopes.svg)

[Memory](../../src/causeway/knowledge/memory.py) looks up a key within its tenant,
scope and owner. A task note is the default. Helpers share the run id. A preference
belongs to the signed-in principal. A different principal on the same platform instance
can recall a case note if the delegation names the case and visibility checks pass.
A missing case grant raises `PolicyDenied` even if the note is absent.

A run can read enterprise entries. `run.remember` refuses to write them.
The internal write path requires a curator name. Keep that path private and arrange the review yourself.

`run.remember` writes task notes locally. For a preference or case note, the team
must own the memory domain, allow and delegate `memory.keep` and arrange a
record-specific fact or human review. If it waits, repeat after approval.
To remove a preference or case note through a run, authorise a separate `memory.forget` action.
The [memory tests](../../tests/test_memory_plane.py) show both votes.

## What follows the reader

A note can carry labels and the highest class from the writer's reads, including
[recent reads across runs](data.md#if-a-model-may-see-the-value). The handbook raised
the class of the task note above. A subject read can bind even a harmless preference
to the current subject. A later run for another subject can then miss the note despite
having the same owner.

After the owner check, `run.recall` returns `None` for a missing, expired or hidden
entry. The delegation must cover the minimum classes of the labels and detected
patterns. The note's own class must fit too, unless it is public and a label or
pattern already sets the requirement.

The store raises the reader's class if the note's class is higher. A labelled note's value stays masked.
A detected pattern alone can leave the surrounding words readable. Treat the text
and the writer's `provenance` as untrusted. Compare `sources` with the recorded reads.

## After a restart

For notes a run writes, a shorter time to live (`ttl`) can bring expiry forward. Ending a run clears its local task notes.
A new platform instance cannot recall the old instance's notes even with the same
SQLite file. A pending first write may still complete on another worker. Access events,
read marks and action records have separate lifetimes. A `memory.keep` action can
still contain the text in its arguments after the note disappears. Limit access
to the [store](../guides/connect-your-systems.md#the-store).

[Check what a model may receive](model-budget.md) · [Read the evidence](evidence.md) ·
[All pages](../index.md)

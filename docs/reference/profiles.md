# Every field of a profile and a policy pack

[Up: all pages](../index.md) · How to write them: [a policy
pack](../guides/write-a-policy-pack.md), [your own
profile](../guides/write-a-policy-pack.md#make-your-own-profile)

The names, defaults and allowed values are read from the code that loads the files:
[`profiles`](../../src/causeway/profiles/__init__.py) and [`pack.py`](../../src/causeway/policy/pack.py). An
unknown field is an error. So is an empty list, unless the table says "may be empty". A **name** starts with
a letter or a digit, and goes on with letters, digits and `_ . : / -`.

A profile is a folder with three files.

## profile.json

<!-- fact:fields.profile -->

| Field | Default | Allowed | What it does |
| --- | --- | --- | --- |
| `id` | needed | a name | Its name. A packaged profile has the name of its folder |
| `labels` | needed | a list of objects, below | The kinds of protected data. A label that is not here is an error |
| `detectors` | none | an object from detector to label | Which label a pattern found in text belongs to |
| `purposes` | needed | a list of objects, below | Why somebody may use data or act. A run names one |
| `general_facts` | none | a list of names, may be empty | Facts that are not about one record. They never allow a change alone |
| `title` | needed | text | What people call it |
| `version` | needed | a name | Yours to raise. It is on record with each decision's rules |
| `effective_from` | needed | a date | The day it starts to apply. Nothing checks it |
| `retention` | needed | a list of objects, below | How long each class of record is kept |
| `default_retention` | needed | a name | The class for a record that no rule classified. One of `retention` |
| `requirements` | needed | an object, below | What must be there before `production` starts |
| `impact_classes` | needed | a list of names | The words a `UseCase` may use for its impact |
| `run_limits` | none | an object from name to a whole number from 1 | The most a run may use, such as `max_model_calls` and `max_model_tokens`. A run gets this when its caller asks for nothing, and never more |
| `notes` | none | a list of text, may be empty | For the reader. Decides nothing |

<!-- /fact -->

### A label

<!-- fact:fields.label -->

| Field | Default | Allowed | What it does |
| --- | --- | --- | --- |
| `id` | needed | a name | What capabilities, rules and models call it |
| `title` | needed | text | What it is, in words |
| `min_class` | needed | `public`, `internal`, `confidential`, `restricted`, `regulated` | How sensitive it is at least. Delegations and models can be bounded by it |
| `fallback` | `token` | `token`, `withhold` | What a model without clearance sees: a token it can pass on, or `[withheld]` |
| `storable` | `true` | `true` or `false` | `false` refuses the value everywhere and keeps it nowhere |
| `obligations` | none | a list of [obligations](#obligations), may be empty | Added to every action that touches the label |
| `marking` | none | text | The banner for documents with this data. Your code prints it, nothing checks |
| `source` | none | text | The control behind it. An `id` in `controls.json` |

<!-- /fact -->

`detectors` may use these names:

<!-- fact:detectors.list -->`ssn`, `pan`, `aba_routing`, `email`, `us_phone`, `card_code`, `credential`, `link`<!-- /fact -->

If a detector finds something, and neither this map nor a label of the same name says what it is, the value
counts as protected and is accepted nowhere.

### A purpose

<!-- fact:fields.purpose -->

| Field | Default | Allowed | What it does |
| --- | --- | --- | --- |
| `id` | needed | a name | What a run and a rule call it |
| `title` | needed | text | What it is, in words |
| `parent` | none | a name | A wider purpose, which must be in the list. A deny for it covers this one too |
| `basis` | none | text | The legal or other basis. For the reader |

<!-- /fact -->

### Purposes supplied with each profile

Choose a purpose from the app's profile when starting a run. Use the
same spelling in the policy. A child purpose narrows a wider one. A
listed purpose does not by itself give anyone permission to read.

<!-- fact:purposes.table -->

| Profile | Write this purpose | Meaning | Under |
| --- | --- | --- | --- |
| financial | `customer_servicing` | Serve an existing customer |  |
| financial | `dispute_resolution` | Handle a disputed transaction | customer_servicing |
| financial | `client_communication` | Write to a customer | customer_servicing |
| financial | `payment_operations` | Run customer payments |  |
| financial | `payee_maintenance` | Set up or change a payee | payment_operations |
| financial | `payment_release` | Release a payment | payment_operations |
| financial | `investment_research` | Use published research |  |
| financial | `deal_execution` | Work inside one deal team |  |
| financial | `credit_decision` | Decide on credit |  |
| financial | `fraud_prevention` | Screen for fraud |  |
| financial | `financial_crime` | Work of the financial crime team |  |
| financial | `marketing` | Promote products |  |
| financial | `audit_and_exam` | Internal audit or a regulator's examination |  |
| general | `customer_service` | Help a customer who asked |  |
| general | `internal_operations` | Run the organisation's own processes |  |
| general | `research` | Find and summarise information |  |
| general | `software_delivery` | Build and run software |  |
| general | `model_governance` | Oversee machine learning models |  |
| general | `model_review` | Review a proposed model change | model_governance |
| general | `model_promotion` | Put a validated model into production | model_governance |
| government | `benefits_administration` | Run a benefits program |  |
| government | `eligibility_determination` | Decide an application or a change to a benefit | benefits_administration |
| government | `continuing_review` | Check again whether an active case still qualifies | benefits_administration |
| government | `claimant_service` | Answer a person about their own case | benefits_administration |
| government | `appeal_review` | A person reviews a decision that was appealed | benefits_administration |
| government | `computer_matching` | Compare records under a written matching agreement |  |
| government | `program_integrity` | Look for improper payments and fraud |  |
| government | `outside_disclosure` | Give a record to a person or body outside the agency |  |
| government | `disclosure_with_consent` | Outside disclosure the person asked for or agreed to in writing | outside_disclosure |
| government | `disclosure_routine_use` | Outside disclosure under a published routine use | outside_disclosure |
| government | `disclosure_law_enforcement` | Outside disclosure on an agency head's written request | outside_disclosure |
| government | `disclosure_health_or_safety` | Outside disclosure for a compelling danger to health or safety | outside_disclosure |
| government | `disclosure_court_order` | Outside disclosure under a court order | outside_disclosure |
| government | `individual_access` | A person asks to see or correct their own record |  |
| government | `foia_processing` | Answer a Freedom of Information Act request |  |
| government | `security_monitoring` | Protect the system |  |
| healthcare | `treatment` | Treating the patient |  |
| healthcare | `treatment.care_coordination` | Coordinating a patient's care between providers | treatment |
| healthcare | `treatment.referral` | Referring a patient to another provider | treatment |
| healthcare | `payment` | Getting paid or paying for care |  |
| healthcare | `payment.claim` | Preparing or answering a claim | payment |
| healthcare | `payment.eligibility` | Checking coverage | payment |
| healthcare | `operations` | Running the organisation |  |
| healthcare | `operations.scheduling` | Booking and front desk work | operations |
| healthcare | `operations.quality` | Quality assessment and improvement | operations |
| healthcare | `individual_request` | Giving patients their own information |  |
| healthcare | `authorized_disclosure` | What a signed authorization allows, and nothing else |  |
| healthcare | `public_health` | Public health activity |  |
| healthcare | `required_by_law` | A disclosure a named law requires |  |
| healthcare | `health_oversight` | Oversight by a health agency |  |
| healthcare | `legal_process` | Court orders, subpoenas and law enforcement requests |  |
| healthcare | `research` | Research |  |
| healthcare | `marketing` | Marketing. Registered so that it can be refused by name |  |
| healthcare | `sale_of_phi` | Sale of health information. Registered so that it can be refused by name |  |
| healthcare | `model_training` | Training a model. Not a HIPAA term: refused until a person has classified it |  |

<!-- /fact -->

### A retention class

For an action, the period starts when it settles. This includes delivery confirmed
by a person even if the action stays `unverified`. Holds and open emergency reviews
still prevent [disposal](../guides/operate-and-handle-incidents.md#deleting-on-time).

<!-- fact:fields.retention -->

| Field | Default | Allowed | What it does |
| --- | --- | --- | --- |
| `id` | needed | a name | What `retention_class` and `default_retention` name |
| `title` | needed | text | What it is, in words |
| `days` | needed | a whole number from 1, or `null` | The shortest time. `null` means nobody decided, and nothing is disposed of |
| `source` | needed | text | Where the period comes from. Text, not a control id |
| `minimum` | none | text | The period as the source words it |
| `note` | none | text | For the reader |

<!-- /fact -->

### Requirements

All are needed, because one that was left out by accident would read as "not required".

<!-- fact:fields.requirements -->

| Field | Default | Allowed | What it does |
| --- | --- | --- | --- |
| `durable_store` | needed | `true` or `false` | Refuse a store in memory |
| `asymmetric_signer` | needed | `true` or `false` | Refuse a signing key that is shared |
| `validated_models` | needed | `true` or `false` | Refuse a model whose card shows no validation |
| `model_agreements` | needed | a list of names, may be empty, or an object from label to names | Agreements a model needs, or production does not start. By label: without one it gets tokens for that label |
| `model_residency` | needed | a list of names, may be empty | Where a model may run. Empty means anywhere |
| `forbid_offline_judge` | needed | `true` or `false` | Refuse the stand-in judge |

<!-- /fact -->

## controls.json

`profile` (optional, the profile's `id`), `as_of` (optional, a date) and `controls` (needed, may be empty).
A control:

<!-- fact:fields.control -->

| Field | Default | Allowed | What it does |
| --- | --- | --- | --- |
| `id` | needed | a name | What labels and rules cite in `source` |
| `source` | needed | text | The citation, as a lawyer would look it up |
| `title` | needed | text | Its short name |
| `requirement` | needed | text | What it asks, in your words |
| `status` | needed | `in_force`, `final_not_in_effect`, `proposed`, `guidance`, `industry_standard` | Whether it binds anyone today |
| `status_date` | needed | a date | The day somebody last checked that |
| `url` | needed | text | Where to read it. Must start with `https://` |
| `coverage` | needed | `enforced`, `supported`, `organisation` | Who does it. `enforced` needs a check, `organisation` may not name one |
| `you_must` | needed | text | What people still have to do. Never empty |
| `mechanism` | none | text | What the software does. Needed unless `organisation` |
| `checks` | none | a list of text, may be empty | Conformance checks or tests that show it |
| `evidence` | none | a list of text, may be empty | Which events an auditor can look at |
| `facts` | none | a list of text, may be empty | The facts this rests on. A check proves it only on an action that asks for one |

<!-- /fact -->

**Labels and guardrail rules cite controls by `id`.** If you replace the list, each `source` that names an
old id stops the profile from loading, and the error names each place. Change those `source` fields in the
same step. An empty `source` is allowed.

## guardrails.json, and a domain pack

The profile's rules are a guardrail pack. Your application's `policy.json` is a domain pack. Both have the
same fields.

<!-- fact:fields.pack -->

| Field | Default | Allowed | What it does |
| --- | --- | --- | --- |
| `kind` | needed | `guardrail`, `domain` | Who may do what with it. A profile's pack is a `guardrail` |
| `name` | needed | a name | Its name. Two versions are compared by it |
| `no_person` | none | a list of objects, below, may be empty | Waivers: this capability runs without the person it would ask, and needs a fact. Each has an owner, a reason and an end date. Domain pack only |
| `version` | needed | a name | On record with each decision |
| `description` | none | text | For the reader |
| `owns_domains` | none | a list of names | A domain pack needs it and may allow only there. A guardrail has none |
| `rules` | needed | a list of objects, below, may be empty | See the next table. May be empty |
| `hard_deny_capabilities` | none | a list of names, may be empty | Never run by an agent, whatever a rule says |
| `tier_posture` | none | an object from tier to posture, below | What each tier demands, by its number. Guardrail only |
| `thresholds` | none | an object, below | Where a signal starts to matter. Guardrail only |

<!-- /fact -->

### A rule

All conditions present must fit. A `deny` has conditions only. A `require` must demand something.

<!-- fact:fields.rule -->

| Field | Default | Allowed | What it does |
| --- | --- | --- | --- |
| `id` | needed | a name | Its name in the record and in a diff |
| `effect` | needed | `allow`, `deny`, `require` | `allow` permits, `deny` refuses and wins, `require` only adds |
| `capabilities` | none | a list of names | Matches these. An `allow` must name them |
| `principal_roles` | none | a list of names | Matches a person with any of these. A misspelled role matches nobody |
| `purposes` | none | a list of names | Matches these. `deny` and `require` cover what is under them too |
| `domains` | none | a list of names | Matches the capability's domain |
| `labels` | none | a list of names | `allow`: every label of the action is listed. Otherwise: any of them is |
| `amount_over` | none | an amount as text, such as `"500"` | Matches a larger amount. Not in an `allow` |
| `risk_tier_at_least` | none | 0 to 5 | Matches this tier and above. Not in an `allow` |
| `touches` | none | a list of `nothing`, `record`, `message`, `money`, `right`, `care`, `system` | Matches an action that touches any of these |
| `min_auth_strength` | none | `unauthenticated`, `single_factor`, `multi_factor`, `step_up`, `hardware_bound` | Demands this sign-in |
| `obligations` | none | a list of [obligations](#obligations) | Demands these |
| `facts` | none | a list of objects such as `{"name": "consent.active", "max_age_seconds": 60}` | A system must say yes, and not too long ago. No age means any age |
| `unless` | none | objects such as `{"name": "consent.active", "max_age_seconds": 60}` | One fact. A fresh yes skips only this `require` rule's facts. Ask for a person in a separate rule |
| `waivable_facts` | none | a list of names | Which of its facts a declared emergency skips |
| `permitted_fields` | none | a list of names, may be empty | The output fields that stay visible. An empty list hides all |
| `retention_class` | none | a name | How long to keep the record. One of the profile's |
| `reason_code` | none | a name | The exact reason on record. Only on a `deny` |
| `disclose_reason` | `false` | `true` or `false` | Let the caller see it. A reason can be a leak |
| `description` | none | text | Your rule, read aloud |
| `source` | none | text | The control behind it. In a profile, an `id` in `controls.json` |

<!-- /fact -->

### A tier's posture

<!-- fact:fields.posture -->

| Field | Default | Allowed | What it does |
| --- | --- | --- | --- |
| `obligations` | none | a list of [obligations](#obligations), may be empty | Demanded from every action of the tier |
| `min_auth_strength` | `single_factor` | `unauthenticated`, `single_factor`, `multi_factor`, `step_up`, `hardware_bound` | The sign-in every action of the tier needs |
| `requires_attested_workload` | `false` | `true` or `false` | The program must have proved what it is |
| `review_queue` | none | a name | For the reader. An approval goes to the queue of the capability |

<!-- /fact -->

### Thresholds

Each is above 0 and at most 1, except the last. When two packs set one, the stricter counts.

<!-- fact:fields.thresholds -->

| Field | Default | Stricter is | What it does |
| --- | --- | --- | --- |
| `injection_deny` | 0.7 | lower | Refuse at this chance of an injection, or above |
| `egress_deny` | 0.6 | lower | Refuse at this chance that data leaves above its class |
| `board_block_review` | 0.5 | lower | Ask a person at this level of concern from the board |
| `min_decision_confidence` | 0.5 | higher | Ask a person when the board is less sure than this |
| `groundedness_floor` | 0.6 | higher | Ask a person when a text has less support in its sources |
| `anomaly_review` | 0.7 | lower | Ask a person at this level of anomaly |
| `step_up_max_age_seconds` | 300 | lower | A fresh sign-in is fresh for this long |

<!-- /fact -->

## Obligations

<!-- fact:obligations.table -->

| Obligation | What the guard then does |
| --- | --- |
| `require_human_approval` | A person who did not ask must agree |
| `require_dual_control` | Two different people must agree |
| `require_step_up_auth` | The requester signed in again a few minutes ago |
| `require_attested_workload` | The program must have proved what it is |
| `require_idempotency_key` | The call must bring a key |
| `require_compensation_declared` | The capability must name its undo |
| `verify_after_execute` | The verifier must confirm that it happened |
| `emit_enhanced_evidence` | The protected record also holds the output and the facts |
| `redact_protected_fields` | Labelled output comes back as tokens, or is withheld |
| `require_separation_of_duties` | The requester did none of the capability's `conflicts_with` on this record |
| `record_disclosure` | Write who received whose data |
| `retain_as_record` | Keep it for the time of the rule's `retention_class` |

<!-- /fact -->

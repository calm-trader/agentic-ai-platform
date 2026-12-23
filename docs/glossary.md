# Glossary

[Up: all pages](index.md)

Short meanings, in the sense used here.

| Word | Meaning |
|---|---|
| **Action** | One request by an agent, from the proposal to its end. Has an id and a [state](how-it-works/states.md) |
| **Anchor** | A signed note of where the evidence chain ended at a certain time, kept in another place |
| **Approval** | The agreement of a person who did not ask, for one exact action, once |
| **AppSpec** | Your application as one value: capabilities, rules, fact providers, workflows, owner |
| **Attenuation** | Making a smaller envelope from a larger one. It never goes the other way |
| **Binding** | Says which argument is the record, the person, the amount or the recipient, so that rules can read it |
| **Board** | Several model supervisors that each look at one concern. Code adds up their answers |
| **Break-glass** | A declared emergency. Skips only the facts a rule names, and opens a review |
| **Capability** | One narrow action an agent may ask for |
| **Compensation** | Another capability that undoes this one |
| **Conformance** | The suite of attacks that tests each control on your own application |
| **Delegation** | The signed envelope: who, for what purpose, about whom, with which capabilities, until when |
| **Digest** | A fingerprint of data. If the data changes, it changes |
| **Domain pack** | The rules of one application |
| **Dual control** | Two different people must agree |
| **Evidence** | The chain of events that says what was asked, decided and done |
| **Fact** | An answer from a system of record, with a date and a record number |
| **Falsifier** | One question about one way in which a claim could be wrong |
| **Guard** | The code every action goes through. The only supported way to an effect |
| **Guardrail pack** | Rules of the organisation that no application can loosen |
| **Handler** | Your function that does the real work |
| **Idempotency key** | The name of one request by one person. If that person's agent repeats it, nothing happens twice, as long as `tag_key` stays the same. Another person's request with the same key is a new action |
| **Judge** | The model that answers narrow questions for the guard |
| **Label** | The kind of protected data a value is |
| **Model supervisor** | A model that criticises a proposal. Not a supervisor or principal under FINRA rules |
| **Obligation** | Something that must also happen before or after an allowed action |
| **Packet** | What is put before an approver. The guard makes it, and each vote is tied to one |
| **Profile** | A folder of labels, purposes, guardrails, retention times and sources for one industry |
| **Proposal** | What an agent asks for. Trusted for nothing |
| **Purpose** | The reason for using data or acting. From a fixed list |
| **Receipt** | What the caller gets when an action ran, with its reference |
| **Reconciler** | Your function that answers "did you see this key?" |
| **Risk tier** | R0 to R5. How bad the worst result can be |
| **Run** | One piece of work for one person and one purpose, usually about one subject |
| **Signal** | A number from a model. It can only make a decision stricter |
| **Stale** | It was waiting, and then something changed. It will not run |
| **Step-up** | A fresh, stronger sign-in, a few minutes old at most |
| **Subject** | The patient, customer or claimant an action is about |
| **Tamper-evident** | A change can be found afterwards. It can still be made |
| **Tenant** | One organisation or part of it. Data and keys never cross |
| **Token** | A stand-in for a protected value, such as `[PHI:abcdefghij]`. Works in one run only |
| **Unknown** | The action may have happened. A state with a way out, never a quiet retry |
| **Verifier** | Your function that looks, after the handler, if it really happened |
| **Workflow** | A fixed graph of steps. The model works inside a step and cannot choose the next |

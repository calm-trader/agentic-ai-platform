# Delegation
<a name="level-4-delegation"></a>

For builders and auditors. Whose authority reaches a handler?

The application sets the scope for a requester's run. A helper works within that scope.
Each tool call still needs [permission](decision.md).

![A physician delegates the same patient and chart read for a narrower purpose. The helper shares the budget and still lacks permission for that purpose.](../charts/l4-delegation.svg)

A **delegation** is a signed statement of what a run may ask for.
The signed document is called an **envelope**.
The sample uses a physician with a simulated sign-in. A helper can carry the physician's
request, but the clinic must still allow that use of the chart.
This is a sandbox example.

## The envelope

The **principal** is the person or service asking. The **tenant** identifies
whose records the application may use. A **capability** is a registered tool.

| Question | Who supplies the answer? |
|---|---|
| Who is asking? | Your sign-in service verifies a token and returns a `Principal` with a permanent id, tenant, roles and strength of authentication. |
| What software is asking? | Your deployment supplies a `WorkloadIdentity` with the service, version and environment. It must establish whether that software is attested, meaning the deployment has checked what is running. |
| What task may it try? | Your application chooses a purpose, subject, capabilities and limits for `Platform.begin`. Policy still has to allow each call. |

In production mode, use `platform.sign_in`. The platform calls your
verifier, checks the identity and seals it with a proof local to that
platform instance. A fresh instance needs a fresh sign-in.
[Platform.begin](../../src/causeway/sdk/platform.py) checks the proof,
the tenant against the app's list or `MANY`, the workload service and version
and the capability names. Your deployment must confirm the environment and
image digest. Policy checks the workload's `attested` flag when required. Keep control of that input.
Use the Boolean `False` or `True`. Text such as `"false"` stops construction.

The [issuer](../../src/causeway/authority/issuer.py) checks the purpose
and signs the envelope body. It includes both identities, the run id,
scope, intended gateway or **audience**, issue and expiry times and a
digest of the policy version. A digest is a fingerprint of the encoded
values. The [signer](../../src/causeway/authority/signer.py) signs
the body specifically for use as a delegation. Changing a role invalidates
the signature. The policy version in the body cannot freeze a rule for
later use.

Keep the issuer, credentials and store away from untrusted code.
A process that can issue new delegations can choose its own identity
and scope. Policy still applies on the guarded path.
[Where to put the process boundary](../threat-model.md)

## It only shrinks

The [issuer](../../src/causeway/authority/issuer.py) verifies the parent's
signature before deriving a child. The child links to the parent's body
digest and gets a fresh id and nonce, a value meant for one use. It
keeps the principal, tenant, workload, audience, run and subject.

A helper can keep equal scope. The [run](../../src/causeway/sdk/run.py)
also limits helpers to capabilities declared by the current workflow
step. It shares its budget and [data marks](data.md) with them. Starting
a helper cannot buy extra calls or erase what the run has read.

Try this with the [sample physician](../../apps/patient_access/app.py).

```python run
from apps.patient_access.app import PHYSICIAN, WORKLOAD, build
from causeway.errors import AttenuationViolation, PolicyDenied
from causeway.sdk import Platform

clinic = Platform.build(build())
read = "chart.read_summary"
scope = frozenset({read})
run = clinic.begin(
    principal=PHYSICIAN, workload=WORKLOAD, purpose="treatment",
    subject="PT-1001", capabilities=scope,
)
helper = run.spawn(capabilities=scope, purpose="treatment.care_coordination")
print(helper.delegation.body.purpose)
patient = {"patient_id": "PT-1001"}
print("Original purpose", run.act(read, patient).result_class)
try:
    helper.act(read, patient)
except PolicyDenied as no:
    print("Narrower purpose", no.public_code)

for wish in (
    {"capabilities": frozenset({"medication.request_refill"})},
    {"capabilities": scope, "purpose": "marketing"},
):
    try:
        run.spawn(**wish)
    except AttenuationViolation:
        print("Refused before policy", wish.get("purpose", "refill"))
```

```text output
treatment.care_coordination
Original purpose success
Narrower purpose not_permitted
Refused before policy refill
Refused before policy marketing
```

## Purposes form a tree

The [healthcare profile](../../src/causeway/profiles/healthcare/profile.json)
puts care coordination under treatment. That is why the first helper
can exist. The [clinic rule](../../apps/patient_access/policy.json)
allows this physician to read for treatment. It grants no read for the
child purpose. A [ban on treatment](../guides/write-a-policy-pack.md#a-purpose-reads-differently-for-yes-and-for-no)
would cover both.

The last requests fail earlier. The parent lacks the refill capability
and marketing sits outside treatment. There is no policy question to
answer. The run records a `delegation.rejected` event.

### How limits combine

`run.spawn` combines constraints with [Constraints.meet](../../src/causeway/contracts/delegation.py).
It takes the lower amount and risk ceilings. If both name a set of
allowed values, only the shared values survive. A
requested longer lifetime ends at the parent's expiry. Directly offering
a wider child to the issuer [fails](../../tests/test_delegation_attenuation.py).

- A parent with no amount ceiling can give a child one. A missing currency
  restriction also leaves room to narrow.
- A helper cannot introduce a nonempty list of resources, destinations
  or data classes its parent left unspecified. Name them at the start if a helper
  will need to select some.
- When policy checks an action, `Constraints.under` combines run limits
  with the registered capability. If the run omitted destinations, the
  capability's own list can still apply. A run cannot add an unregistered
  destination.

## One run, one person

The **subject** is the person the work concerns. Here the physician
is the principal and the patient is the subject. A patient-bound run
must identify that patient for a write or a protected read. Asking for
fewer fields cannot avoid the check. An unlabelled public read can name nobody if the tool has no subject binding.
Compiled statements without a subject argument and built-in memory
actions inherit the run's subject.

Use `NOBODY` for work about nobody in particular. It gives no access to
a subject-bound tool. In a [tool session](../../src/causeway/adapters/session.py)
supply both `capabilities` and `subject`. Explicit `null` means nobody.
Omitting the field is an error.

## The wait is longer than the envelope

A new proposal gets a signed envelope for exactly one capability.
The [verifier](../../src/causeway/authority/verifier.py) checks algorithm
and signature, time, audience, capability and any required subject.
It tolerates clock skew. [Policy](../../src/causeway/policy/engine.py)
also checks the proposal time against the exact validity interval.
[Creating the action](../../src/causeway/stores/_sql.py) spends its
nonce in the same transaction. Checking the signature alone spends nothing.

The [default envelope](../../src/causeway/authority/issuer.py) lasts ten minutes.
Without approval the envelope must still be live at start.

Keep the run that asked. To finish a [waiting action](approvals.md), repeat
the same call or pass the run to the tool adapter's `resume`. If you call the
guard directly, read `run.delegation` when you resume. The platform can issue
a fresh envelope for that action. A saved envelope still expires on time.
A helper keeps its own limits and its parent's deadline.

Pass the end of the sign-in as `until` to `Platform.begin`. A
[pipe session](../guides/mcp-over-a-pipe.md#when-the-session-ends)
supplies its own deadline. Until then the run can ask for new work across
envelope renewals, even when no action is waiting. The same rule applies
to a workflow and to a direct call. Once the run has seen the sign-in
expire, setting the clock back cannot restore it. A later sign-in for
the conversation supersedes earlier sign-ins. A crashed workflow needs
[a new run for the case](runtime.md#when-a-worker-disappears). If the sign-in ends,
an action awaiting approval still waits. A peer may already have finished
it, so check its recorded status before resuming.
Sign in again and resume on the open run. For a write you can also
repeat the original request with its explicit key in a new run.
Closing the run cancels its waits.

Keep the issuer and worker clocks in step. Even a clock moving back
half a second can put a sign-in in the future and end a run. Check the
clock and the recorded outcome, then sign in again. Keep the original
key for any repeat.

Without a session or sign-in deadline, the run can finish that request
while its approval lasts. The guard checks the original authority at
proposal time. At start it checks today's rights, votes, facts and stop
switches. A wait gives no extra time for a new request. When the run's time
is over, begin again for new work. Only after a
recorded start does the handler receive the
[grant for its call](contracts.md#what-the-handler-receives).

[All pages](../index.md) · [Resume or rejoin a run](runtime.md) · [Back to one action](3-one-action.md)

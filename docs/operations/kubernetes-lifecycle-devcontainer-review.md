# Kubernetes Lifecycle — Dev Container exploratory review

Authority: #5186, #4801, #5172 and #2227. This is a non-release review
workbench handover, not native host UAT or mutation admission. The existing
Operations Center workspace reads committed state. #5172 is the single
end-to-end acceptance gate; the individual sections below are qualification
checkpoints, not invitations to accept partial delivery.

## 1. Prepare the existing local worktree

Use the normal KAORI Dev Container and its **local disposable** PostgreSQL
database. Preserve any uncommitted work. If the worktree is clean:

```bash
cd /workspace/kaori
git fetch origin
git switch kaori/review/staging-uat
git pull --ff-only origin kaori/review/staging-uat
git rev-parse HEAD
git status --short
flask --app run:app db current
flask --app run:app db heads
```

If migrations are pending, use the existing local migration procedure
only after confirming the database is the intended disposable development
database and taking any required backup. Do not migrate a production or
shared database for this review.

### Local automation review debug profile

Stop the existing Flask debug session before selecting **KAORI: Flask
Automation Review** in VS Code Run and Debug. Start the selected profile
with F5. It inherits the existing local Flask debug configuration and
sets only `KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW=1` and
`KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW=1` for that process.

Use this explicit opt-in profile for the disposable development database.
The normal Flask Debug and Flask Auto Reload profiles remain unchanged.
The review profile exposes existing permission-scoped draft, checker
and runtime preparation workflows; it grants no new permissions and
does not authorize material access, SSH, dispatch or infrastructure
mutation. Sign in as the actual authorized operator. In Plans, select
the Ansible connection and review Pilot Access Evidence. If draft
actions remain unavailable, check the existing role permissions and
exact disabled source-only connection scope. Stop this profile when
review is complete; use the normal profile for ordinary development.

## Release-shaped acceptance is separate from F5

Do not carry the Dev Container debug flags, certificate, volume names,
or development-only endpoints into a release. The current release
Compose renders a read-only production web service without a Kubespray
automation worker or issuer authority mount. The local issuer and
preflight controls explicitly deny under `APP_ENV=production`. Starting
the shipped topology as-is therefore proves this hold, not provisioning.
The separate `deploy/server/compose.automation-review.yml` overlay adds
read-only authority delivery and an opt-in, digest-pinned evidence worker
for isolated server rehearsal. It requires operator-supplied materials and
is not selected by the default installer. Its explicit `automation-review`
profile does not enable issuer enrollment, host preflight, or Apply.

The X300 isolated boot smoke used production-mode Gunicorn image
`9a346c50b4e4` and the local worker image `864e3f8`, with their image
entrypoints, disposable PostgreSQL/Redis, and no checkout mount or F5.
Gunicorn returned HTTP 200 from `/health/live`; Celery reported only
the `automation` queue. The images were different revisions, not a
signed release pair. This did not test HTTPS ingress, native OpenBao
evidence, database schema readiness, or host execution.

A subsequent same-source smoke built both real Dockerfile targets from
the immutable local input snapshot
`3368140b3ab7b833a9a27597a474d280b7fee77ae28c01c04343412fcdb0b2c6`
(base `864e3f8189fab2cd803843bb8879ce84b9d9be8d` with local changes).
The web image config ID was
`sha256:42d41b7bee3e7eda37a6d37e4b52344e741c09da12ebecb078ca73f7dda44aea`
and the worker image config ID was
`sha256:814133486846e79a38b78bdb11e24a67581c5410c5050ad8250dbb0aaf6f1f05`.
Both passed the same isolated boot checks and cleanup. These are local
image config IDs, not signed OCI release manifest digests. No deployment,
readiness, issuer enrollment or host execution was attempted.

The same-source pair was then tested behind a temporary non-root Nginx
edge in the isolated Docker network. The client with only the test
certificate trusted got HTTP 200 from `/health/live` and the HSTS header;
the client without that trust rejected the certificate. No Windows trust
store changes or host port exposure were needed. This is lab TLS edge
evidence, not validation of the live edge installer, OpenBao, or Apply.

A separate native provider check used the same candidate worker image
with an isolated non-dev OpenBao 2.7.3 server over TLS, using disposable
single-node Raft storage. The issuer adapter read and pinned actual
Ed25519 Transit metadata with a five-minute read-only token. The native
provider denied signing with that token; the adapter also denied a root
inspection token, wrong cluster identity and wrong key version. The
provider and temporary network were removed. This did not qualify the
server installer's native storage, the signed X300 deployment/custody
receipts, UI enrollment, preflight, or Apply.

A signed-file delivery rehearsal used the actual disposable provider's
public Transit metadata. The temporary deployment signer was separate
from OpenBao and both image containers. The web and worker images accepted
the test receipt from an isolated read-only volume and rejected wrong
scope and expired evidence. The worker also rejected the same receipt
on a writable mount and rejected an altered signature. The signer key
and volume were removed; neither evidence nor trust was copied into X300.
This qualifies file delivery and verification, not an issuer enrollment.

Before declaring the feature ready to release, rehearse the admitted
candidate's exact web and worker image digests using the same server
installer, production Compose, HTTPS edge, native OpenBao and PostgreSQL
paths intended for release, on an isolated target and the approved test
hosts. Site-specific endpoints and trust roots differ; application code,
entrypoints, governance and evidence contracts do not. Keep execution off
until the server-native issuer/worker delivery and corresponding admission
are approved. Then repeat setup, approval, Run, all three nodes Ready,
registration and audit checks without F5, a source bind, development flags,
or mocked evidence. Record both digests and environment identity. A release
rehearsal does not publish, promote, or deploy to a customer's production.

## 2. Qualify the complete review candidate without real hosts

Install the existing development requirements in the disposable Dev Container.
`bcrypt==5.0.0` is development-only and permits creation of the encrypted
OpenSSH negative-test fixture (#5456); do not skip the negative assertion or
add password-authentication support. Do not install into a production worker.

```bash
python -m pip install -r requirements/dev.txt
python -m pip check
python -m pytest -q \
  tests/contracts/integrations/test_ansible_configuration_automation_workspace_contract.py \
  tests/contracts/integrations/test_ansible_source_posture_contract.py \
  tests/contracts/platform_operations/test_automation_host_enrollment_5168_contract.py \
  tests/integrations/test_ansible_public_git_source.py \
  tests/integrations/test_ansible_kubespray_preflight.py \
  tests/integrations/test_automation_host_identity_5161.py \
  tests/integrations/test_automation_inventory_store_5257.py \
  tests/integrations/test_automation_inventory_receipt_5257.py \
  tests/integrations/test_kubespray_inventory_intent_5155.py \
  tests/integrations/test_ssh_host_key_5185.py \
  tests/integrations/test_ssh_trust_candidate_5185.py \
  tests/integrations/test_kubespray_execution_compatibility_5156.py \
  tests/integrations/test_kubespray_plan_approval_4800.py \
  tests/integrations/test_kubespray_plan_currentness_contract.py \
  tests/integrations/test_kubespray_plan_dispatch_contract.py \
  tests/integrations/test_kubespray_plan_review_contract.py \
  tests/integrations/test_kubespray_plan_worker_contract.py \
  tests/integrations/test_kubespray_run_reservation_4801.py \
  tests/integrations/test_kubespray_run_recovery_4801.py \
  tests/integrations/test_kubespray_reservation_retention_4801.py \
  tests/integrations/test_kubespray_independent_verification_4801.py \
  tests/integrations/test_kubespray_verification_target_5479.py \
  tests/integrations/test_kubespray_verification_evidence_5483.py \
  tests/integrations/test_kubespray_run_cessation_5500.py \
  tests/integrations/test_ansible_cluster_binding_read_model.py
```

The existing registration HTTP regression additionally requires a dedicated
**temporary** PostgreSQL `TEST_DATABASE_URL` (its fixture creates/drops schema).
Never set this to the running Dev Container application database or a shared
server database. Record skipped cases separately; a skipped database suite is
not qualification.

```bash
python -m pytest -q tests/integrations/test_ansible_provider_registration_web.py
```

Run the existing security/worker/transaction regression batch as well:

```bash
python -m pytest -q \
  tests/integrations/test_remote_review_boundaries_5186.py \
  tests/integrations/test_remote_activation_request_5466.py \
  tests/integrations/test_remote_preflight_review_5186.py \
  tests/integrations/test_remote_runner_inputs_5509.py \
  tests/integrations/test_remote_facts_stream_5512.py \
  tests/integrations/test_remote_job_review_5186.py \
  tests/integrations/test_remote_review_posture_5186.py \
  tests/integrations/test_remote_credential_draft_5184.py \
  tests/integrations/test_native_credential_reader_5204.py \
  tests/integrations/test_provider_credential_version_proof_5204.py \
  tests/integrations/test_vault_credential_version_proof_5184.py \
  tests/integrations/test_ephemeral_ssh_material_5204.py \
  tests/integrations/test_kubespray_run_adoption_4801.py \
  tests/integrations/test_kubespray_run_envelope_5481.py \
  tests/platform_operations/jobs/test_job_transactional_persistence.py \
  tests/contracts/platform_operations/test_infrastructure_automation_workspace_5157_contract.py
```

Run the canonical Ruff, Ruff Format, Pyright and DjLint checks as recorded
in #5172. These commands are operator instructions, not claimed results.
Tests use synthetic data/mocked provider and worker boundaries. Never
insert synthetic proofs into the running application database.

## 3. Inspect the real committed setup

Before registration, review Operations Center → Infrastructure Automation.
The canonical level-3 navigation and Hero remain visible. All eight tabs
and the Kubernetes Lifecycle connection subview show only the shared
provider setup blocker when no Ansible source connection is registered.
The capability-level blocker uses profile-neutral setup guidance and links
to Ansible Integrations, the currently supported provider. Kubespray-specific
guidance belongs to the Kubernetes Lifecycle profile. Source registration does
not authorize execution. The profile catalog and planned capability descriptions
become visible after source registration.
After registration, committed operational content replaces the setup blocker;
execution admission remains independent. Review light/dark and responsive
navigation and confirm no operational controls appear before setup.

Start at Integrations → Orchestration → Ansible. Register or update the
existing eligible source-only connection using Validate Source and Save
Changes. Approved repository and candidate pins are authoritative in
`app/infrastructure_automation/kubernetes/source_policy.py`; do not use
superseded versions or arbitrary source. An existing unused source-only
connection can retain its ID under #5449; dependent configuration revisions
remain blocked under #5453. No new connection is necessary solely to edit an
eligible unused connection.

Then open Operations Center → Infrastructure Automation → Profiles →
Kubernetes Lifecycle and select the connection. Use Hosts & Inventories for
existing-host roles and committed inventory receipt, Plans for readiness and
Plan evidence, and Runs & Evidence for execution records. Remote Preflight
Review under Plans requires jobs.view and shows Not Recorded until a real
canonical historical review receipt exists. Source-only or synthetic results
must never display Run readiness; Cluster Mutation Not Admitted remains.

**Activation boundary:** current registration/update deliberately persists
`enabled=false`. #5461 separates explicitly scoped local inventory preparation
and committed historical readback from runtime admission: a checked active
source-only record with explicit false execution/mutation flags may prepare
non-executable inventory through the existing local KV v2 CLI. Provider TLS,
independent cluster/mount/token scope, exact topology and immutable CAS/readback
remain mandatory. No enable flag changes or execution are authorized. The
normal inventory builder, default runtime target review and
`dispatch_kubespray_plan_review` continue to require an enabled connection.
Only the explicit non-authorizing `--source-only` diagnostic below may
inspect disabled-record prerequisites; it cannot return a runtime target.
The runtime activation contract remains outstanding under #4799/#5172.
Do not manually set `enabled`, insert evidence, or use local review flags
as execution authority.

### Prepare and verify the exact local inventory (#5257/#5461)

Use only the independently approved disposable provider cluster, its exact
registered provider ID, explicit local origin/CA trust and approved KV v2
mount. Inspect the existing command first. Set the variables below to the
actual approved values (never a shared or production provider). The
connection's three registered host roles and reviewed, non-overlapping
networks must already be correct.

```bash
flask --app run:app automation-inventory-store --help
export APP_ENV=development
export KAORI_LOCAL_INVENTORY_PROVIDER_ID="$PROVIDER_ID"
export KAORI_LOCAL_INVENTORY_KV_MOUNT="$KV_MOUNT"
flask --app run:app automation-inventory-store \
  --connection-id "$CONNECTION_ID" --provider-id "$PROVIDER_ID" \
  --cluster-id "$CLUSTER_ID" --mount "$KV_MOUNT" \
  --pod-cidr "$POD_CIDR" --service-cidr "$SERVICE_CIDR"
```

The default operation compares existing version 1 only. If independently
authorized to create the missing snapshot, repeat with `--publish`; this
is a create-only CAS operation, not a reset or overwrite. Then repeat
without `--publish` and with `--check-ansible` in the local qualification
environment containing the exact pinned Ansible Core version from source
policy. Never install these dependencies in the web or default workers.
The short-lived scoped token is entered at the hidden interactive prompt,
not passed through shell history or chat. Record only redacted version,
fingerprint and parser status. A provider write or parser result does not
authorize SSH or cluster execution.

### Inspect source-only prerequisites before activation (#5463)

In the local workspace terminal (replace the IDs with actual canonical
connection and actor IDs; do not use a production environment):

```bash
flask --app run:app automation-remote-review-check --help
APP_ENV=development KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW=1 \
  KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW=1 \
  flask --app run:app automation-remote-review-check \
  --connection-id CONNECTION_ID --actor-id ACTOR_ID --source-only
```

Use `--source-only` only for an active disabled source-only record.
It reuses the existing committed target checks, does not produce a target
receipt, always exits nonzero, and cannot be combined with `--worker-check`.
When all historical prerequisites qualify it reports
`runtime_activation_required`. Without the flag, the original enabled
runtime target boundary is unchanged. Do not turn on the connection
manually. After independently governed runtime activation, repeat without
`--source-only` to use the existing historical target review.

The operator evaluates an existing actor; this does not authenticate or
impersonate that actor, create approvals, enqueue jobs, or write evidence.
The command returns a nonzero status on the first blocker. It always says
execution_authorized=false. It requires the actual application configuration
to be development and PostgreSQL READ COMMITTED, and rolls back its transaction.

| Result | Next check |
| --- | --- |
| local_review_disabled | Local review flags and actual APP_ENV |
| committed_review_unavailable | Local DB/migrations/transaction availability |
| actor_permissions_unqualified | Explicit persisted role membership and credential-use permission |
| connection_unqualified | Active enabled Ansible connection, or exact disabled non-production source-only scope with the explicit diagnostic flag |
| source_not_checked | Exact committed source validation |
| ee_digest_unqualified | Committed immutable EE digest |
| topology_unqualified | Exactly 1 control-plane and 2 distinct worker/host members |
| host_registry_unqualified | Canonical non-production host scope |
| inventory_receipt_unqualified | Historical provider KV v2 readback and pinned Ansible parser |
| access_review_unqualified | Each member's current local grant, remote draft, typed credential version evidence and independent SSH trust |
| runtime_activation_required | Source-only prerequisites aligned; independent activation still required, no target returned |
| historical_target_qualified | Target metadata review only; no native runtime or execution |

On an independently prepared local automation worker with the reviewed
candidate checkout and signed review authority files already mounted,
the original enabled-target command (omit `--source-only`) with
`--worker-check` additionally reads the configured
`KAORI_LOCAL_REMOTE_REVIEW_WORKER` and
`KAORI_LOCAL_REMOTE_REVIEW_SOURCE` and checks the exact disabled source
and externally signed receipt. It does not measure the worker image,
open SSH, retrieve credentials or produce a signature. The stock
Dev Container runServices do not start the dedicated automation worker;
do not repurpose another queue or treat a web shell as worker attestation.

### Source-only host access reference preparation (#6403)

The internal create-only reference writer accepts an explicit
`allow_source_only_preparation=True` only through the existing local
security-review transaction gate (Development, PostgreSQL READ COMMITTED,
explicit review flag). The selected connection must satisfy the existing
source-only inventory predicate. Canonical actor permissions, exact active
mount scope, observed credential version, host revision and mandatory audit
remain required. The reference fingerprint is unchanged for equivalent
enabled/source-only metadata. No public caller is enabled; the default
bound-reference and credential-use checks remain enabled-only. This slice
does not yet converge grant/trust preparation or establish material use,
SSH trust, independent approval or runtime activation.

Run the existing reference and writer regressions:
```bash
python -m pytest -q \
  tests/integrations/test_host_access_reference_5162.py \
  tests/integrations/test_governed_host_access_binding_5162.py \
  tests/integrations/test_host_access_binding_persistence_5162.py
```

### Source-only credential draft preparation (#6408)

The existing local and remote credential draft writers accept explicit
`allow_source_only_preparation=True` only under the same local PostgreSQL
security-review transaction gate. The exact disabled development connection,
current host binding, complete provider observation, version, deployment
fingerprint and operation-specific source pin must still match. This
opt-in creates a draft and its mandatory audit only; it does not qualify
the default grant reader, approve an active grant, establish issuer
evidence, activate console trust, or permit material access. Do not enable
the connection to bypass those later independent admission requirements.

Run the host reference, remote credential draft and transition regression
suites together in the Dev Container before merging the review candidate.

### Independent runtime admission evidence (#4799)

The internal admission reader verifies an independent signed decision against
the current locked activation request, three-host preparation and exact worker
measurement. The selector binds the existing profile and remote candidate
pins, worker and runtime identities, maker/checker, and the preparation and
measurement fingerprints. The admission key must be distinct from the
measurement key and from a credential-transition key when present. The
canonical receipt must be time-bounded by the current preparation and name
source-acceptance and target-authority references. They are issuer assertions,
not claims that the UI, a Draft or a successful QA run supplied approval.

For offline Dev Container verification, run the existing activation,
preparation and measurement suites plus
`tests/integrations/test_remote_runtime_admission_4799.py`. Check that missing
or rotated authority, changed preparation, wrong source and stale receipt
produce no evidence. Even a valid fixture receipt cannot activate a
connection, dispatch a worker, authorize SSH or allow mutation. Source
acceptance, actual worker/target authority and a separately reviewed atomic
consumer are prerequisites for real pilot access; do not seed a test signer
or manually toggle the connection to bypass them.

The private one-use staging boundary locks the exact existing activation
request in a caller-owned PostgreSQL Read Committed transaction before
checking for an earlier audit marker. It re-reads current evidence after
locking and again after staging the marker; a withdrawn or drifted receipt
rolls back the savepoint. Concurrent consumers serialize on the request.
The private facts job writer pairs the marker with a canonical JobExecution
and subscriber in the same savepoint. The new row has one attempt, a
short expiry, no Celery task ID and an explicit not-dispatched state.
The private worker claim revalidates independent evidence for the
trusted worker/runtime identities, locks the exact job and compares
its payload with the consumption audit. An existing claim, changed
job or audit, expiry, or withdrawn authority denies. The job remains
undispatched after the claim. The private attempt preparation revalidates
the job, one-use marker, exact worker claim and pinned source. It derives
a fresh nonce and the existing result binding from that same job, the
ordered target set and current runtime measurement. The private state writer
persists one selected nonce with the attempt audit, leaves the job queued
without a task ID, and rejects replacing the attempt. The private start
recorder requires the independently issued result key to sign a proof
bound to the exact job binding, trusted task ID, and key receipt. It
records one start in the owning transaction without launching or
dispatching anything. Result intake re-derives the locked context and
requires the same key receipt and start record. It stages authenticated
output as **partial evidence** and rolls back when authority changes.
The private atomic preparation service now composes the one-use marker,
canonical job, exact worker claim and selected result attempt in one
savepoint. A failed claim, attempt or final authority revalidation rolls
back the entire preparation rather than stranding a consumed request or
an unusable queued job. Its return is the exact result binding for the
future independently bound result-key ceremony; the job is still queued
and has no task ID. Existing start and signed result checks remain separate.
The deployment-owned launcher and independently accepted runtime transition
are still prerequisites. These helpers do not commit, launch a worker,
issue keys, or enable the connection. Retain the audit records through the
request lifetime.

Run `tests/integrations/test_remote_runtime_consumption_4799.py` using a
disposable PostgreSQL database with `KAORI_QA_POSTGRES_RUNTIME_ADMISSION=1`.
The fixture verifies one winner under concurrent attempts, committed replay
denial, and atomic rollback of marker and job on persistence failure or
withdrawal. It also verifies worker-identity mismatch, job and audit
drift, expired jobs, claim withdrawal and competing claims. It checks a
synthetic Ed25519 result against the persisted binding and rejects a
different job, task, attempt nonce, or revoked authority. Its worker
signs the start with an ephemeral test key, then signs the result; a
different key or missing key receipt cannot start the job. This tests
the database lifecycle, not a live worker or SSH connection.

### Runtime activation request boundary (#5466)

The internal `request_remote_runtime_activation` service now records a
permission-checked, bounded and immutable request in the canonical AuditEvent
ledger. The request binds the exact source-only connection, initiating actor,
profile and remote candidate revisions, EE reference, inventory and access
fingerprints. It expires within 15 minutes or sooner if access evidence does.
Readback requalifies current committed evidence; drift and expired requests
do not qualify. Duplicate pending requests are rejected.

This is a request, not an independent activation approval or runtime
attestation. No public route or operator CLI is exposed; the eventual
authenticated caller and independent activation transition require their
own reviewed implementation. Neither a request nor a historical review
may set the connection enabled flag. The upstream remote source remains
disabled and an accepted source revision, signed measured EE, explicit
target operation authority and current worker checks remain mandatory.

The independent acknowledgement service (#5468) requires a different
checker with current explicit permissions, binds the immutable request
fingerprint and persists a separate canonical audit record. Its currentness
reader rechecks both actors and the exact latest request and acknowledgement,
including expiry, drift and the acknowledgement fingerprint. The reader
requires caller-owned transaction locks and returns review evidence only.
Either maker or checker with current explicit permissions may revoke the
exact acknowledgement fingerprint, even if access or source evidence is
stale. Revocation is append-only; readback and replay of that request are
denied. A different request may be acknowledged only after the original
request expires and its historical record is structurally qualified.
Neither record authorizes enabling the connection, retrieving credentials,
SSH, dispatch or mutation. No authenticated operator route exists yet.

### Independent runtime measurement receipt (#5471)

The internal `resolve_remote_runtime_measurement` reader verifies a distinct
Ed25519 receipt against the exact current request and acknowledgement. It
reuses the existing read-only authority directory with a separately
provisioned `runtime-root.pub` pin and selector-named
`measurement-<sha256>.json` artifact. A historical `worker-*.json` review
or its root pin cannot substitute. The deployment authority must measure
the immutable image digest and runtime identity independently, reference OCI
provenance and exact target authority, and sign the canonical statement.
No private signing key belongs in KAORI. Measurement must follow the
acknowledgement, be younger than 60 seconds and expire within the request
window and five-minute receipt limit. The signer must be distinct from
maker and checker. The reader requalifies both canonical ledgers before
returning non-authorizing evidence and rejects scope, signature, time and
revocation drift. The worker/runtime identity must come from a trusted
deployment context, not browser or broker input.

This is signature/currentness verification of an external measurement
claim, not live OCI attestation, upstream source acceptance or a runtime
permit. No worker caller, mount configuration, signing authority or
actual deployment measurement is supplied by this change. The remote
source candidate is still disabled. A later separately reviewed admission
must correlate a real accepted source, measured execution identity,
current target authority and worker operation before material access.

### Independent CoreDNS Pod readback (#5475)

The independent API observer now resolves each bounded kube-dns
EndpointSlice targetRef through the same canonical Kubernetes CoreV1
client. Actual Pod namespace/name/UID, node, IPv4 Pod IP, Running/Ready
state and container readiness must match; missing, deleted, stale or
mismatched Pods deny the observation. The two observation passes repeat
these checks. The sanitized readback schema is v3 and the DNS endpoint
fingerprint schema is v2; no Pod names, addresses or raw API errors are
exposed. This proves API-reported target Pod identity and readiness only,
not successful DNS queries, network dataplane, etcd quorum, CRI/CNI or Run
acceptance. The same read-only Pod permission used for core component
readback must cover the actual CoreDNS Pods.

### Canonical Kubernetes target identity (#5479)

Before building the canonical API client, independent pilot verification
now qualifies the selected Cluster, KubernetesConnection, active/enabled
Kubernetes API IntegrationInstance and exactly one enabled primary
kubernetes_cluster IntegrationBinding. Provider, adapter, environment
and exact asset/instance identities must agree. Disabled, retired,
foreign and ambiguous targets deny before provider access. The caller
still owns authenticated canonical selection and transaction/currentness;
the in-memory predicate is not an independent database refresh or access
approval. No binding is created or enabled. Readback schema v4 correlates
connection, instance and primary binding IDs in the v2 cluster identity
fingerprint alongside the independently pinned namespace UID.

### Exact stage-only Run envelope (#5481)

The internal reservation adoption boundary now accepts only the three
canonical redacted correlation fields: reservation UUID, Plan public UUID,
and lowercase SHA-256 Plan fingerprint. Extra parameters or payload fields,
caller-provided priority/deduplication/resource overrides and a non-validation
workload are rejected before staging. The staged child and historical
recovery hold reader requalify the same exact envelope. A malformed historical
record requires separate reconciliation; claims are not released. This is a
review-only contract, not an executable Run envelope. A future admitted native
Run must use its separately reviewed domain schema and authorization.

### Partial verification candidate staging (#5483)

Observer summary v5 binds the full verification intent with a redacted
digest of the Plan, cluster, independently pinned namespace and host
identity/role mapping. The internal caller-owned writer requires local
review authority, a distinct permitted actor, locked adopted Run and
retained claims, exact registry/Plan fingerprint, canonical Kubernetes
identity and a fresh observation after the single Run start. It stages a
partial observation candidate in JobExecution and a matching AuditEvent,
without committing. Duplicate, recovery-held, unstarted, canceled,
terminal, stale or mismatched records deny. Caller must roll back on any
exception. Authenticated locked selection, independent namespace pin and
actual observer provenance remain future admitted caller obligations;
typed objects and hashes are not attestation or access authority. No
caller is enabled, no actual evidence is inserted, and no status,
reservation, binding or infrastructure is changed.

### Partial verification candidate currentness (#5496)

The internal candidate reader uses the same locked Run, inventory and
canonical target qualification as staging. It requalifies the original
independent observer, the exact bounded v5 readback schema, the two-minute
freshness window and canonical record fingerprint. Exactly one matching
canonical AuditEvent must mirror the full record and actor. Duplicate,
tampered, stale, canceled or recovery-held evidence is denied. This is
database consistency/currentness review, not live attestation or a
completion permit. No provider request, status write, commit or target
release is performed; caller still owns authenticated locked selection
and transaction cleanup.

### Independently signed Run cessation claim (#5500)

The internal cessation-claim reader reuses the adopted Run/claim locks
and explicit independent observer permissions. A separately provisioned
`cessation-root.pub` and `cessation-<selector SHA-256>.json` under the
existing read-only worker authority directory authenticate a bounded
claim about the exact Run, reservation, Plan, source/EE, immutable
payload, hashed broker task, started attempt and last heartbeat. The
issuer must differ from requester and observer; the observation expires
within 60 seconds and the signed receipt within five minutes. No prior
runtime measurement receipt may substitute. The claim is reread before
use. This does not prove the actual worker stopped, remote descendants
ceased, or independent dispatch provenance was resolved. All authority
flags remain false. No caller, signing service, mount, actual receipt,
terminal transition, retry or release is enabled by this change.

### Recovery hold and signed cessation correlation (#5503)

The existing recovery hold can be read back under the adopted Run locks
only by its original currently permitted independent owner. The exact
canonical historical record is reconstructed against current Run state,
the stale policy and the original timestamp, and must match exactly one
canonical AuditEvent. An orphaned audit prevents another hold. Changed
status/heartbeat, policy or ledger denies currentness without clearing the
hold or releasing claims. The internal held-Run cessation reader then
requires a current signed claim observed after that hold, and rechecks
both records before returning non-authorizing correlation fingerprints.
No actual runtime cessation, trusted dispatch linkage, remote descendant
termination, terminal transition, retry, binding or release is inferred.

### Isolated reviewed source snapshot (#5506)

The disabled candidate review now verifies actual bounded regular-file
bytes against the four existing Git blob pins, without Git checkout
filters. Symlinked file or directory aliases, foreign revision/origin,
unclean checkout and changed manifest fail closed. The internal
`prepare_remote_source_candidate` context stages only those exact bytes
in a private temporary directory, with owner-only files, no inventory,
plugins, checkout metadata or credentials, and ordinary-exit cleanup.
It never invokes Runner or SSH. This is nonsecret candidate material,
not a measured or accepted execution environment. The future independently
admitted worker must still isolate its environment, qualify toolchain,
runtime/target/access and independently accept upstream PR #10.

### Bounded native Runner input candidate (#5509)

The internal input assembler accepts only existing private reviewed source
and ephemeral SSH artifacts. It rechecks pinned bytes, regular-file ownership
and modes, exact alias inventory/topology and expected artifact names. It
constructs fixed playbook/limit, a separate private Runner workspace on the
existing qualified non-root worker tmpfs (no disk fallback), and a minimal
replacement environment referencing the existing strict SSH configuration. This is
structural input qualification, not endpoint, credential or runtime provenance.
The independently admitted caller must own current canonical selections,
source/SSH context lifetimes and a qualified isolated launcher that replaces
rather than merges the parent environment. No Runner invocation, material
acquisition, provider access, dispatch or execution permit exists here.

### Bounded streaming Runner facts collection (#5512)

The batch normalizer and the internal serial callback collector share the
same single-event setup projection. The collector retains only normalized
host facts and validated recap state, counts every event (maximum 256),
and rejects unexpected runner outcomes, malformed/duplicate/foreign results,
missing or duplicate recap and cancellation. It captures the recap from
the callback itself, requests suppression of raw event artifacts by
returning False, and only returns partial facts once for exact successful
status and integer zero exit code. Cancellation is sticky and discards
candidate facts; it is not proof of worker cessation. Actual pinned Runner
callback ordering, artifact/stdout suppression, environment/process
isolation, termination behavior and native admission remain unqualified.
No launcher or admitted caller is enabled.

### Native local-only Runner callback QA (#5515)

The existing Ansible Worker Pilot Preflight builds the pinned non-root
automation-worker image and executes a local-only three-alias fixture
with no external network, read-only container root and transient tmpfs.
The regression checks native setup callbacks, recap, absence of a
synthetic parent environment marker in the replacement child environment
and gathered local facts, and suppression of retained event JSON and
stdout/stderr artifacts after normal completion. Runner 2.4.3 resets
API settings if `env/settings` is absent; the fixture writes only fixed
nonsecret settings into its private tmpfs, keeps `suppress_env_files=True`,
and checks effective output suppression and job/idle timeouts. A second deliberately
incomplete setup result must be rejected by the streaming collector.
This verifies a cancellation request and fail-closed result boundary,
not process-tree/remote-descendant cessation. Native qualification
requires a successful exact-head workflow result; do not treat the
test source, skipped cases or workflow scheduling as PASS. No upstream
source, credentials, SSH transport, canonical job or admission is used.

### Shared native Runner settings and OpenBao custody (#5530)

Both the remote input adapter and pinned local-only QA now use the same
fixed nonsecret settings writer and effective-config validator. The adapter
creates an exclusive private env/settings under its qualified worker tmpfs
and confines local temporary files there; never serialize inherited
environment variables or provider tokens. The settings file is not an
execution permit. A future isolated launcher must validate effective
settings before execution and preserve the qualified environment and
artifact/cleanup boundaries. Actual remote process supervision is pending.

OpenBao remains the preferred bundled inventory and credential authority
under #5257/#5204, not a substitute for the canonical asset registry or
Git source. Inventory is immutable KV v2 content with exact version,
provider/cluster/mount identity and committed fingerprint; credentials use
separate scoped references and independently verified SSH trust. The
worker must read only qualified versions and use transient private files.
No cross-provider fallback or secret material in job evidence. Actual
provider UAT and independently admitted consumption remain required.
Selective ENV migration stays under #5206: bootstrap DB/auth/TLS and
unseal/recovery custody must remain independently recoverable, while
component-scoped runtime secret migration requires separate qualification,
rotation/rollback and explicit cutover. Current ENV authority is unchanged.

### Native driver and local lifecycle qualification (#5545)

The internal native driver initializes the pinned Runner and checks
effective suppression and timeout settings before starting execution.
It discards raw callback persistence and returns only terminal status/rc.
Its sole caller is the existing isolated native QA, not a remote job
entrypoint. Native cancellation and timeout fixtures start a fixed local
sleep workload and check its exact PID/start-time identity after the
terminal result. A surviving workload fails qualification. Container
termination and workspace cleanup alone are not evidence of Runner
cessation. This is a bounded local test, not arbitrary process-tree or
remote descendant proof; independent runtime admission and the actual
OpenBao-backed remote launcher remain outstanding.

Exact-head CI `46225026310` on `fbe50c35` passed callback/recap and
incomplete-facts rejection but failed cancellation and timeout with the
same sanitized category: local workload still alive after terminal
status/rc. Pinned Runner 2.4.3 signals only its pexpect child process group.
The candidate adds a dedicated single-threaded Linux child subreaper
boundary with bounded reaping and pidfd signals restricted to its own
unreaped children, including adopted descendants. Existing workload
identity assertions remain unchanged. Normal success with forced cleanup
is denied. This requires an outer per-execution isolation/watchdog; it is
not safe in a shared Celery/Flask process and does not establish remote
cessation. Requalification of actual native tests is required.

### Disposable PID namespace watchdog candidate (#5550)

The native local lifecycle candidate under #5545 was qualified at
`0298b16` (scoped workflow 46225955129, 109 regressions and four
actual native tests, zero skips) and merged to temporary review holding
at `76e1d27` with identical Git tree. That did not establish a hard
outer deadline if the supervisor itself hangs.

A private outer watchdog now requires non-root, single-threaded PID 1
with no pre-existing children in a disposable per-execution Linux PID
namespace. It owns a single forked internal callback, a monotonic bounded
deadline (75 seconds maximum), fixed exit categories (0 success, 124
deadline, 125 denial) and rejects success if an adopted child survives.
Namespace init exit terminates its remaining local descendants, even
separate sessions. Existing native supervisor remains responsible for
ordinary Runner cessation. Neither primitive is a remote transport
permit. The existing worker CI adds local synthetic success, residual
child and hang cases with fixed start markers and independent container
runtime exit inspection. Actual qualification is pending.

A future runtime must independently enforce the private PID/mount
namespace, dedicated tmpfs lifetime, minimal replacement environment,
outer runtime deadline and teardown if init itself fails. PID 1 is not
deployment attestation. No Docker socket, privileged launcher, arbitrary
command input, shared Celery invocation or remote JobExecution is
introduced. Local namespace exit cannot attest remote SSH cessation.
OpenBao provider UAT, immutable inventory and scoped credentials remain
separate; no ENV cutover or VM operation.

### Supervised native facts projection candidate (#5552)

The disposable watchdog qualified at `9d8f6cb` (workflow 46228267540,
111 regressions, four native tests, three actual namespace scenarios)
and merged to temporary holding `4501e73` with identical tree. The
collector now composes the existing typed facts stream with supervised
native execution, fixed playbook name and limit. Incomplete facts,
non-successful outcome or supervisor denial cannot yield a review.
Only the network-disabled synthetic local fixture calls this primitive.
It uses the reviewed setup fact selection, without substituting missing
facts, and requires exact three-host projection, unchanged and false
full-preflight/execution authority, raw artifact suppression, and
independent successful namespace exit. Actual qualification pending.

Exact-head workflow 46228905848 on `a80c50e` passed focused lint,
format, typing, 112 regressions, real localhost JobExecution, all four
native lifecycle tests and three namespace watchdog cases. The new
combined facts fixture failed sanitized category 24. Pinned Ansible
Core 2.19.15 Linux hardware get_mount_facts excludes devices that do
not start with slash/backslash and do not contain `:/`; a container
root backed by overlay may therefore omit `/` from ansible_mounts.
This is a source-supported hypothesis, not the confirmed failing field.
The corrective QA observes only fixed first-denial categories (missing
unique root mount, other setup, recap, other event, terminal or native
supervisor); no fact values, raw events or exception details are logged.
Positive qualification still requires actual complete facts and all
prior assertions. No fallback, fabricated capacity or gate weakening.

Exact-head diagnostic workflow 46229725518 at `3e18808` confirmed
category 26: no unique root mount in actual setup output. All earlier
static, localhost, four lifecycle and three watchdog gates passed.
The container is now an explicit negative fixture, requiring exact
category 26, artifact suppression and clean outer namespace exit.
Positive qualification remains mandatory in a separate hosted disposable
Linux VM job with the same pinned Ansible toolchain, actual root mount,
private PID/mount/network namespaces, private tmpfs, non-root identity,
no capabilities and no-new-privileges. Root prepares only the local QA
namespace before dropping privilege; the actual application probe runs
non-root without network or inherited environment. Both jobs must pass;
no fabricated mounts or default capacity. The VM positive case is
not an OCI image attestation, and neither case is remote host UAT.
Executable requalification pending.

External source remains disabled; this is not an approved remote
launcher or proof of remote SSH cessation. The worker still requires
independent runtime/source/target admission, exact OpenBao inventory
and credentials, isolated runtime transport and an authenticated
bounded result handoff before canonical JobExecution integration.
No provider access, ENV relocation or VM mutation is introduced.

### Signed partial facts result handoff candidate (#5555)

The supervised facts candidate qualified at `85eaaa6` (46230256267,
112 regressions, four native tests, three watchdog cases, actual image
missing-root denial and complete isolated Linux VM facts) and merged to
temporary holding `d62a311` with identical tree. The new offline verifier
uses existing canonical statement and Ed25519 verification. A bounded
canonical wire binds the exact job UUID, attempt nonce, parameter,
source, worker, target and runtime evidence fingerprints to three
typed target facts and a short validity window. Only partial facts,
not full preflight or execution permission, may be returned.
No private key, raw output, provider I/O or JobExecution mutation is
introduced. The independently admitted caller still owns trusted key
selection, runtime identity, current scope, job locking and one-time
consumption; repeated verification alone does not prevent replay.
Signature verification is not remote SSH cessation or runtime proof.
Initial scoped workflow 46231144329 failed formatting only; exact Ruff
repair synchronized with the qualified Report credential holding
`a7889dc`, preserving all four jobs and the 16 Report regression cases.
Synthetic qualification pending.

### Independent result public-key receipt candidate (#5557)

Signed handoff verifier qualified at `5c1f124` (46231253935,
128 worker regression cases including 16 signed handoff cases,
16 Report cases and all actual scoped image/VM gates) and merged
to temporary holding `b2f3d05` with identical tree. The next
candidate uses the existing read-only runtime authority directory
and `runtime-root.pub` to authenticate a separate per-attempt
result public-key receipt. Exact job binding includes the current
measurement fingerprint; receipt and result validity cannot exceed
the supplied current measurement deadline. Root and result key
must differ, and the root/receipt are read again after verification.
No private signer, runtime key issuance, database commit, ENV
fallback, provider or remote call. Synthetic qualification pending.
The caller must independently resolve fresh canonical measurement
and scope under locks, then consume once. A signed receipt does
not prove live runtime or remote cessation; the existing review
job remains review-only. No admission or operation activation.

### Result attempt transaction guard candidate (#5559)

Independent key receipt qualified at `8410332` (46232293301,
138 worker regression cases plus 16 Report cases and all four
scoped jobs) and merged to holding `3edb8f2` with identical tree.
The private result attempt guard reserves a distinct unregistered
`automation_remote_preflight_facts` operation identity, exact
immutable parameter/attempt binding and a caller-owned read-committed
PostgreSQL row lock. It rejects review/apply jobs, wrong actor/task,
non-running or repeated attempts, cancellation, missing deadline,
existing result and changed payload. It does not authorize creation
or dispatch, authenticate runtime evidence, stage a result, mutate
a job, or commit. A dedicated disposable PostgreSQL fixture checks
lock contention and rejection of a fixture-written terminal row;
this is not yet actual atomic result/audit consumption. The future
transaction owner must revalidate current canonical authority, key,
binding and time under lock and prevent generic lifecycle bypass
before operation registration. No implicit extension of 60-second
measurement freshness to match 60-second Runner/75-second watchdog.
Executable qualification pending.

### Protected operation and atomic result staging candidate (#5559)

The attempt guard qualified at `6f5aff0` (46232961303: 156
focused tests, separate actual PostgreSQL contention/terminal
fixture PASS, 16 Report cases and four scoped jobs) and merged
to temporary holding `00f9d95` with identical tree.
The reserved operation now shares the existing domain lifecycle
fence: generic creation, dispatch, terminal/progress updates,
cancellation and stale recovery cannot bypass its future owner.
A private candidate staging helper reuses the row lock, independently
bound signature verifier, canonical terminal/progress helpers and
transactional Activity Audit. It stages only a partially-succeeded
facts result, bounded fingerprints and audit in the same transaction;
a savepoint rolls back partial staging on observed failure. It never
commits, registers, dispatches or resolves live authority. Synthetic
signed receipts and actual disposable PostgreSQL test commit, replay,
outer rollback, audit failure and receipt revocation. Production
canonical current-scope resolution, final transaction owner, concurrent
actual consumption, cancellation/recovery and independent runtime
admission remain outstanding. No result is full preflight, runtime
attestation, remote cessation or mutation permission.
Executable qualification pending.

### Concurrent signed-result consumption QA (#5559)

Private atomic staging qualified at `c486b9c` (46234263180:
156 focused tests, five actual PostgreSQL cases, 32 lifecycle
fence cases, 16 Report cases and all four scoped jobs) and merged
to temporary holding `6d88e3d` with identical tree. The new
PostgreSQL fixture requires actual concurrent signed-result staging
on independent database sessions. It confirms the second transaction
is blocked by the first via PostgreSQL `pg_blocking_pids`. If the
first commits, the second must reject the terminal attempt; if the
first rolls back, the second must accept. Both cases must leave
exactly one partial result and one audit-only activity. Receipt and
authority remain synthetic; no runtime admission or final current
canonical authority resolver is introduced. Executable qualification
pending. #5562 owns the separate source-only-to-admitted runtime
transition and preserves fingerprint-domain separation; no manual
connection enable or upstream source repin.

### Locked runtime preparation scope (#5562)

Concurrent result staging qualified at `fd53232` (46234853205:
seven actual PostgreSQL cases, 156 focused cases, 32 lifecycle
fence cases and 16 Report cases; four scoped jobs PASS) and
merged to temporary holding `0f6a0bd` with identical tree.
The source-only evaluator now retains exact bounded member identity
in a private preparation scope while preserving the existing public
activation intent and its fingerprint. The original enabled target
gate and source-only CLI output are unchanged. A private resolver
reuses current maker/checker request, acknowledgement, source-only
target and signed measurement readers under caller-owned transaction
locks, rechecks the scope after measurement, and derives a separate
non-authorizing preparation fingerprint and earliest expiry.
This avoids treating a manually enabled connection or historical
review target as admission. An independently reviewed admitted
runtime identity/transition, upstream acceptance, real measured
worker and scoped credential/material operation still must be
implemented and accepted. No connection enablement, provider read,
worker dispatch, result commit or mutation. Synthetic scope regression
and unchanged activation/currentness tests pending.

### Operation-specific credential replacement review (#5562/#5184/#5204)

Runtime preparation qualified at `5e67052` (46237213957:
168 focused, 102 activation/measurement/diagnostic, 32 fence,
16 Report, seven actual PostgreSQL cases and all four jobs)
and merged to temporary holding `7bf57dd` with identical tree.
The existing active-grant evaluator intentionally permits only
one current grant per actor/assignment; local approval rejects
the remote selector and the remote draft reader rejects active
remote revisions. The proposed pilot transition is atomic
replacement, not simultaneous grants or relaxed generic approval.
Review the complete three-host local-active/remote-draft pairs,
exact matching provider/host/version/reference scope, independent
checker permissions, latest revisions and any future overlapping
active window. Use existing grant, typed proof, independent SSH
trust and current runtime preparation readers. Final re-read must
return the same three pairs; bind the separate review fingerprint
and earliest expiry. This is review-only: no grant state is
changed. Future admission must independently accept source, EE,
target and operation, then atomically append remote active/local
retired revisions and audit under canonical locks, with a distinct
admitted currentness evaluator and revocation/recovery contract.
The old preparation fingerprint must not be relabelled as admitted
authority after its draft/local prerequisites change. External PR
#10 is still disabled and awaiting independent source review.
No material use, SSH, dispatch or mutation. Qualification pending.

### Initial replacement readback candidate (#5562)

Exact grant replacement review qualified at `16856cc`
(46239037091: 376 focused and seven actual PostgreSQL cases,
all four scoped jobs) and received independent PR approval
6101952379 by donibawono. Merged to holding `8ec6aa3`
with identical tree. Approval is review-only, not actual admission.
Use the canonical lifecycle value revoked (not a new retired enum).
A separate initial post-replacement consistency reader checks
the exact predecessor active/draft revisions and subsequent
revoked/active revisions under current row locks, immutable scope,
independent checker, current permissions, exact typed proof and
console trust, overlap and earliest expiry. It returns a distinct
non-authorizing readback fingerprint and does not revive the local
grant. The old review must originate from the same caller-owned
transaction; this helper cannot establish that provenance, audit
persistence, source acceptance or a continuing runtime identity.
The future admitted writer must supply that scope, stage all six
revisions and mandatory audit and roll back on any readback denial.
Synthetic regression pending; no actual revision writes, provider
access, execution or operation activation. External #10 remains
independently unaccepted.

## 4. End-to-end acceptance boundary

| Stage | Current review boundary | Required real UAT evidence |
| --- | --- | --- |
| Connection | Validated source registration / eligible same-ID edit | Fresh proof and stable canonical identity |
| Inventory | Registered host roles and local KV v2 review | Checked source-only preparation or independently enabled connection, exact 1+2 host scope, parser-qualified receipt |
| Access | Typed credential and SSH trust candidate | Independent provider authority, current version and host-key evidence |
| Worker | Historical signed review, disabled external source candidate | Independently admitted signed EE/runtime and fixed remote facts result |
| Preflight and Plan | Review-only committed gates | Current 8+2 gate evidence, immutable Plan, separate maker/checker approval |
| Run | Reservation/adoption primitives; native mutation dispatch not admitted | Authorized disposable target, change window, lock and one canonical Run |
| Verify and bind | Independent observer primitives | Real Kubernetes API, required health and canonical Cluster binding |
| Completion | #5172 stays blocked until all stages pass | Human acceptance, exact-head Developer Check and Full Admission |

Source-only and local historical review do not prove an actual remote run.
Do not request operator acceptance for a partial stage as if it were the
complete lifecycle. External source PR `OXY7O/kaori-operations#10` remains
subject to independent review and admission; the review-only candidate does
not grant a native execution caller.

## 5. Evidence to return

Capture the exact KAORI SHA, migration current/head, focused pytest
summary, first diagnostic blocker, and screenshot of the selected
workspace/Remote Preflight Review state. Do not send provider tokens,
private keys, credentials, signed authority payloads or host access
details in chat.

Actual remote facts, full technical preflight, Plan/Run, cluster
registration and recovery UAT remain blocked by independent authority,
signed EE/worker admission and approved disposable target. External
kaori-operations PR #10 is a disabled candidate. No review flag, source
QA or diagnostic result enables native remote execution or provisioning.


## Workspace visual review (#5157)

The shared Violet Hero now uses its canonical context card, with truthful
connection count, review mode and setup action. Connection selection is a
separate registry from lifecycle posture, inventory and execution history.
Source, technical/governance gate counts and review-only Plan occupy three
ordered status cards; remote review sits next to those cards. The full-width
host registry remains independently paginated. Provider inventory evidence
and cluster associations are peers below it. No new execution controls.

No Ansible connection is a normal onboarding state (Setup Required), not
a workspace authorization failure. A filtered zero result instead shows
No Matching Connections, retaining the canonical filter/footer. No
selected lifecycle detail is rendered without a selected connection.
The page remains permission-scoped, GET-only, and committed-state based.
Review all states on desktop and mobile, Violet light/dark, keyboard and
HTMX/no-JS; visual acceptance is pending.

Observed preceding operator evidence: 181 tests passed and one encrypted
OpenSSH fixture failed before reaching the credential qualifier because
the test environment lacked the optional bcrypt dependency. #5456 adds
that dependency to the existing development manifests. The earlier run
is still a failure, and must be repeated before claiming PASS.


## Tabbed workspace revision (#5157)

The shared server-owned Framed Workspace Tabs separate Overview,
Connections, Inventory, Lifecycle and Executions immediately below the
Hero. Overview is global committed counts, with no selected connection
or provider I/O; inventory and execution counts respect existing
permissions. The selected scope is carried by URL across operational
tabs and can be changed through the paginated Connections registry.
Review opens Lifecycle; host enrollment/edit/retirement returns to
Inventory. Only the selected tab renders; lifecycle retains technical
gate details and remote review evidence. Mutation is still not admitted.
No new execution workflow or migration. Validate empty/filtered
connections, permission-restricted totals, back/forward and direct URL,
tab selection, host pagination, responsive and dark-mode visual review.


## Capability-first estate revision (#5157)

The top-level automation workspace uses the same Content Tabs,
Operational Section Card and Resource Posture Grid components as Kubernetes
Tenant. Overview is unscoped estate totals, a profile catalog, bounded
source attention (latest five connections) and recent canonical job
activity (jobs.view required). Counts are registered records, not
readiness. Profiles exposes the current Kubernetes Lifecycle workspace
and noninteractive planned Linux Hosts, Middleware & Database and
Network Automation. The existing connection registry and Readiness &
Plan are nested profile views; old URLs remain valid. Inventory and
Runs & Evidence keep explicit selected connection scope. No new provider,
profile admission, mutation or migration is introduced. The current
read model still supports only the approved Ansible/Kubespray profile;
future profiles require their own admitted adapters and workstreams.


## Foundation-aligned navigation (#5157)

The integrated server-owned workspace menu precedes the shared Hero; both
are inside the same HTMX replacement boundary. Foundation #556 defines
Overview, Hosts, Inventories, Profiles, Patching, Plans, Runs, Schedules
and Compliance. Hosts and Inventories are grouped; Runs includes evidence.
Existing connection registry stays under Profiles; legacy lifecycle and
executions URLs remain valid. Patching (IA-10/#4802), Schedules (IA-11)
and Compliance (IA-12) are explicitly read-only roadmap pages, not empty
operational registries or execution admission. Before source registration,
all tabs retain navigation and Hero but show the same prerequisite blocker.
After registration, the profile catalog remains separate from Overview, with current Kubespray review and planned Linux
Hosts, Middleware & Database and Network profiles. Source registration
remains in Integrations. No new operation, provider or mutation authority.


### Shared Hero semantic pilot (#5398)

Infrastructure Automation uses the canonical execution-boundary status badge
`Not Admitted` with separate source-registration and independent approval
metrics. A registered source never grants execution authority. With an existing
connection, the Hero opens the exact Ansible registry using the shared
`Open Ansible Integrations` navigation action. Without a registered source,
the shared setup state on every tab owns registration; the Hero explains the
prerequisite. Check both states, keyboard focus, light/dark and phone layout
in DevContainer before protected admission.

### Independent activation acknowledgement (#5468)

The internal acknowledgement service binds an independent checker to the exact current activation request, rechecks both actors' explicit permissions and request currentness, and persists a separate audit event. It never enables runtime or grants execution/mutation authority. External admission and executable validation remain pending.

### Resumed credential replacement rehearsal (#5562 / PR #5568)

The independent source approval of OXY7O/kaori-operations#10 is recorded
at exact reviewed head `9e2ca3e636a0d088eddc195fefe8733f5eee979a`
(review 6102008293), with Source QA 46089804713 PASS and merge
`2159f02f5d73daeb38843bd3435984486225fae6`. This supersedes the older
pending-source-review statements above. The operation manifest remains
disabled; source acceptance is not execution authority.

Operations #11 was subsequently accepted source-only at
`db4986b20a0049c1b735669fa672c91e264b5376`, preserving the exact
tree of Doni-reviewed head `9d038c2d86487647ea831b0a0730dc8fe42b60fe`
and the content tested by Source QA 48776305862. The Application
review pin now uses that merged revision and the exact new read-only
playbook blob; the manifest, Ansible config and requirement blobs
remain unchanged. This replaces the earlier remote revision for
review only; evidence bound to the old remote revision must be
re-issued. No remote operation is enabled.

The rollback-only credential rehearsal at exact head
`5b55e4d9c48cc0d3e503216831e53217108d9ac5` passed all four scoped jobs
in run 46241015600 (Ruff/Pyright/focused contracts, isolated Linux VM,
real Celery/PostgreSQL localhost smoke, and worker image build). It was
deferred for internal OpenBao setup and is now resumed against the
current review baseline. Retain the exact two qualified source/test
blobs, the current baseline's other workflow checks, and the prior
additional rehearsal checks in the existing scoped workflow. Repeat
qualification on the synchronized head; historic evidence cannot
substitute for current CI.

The rehearsal always rolls back six append-only revisions, six
audit-only activities and their readback, including on failure.
Neither source approval nor a passing PostgreSQL rehearsal permits
a persistent credential transition, provider read, SSH, Run or
Kubernetes mutation. Actual admission requires a distinct continuing
runtime identity, real independent measurement/target authority,
authenticated transaction owner and disposable-host approval.

### Independently signed replacement rehearsal (#5562)

Proposed transition admission contract: the existing read-only authority
mount supplies a separate `transition-root.pub` and a canonical
`transition-<selector-sha256>.json` receipt. The signer must be independent
of maker/checker and the transition root must differ from the runtime
measurement root. Its exact selector binds the fixed source revision and
read-only operation, worker/runtime identity, request, preparation
(including measured EE), and all six predecessor policy revisions via
the canonical transition fingerprint. The signed approval includes
independent source acceptance and target authority references. Receipt
validity is bounded to 60 seconds and never exceeds the existing
preparation/measurement/grant deadline.

The separate internal independent-admission rehearsal derives the
predecessor review under the same canonical transaction locks, verifies
the signed receipt before SQL staging, rechecks it after mandatory audit
and replacement readback, and rolls back unconditionally. Missing,
changed, expired, or revoked receipt denies. The older local-only
rehearsal remains a rollback-only SQL qualification, not a bypass.
No issuer provisioning, production receipt, persistent grant change,
runtime dispatch, or mutation is introduced. A signed receipt is not
continuing runtime currentness or one-time consumption; those remain
mandatory before any committed transition. The new schema requires
independent architecture/security review.

### Post-replacement measurement continuity rehearsal (#5562)

Capture immutable exact request/acknowledgement/measurement evidence from
the freshly rederived predecessor preparation before staging. Recheck
the locked latest canonical ledgers, both actors' current permissions,
the original signed measurement receipt and earliest deadline after
replacement readback, without reinterpreting the former local-active /
remote-draft predicate as admitted currentness. Revoked acknowledgement,
changed actor or request, missing/changed measurement, and expiry deny
and roll back all six revisions and audit events. The 60-second
measurement policy is unchanged.

This snapshot is transaction-local, not persistent continuing authority.
Actual admitted runtime lifecycle, durable revocation and one-time
consumption across transaction boundaries, and the independent authority
issuer remain unimplemented. Tests exercise synthetic ledger and
measurement drift and PostgreSQL rollback; actual remote host execution
remains prohibited until separately admitted.

### Transaction-owned one-time consumption candidate (#5562)

Lock the exact existing activation request row before checking a
consumption marker keyed by the request fingerprint, not the reissuable
receipt fingerprint. Stage the redacted transition, receipt, measurement,
replacement and earliest-deadline correlation in the canonical AuditEvent
ledger within the same transaction after SQL/audit/readback. Any prior
marker for that request denies, even if malformed or carrying a different
receipt. Recheck receipt and measurement after marker flush. Rehearsal
always rolls back, including the marker. A disposable PostgreSQL test
commits only a synthetic marker and proves subsequent requests with the
same fingerprint (including a reissued receipt) deny; grants are unchanged.

The marker is a candidate secondary replay fence, not durable admission
by itself. Audit retention, canonical revision ancestry, concurrent
consumption, independent revocation and continuing admitted currentness
must be qualified before a permanent grant transition. No new migration,
issuer, task, provider access or live execution is introduced.

## Worker artifact qualification checkpoint (#6394)

A source-only diagnostic returning `ee_digest_unqualified` with a null committed
EE digest is an artifact prerequisite, not SSH or RBAC failure. Do not install
Docker inside the Dev Container merely to satisfy it, set a synthetic digest,
enable the connection, remove registered hosts, or bypass dependent
configuration revision guards.

The issue-scoped Ansible Worker Pilot Preflight on
`kaori/issue-6394-worker-artifact-qualification` reuses the existing isolated
worker image build, non-root identity, native callback and watchdog checks,
and the canonical CI toolchain for HIGH/CRITICAL fixable vulnerability scan
and SPDX SBOM. It separately checks the exact reviewed Kubernetes profile
`63db48309cbb6d261c27cf54f60bfe885a21f770`; the existing immutable localhost
pilot source remains unchanged. It retains the actual tested Docker archive,
SBOM, checksums and unsigned candidate JSON as a short-lived (three-day)
Actions artifact. The candidate JSON records the image **configuration ID**,
not the registry manifest digest. This workflow has contents-read permission
only and does not publish an image or admit execution.

Review all jobs on the exact source/run attempt, not just the artifact upload.
The proposed separate worker package `ghcr.io/oxy7o/kaori-automation-worker`
requires confirmed organization package policy and separately reviewed
publication authority. Publication must independently verify the exact
candidate, registry manifest digest, signature, SBOM and provenance; a rebuilt
image is a different candidate and must repeat qualification. A short-lived
Actions artifact is not durable registry evidence. If it expires, qualify a new
candidate. Do not use the Application RC digest, archive checksum or Docker
configuration ID as an EE digest. The exact isolated PostgreSQL activation
cases remain required under the existing CI fixture.

After artifact publication and independent verification, use governed
configuration revision (#5453) to bind the verified manifest digest while
preserving connection/host identity and history. Independent deployment
measurement (#5471), provider inventory, credentials, SSH trust and runtime
activation remain separate gates. No target SSH, provider material access,
runtime activation or Kubernetes mutation is authorized by #6394.

The later dedicated publication lane on `kaori/worker-image-build` uses
`worker-public-publish` as its CI environment, not a Development runtime.
Run `50623529474` at `060a461cd4c090b7166b43b016cdef51f984f022` reports
successful package publication and signature/provenance/SPDX verification for
`ghcr.io/oxy7o/kaori-automation-worker@sha256:b79850ba3ca9516a14812f90178a13800321b96655a40e52a9a9834b255fea67`,
which matches the current committed portable worker pin. The disposable
supervised facts and real Celery/PostgreSQL smoke jobs were skipped on that
run; do not equate publication with runtime qualification. The publisher
reports no package visibility or deployment changes. The host checks cache
presence before private lifecycle preparation; use the exact independently
verified registry digest. No publication, package visibility change or
execution enablement is needed to reinstall an existing approved image.

## Initial EE reference after host registration (#6396)

For a checked, disabled, non-production source-only connection with registered
host assignments and no access binding, trust revision, credential scope target,
inventory receipt, job, integration binding, reservation or extra operational
metadata, Configure Connection permits only the first EE digest reference.
All identity and source fields are locked, and Validate Source uses the existing
actor-bound proof. The locked write rechecks the same eligibility and archives
the previous configuration. No host rows or assignments are changed. Any
existing digest on a dependent connection, or additional operational evidence,
requires separately governed revision work under #5453.

A narrow local Development exception under #5453 also permits the first EE
reference after exactly one successful terminal offline Ansible inventory
parser review of the current OpenBao receipt. The parser result and job
parameter fingerprint must bind the same historically aligned document.
Any other job, receipt drift, existing EE reference, binding, active claim,
credential or trust record continues to block the revision. The exact
connection identity and actor-bound Git proof remain required; the write
locks and rechecks the connection and dependent records, archives the
original configuration, and preserves the receipt and job unchanged.
No execution permission or runtime qualification is granted.

Use only the independently verified registry manifest digest after publication.
A saved reference is not evidence of registry provenance, measured runtime or
execution admission. Never use a synthetic digest to move a diagnostic gate.


### Pilot access evidence in Plans (#4801)

Infrastructure Automation → Plans → selected three-host connection displays
committed host access references matching the current host revision, the signed-in
principal's current local and remote credential grant records, and the latest SSH
trust record. It requires inventory and credential-view/use permissions. The
projection is read-only and does not expose provider paths, fingerprints or keys.
Record presence is not provider currentness, credential proof, SSH trust or Run
admission. Existing independent evidence and execution gates remain authoritative.

### Plans visual refinement (#5157 / #4801)

Reuse the existing compact resource posture grid for current host references,
principal-scoped draft/active credential records and active SSH trust records.
These are counts of committed records, not qualification or execution readiness.
Retain the precise row statuses, including missing, draft, expired and review
required. Group the fixed eight technical and two governance gates into Source
& Target, Technical Evidence and Execution Governance with observed ready/total
counts. Preserve all gate reasons and the first unmet requirement. Present source,
remote review and Plan as separate shared operational cards; remote receipt
visibility still requires Jobs view permission, and access evidence retains its
existing permission boundary. No provider, source, worker, authorization or
execution policy changes. Review desktop and mobile, both themes, accessible
row-group headings, all gate reasons and no horizontal page overflow.

### Authenticated local credential draft requests (#6408 / #4801)

In the existing explicitly opted-in development security review, an operator
with explicit Access administration and automation credential permissions can
request a 60-minute local or remote draft for their own principal from the
selected pilot host row in Plans. Each POST is CSRF-protected, binds the
selected host/reference revision through an opaque stale-selection digest,
and delegates to the existing exact source-only writer with a fresh PostgreSQL
transaction and locked permissions. Overlapping current records for the same
principal/host/operation are rejected under the existing transaction lock.
Draft creation commits the canonical grant and mandatory audit; it never
approves a grant, retrieves credentials, establishes SSH trust or enables the
connection. Unexpired local drafts appear in the existing Work Inbox for an
independent active Local Database Super Admin with the explicitly assigned
checker permissions. Open **Review Credentials** to reach the current
connection's Access Checker; the Inbox groups requests by connection, does
not create another approval record, and removes expired/decided drafts.
Remote-operation drafts are never approval work. The existing writer and
source-only currentness reader requalify the Super Admin checker; an ordinary
Access administrator cannot approve the local pilot draft. This does not
substitute issuer evidence, SSH trust, runtime admission or Plan approval. Independent credential proof, issuer, trust and runtime admission
remain required. No default enablement or production route availability.

### Source-only independent access preparation (#5184 / #5185)

The local source-only approval and console-record services reuse the existing
canonical writers, explicit development PostgreSQL transaction boundary,
independent typed credential proof and console signature. The connection
remains disabled; the local grant is active only as a canonical approved
local-operation record, the remote grant remains draft. Default enabled-only
readers are unchanged. Source-only target review and credential replacement
rehearsal use the distinct preparation reader; the replacement still rolls
back. Do not manually enable the connection or generate fixture authority.
No public checker entrypoint or real independent issuer/console ceremony
is supplied by this increment. Use only the reviewed authenticated
service caller and independently issued evidence; absent evidence denies.
Reissue activation requests against the new preparation fingerprint.

### Authenticated Access Checker (#5184 / #5185)

The local Plans Access Checker link lists only exact current local-operation
records for other principals in the selected disabled connection. Sign in
as the independent checker (explicit existing Access administration,
inventory, integration and secret-view permissions); POST requires a fresh
KAORI sign-in within the existing five-minute admission window and CSRF.
This is KAORI session recency, not upstream password reauthentication.
Approve the local draft only after independent typed issuer proof exists;
record console trust only after the approved local grant is requalified
and the independently signed console artifact exists. Neither action
accepts actor IDs or proof from the browser. The writer rechecks canonical
revisions, scope, roles and audit before commit. Source-only preparation
remains non-executable. No synthetic issuer or console artifact is supplied.

### Local Credential Issuer Preparation (#5245)

On the native Development profile, the operator opens **Kubespray →
Readiness & Plan → OpenBao Issuer Setup → Request Setup Review**. The
request is scoped to the selected local connection and configured OpenBao
deployment. The sole active Local Database Super Admin receives an Inbox
item and opens the same modal to approve. A setup request expires **24
hours after submission**; approval does not extend this deadline.
Expiry, a changed administrative account/role, or a no-longer-current
verified receipt removes the action from Inbox and the modal. Inbox
history is retained with the current reason; a fresh request is needed.
An administrative edit remains invalidating even if the role is later
restored. X300 uses the account `super`
because it holds that role, not because its username is special. The
requester cannot approve their own request. Kubespray Plan acknowledgement
likewise requires a separate active Local Database Super Admin with the
existing explicit Plan permissions. A decision no longer qualifies if the
checker loses that authority. Approval records the review
only: it does not sign the JSON, enroll an issuer, or admit a Run.
After independently signed evidence has been installed, the Super Admin
selects **Verify Receipt and Notify Requester**. KAORI only notifies the
requester of verification after the pinned receipt passes and its signed
owner/checker identities match the approved requester and Super Admin; a
failed check keeps the request approved but unverified. The requester may
recheck installed evidence in the modal without changing authority.

For initial setup, the deployment operator selects the existing internal
OpenBao inventory in the local Automation Review process with
`KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID`,
`KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT` and
`KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT`. Use the exact approved
Development scope; do not set global defaults or change the provider record.
These selectors check metadata only and do not grant provider access.

Provision the independently approved public root pin and current
`deployment-<deployment_ref>.json` through the deployment-owned read-only
authority mount. The portable X300 adapter accepts an existing local
Docker volume named `<project>-issuer-authority` with label
`org.kaori.issuer-authority.project=<project>` and no driver options.
It mounts the volume read-only in the workspace and dedicated automation
worker only; the normal container startup never creates or populates it.
In the ordinary POSIX host fresh-install flow (including WSL), the private
setup terminal prepares the Ed25519 signing pair for this checkout and stages
only the public pin before starting the installation. The deployment admin
retains the protected `root.key` in `~/.kaori-deployment-signers/<checkout-identity>/`,
outside Git, OpenBao and runtime volumes. Keep that directory when clearing
application data. A new installation of the same checkout reuses this custody;
starting an existing installation does not create a signer. This step prepares
the signer only. A current signed deployment receipt is still required.

For separately managed signers, the deployment operator or authenticated
deployment pipeline can stage the public pin once with
`python3 .devcontainer/initialize-portable.py --stage-issuer-root ROOT_PUB APPROVED_SHA256`.
Supply the raw Ed25519 public key as 64 lowercase hex characters and the
independently approved SHA-256 of the decoded 32 public bytes. Do not obtain
the expected digest from the same untrusted handoff as the file. The installer
targets only the current checkout's volume, refuses a different existing pin,
and never receives the signing private key. When deployment publishes the signed
receipt, follow the reviewed local resume flow to pick up the mount. Day-to-day
KAORI users do not upload signing pins from the SSH request screen. Neither this
pin nor the receipt is the separate dual approval for SSH credential import. The application still validates ownership, read-only filesystem
flags, and the receipts independently. The verifier can prepare/check the canonical public
handoff; it does not sign or install it. See the
[authority contract](../architecture/ansible-ssh-access-reference-review-v1.md#native-provider-key-and-independent-receipt-resolution)
for receipt naming, trust, expiry and publication requirements.

The public receipt publisher consumes the current issuer setup review, not
the SSH import review. An approved request must name an active requester
and an independent reviewer. The installer checkpoint reads only public
metadata for the fixed Transit issuer and checks the OpenBao cluster before
and after. Receipt preparation rechecks the review and target, then binds
the canonical payload to that exact issuer, two actor IDs and the approval
deadline. The deployment-side signer must match the already-pinned public
key, then verifies its own signed envelope before returning public bytes.
The isolated installer can now stage the exact signed envelope on the
deployment authority volume and read it back using the same signature
verifier as KAORI. An existing different receipt is never overwritten.
On the exact installed portable checkout, the deployment host (not the
requesting operator) runs
`python3 .devcontainer/initialize-portable.py --publish-approved-issuer CONNECTION_ID`
after the current issuer review is approved. This one-shot action verifies
native registration, reads public metadata using a temporary checkpoint job,
signs on the host, publishes to the exact authority volume, and checks the
receipt again through KAORI's read-only runtime mount. No public payload
download, key upload, or OpenBao operator token is required for the UI roles.
The action does not approve the request or mutate SSH, and an unsuccessful
check must not be treated as verified. Automatic dispatch on the approval
event and fresh-install UI acceptance remain separate integration steps.

The Kubespray modal selects the configured deployment automatically.
The separately protected enrollment surface is distinct from Setup Review. A missing scope
and a missing/unverified receipt are separate blockers. Do not repair
either with fixture data or by changing database records directly.
After the request is verified, use **Continue to Issuer Enrollment** in
the setup review to open the existing enrollment surface for the exact
configured Development scope. KAORI only offers this action when the
persisted role has applicable permissions and the independent receipt
remains current. If the entry is unavailable, resolve the configured
scope or explicit Access permissions without repeating the verified setup.
The enrollment surface rechecks current authority and scoped grants;
an enrollment denial returns the refreshed authorized view when the
receipt remains current, not an unsigned setup request.

After assigning the explicit, applicable issuer permissions in Access,
each designated owner/checker who is also an authorized Access administrator
can request the grant for their own role; the other administrator must
approve it. The approver must differ from both requester and subject.
If either account lacks administrative authority, use the designated Access
administrators instead. Generic administrative access alone does not supply
the explicit issuer permissions.

Use **KAORI: Flask (HTTPS)** in VS Code for inventory,
enrollment, and issuer review. The ordinary Flask Debug and Auto Reload
profiles do not enable automation review. After a workspace recreation, the launcher can create a fresh local-only
self-signed pair if both files are absent; this is not browser trust admission.
For trusted browser review, the deployment operator provisions
`~/.config/kaori/dev-tls/localhost.crt` and `localhost.key` in the Dev
Container user's home, outside Git, with the key readable only by that
user. The certificate must cover `localhost` and be issued by a CA that
the browser already trusts. This is the web TLS key, not the issuer or
deployment signing key. Open `https://localhost:5443` using the private
VS Code forwarded port. The profile binds to loopback and does not fall
back to HTTP. Do not proceed through a browser certificate warning.

The HTTPS profile reloads changed Python, templates and existing frontend
assets. A visible application tab follows the new process automatically
unless a form has been edited or a dialog or request is active. The
reloader uses the existing Compose session configuration; it does not
extend login or recent-verification requirements.

To enable the optional inventory approval flow on that same profile, set
`KAORI_LOCAL_INVENTORY_PROVIDER_ID` and
`KAORI_LOCAL_INVENTORY_KV_MOUNT=kaori-automation` in
`.vscode/automation-inventory-review.local.env`. The file is ignored by
Git and may be absent for issuer and host-access review. Never put
credentials or keys in it. Inventory review does not install a policy,
publish inventory, or run Kubespray.

The independently designated owner requests enrollment with the approved
transient inspection token over HTTPS. The local deployment operator should
first prepare separate bounded non-root inspection tokens (only token
self-lookup and read of the exact enrolled Transit key metadata), so the
ten-minute challenge is not issued before the operator is ready. No inspection
token may sign, access credential material, or be persisted by KAORI.
When the original installer token has been retired, never reactivate it or
ask an ordinary KAORI user for a root token. On the existing portable native
Development target, the independent custodian may run
`python3 scripts/devcontainer/portable_issuer_recovery.py --project <existing-project> --connection <connection-id> --mode inspect --prepare-only`
to qualify the exact scope, signed receipt, independent Access grants and
read-only mounted authority without recovery or provider mutation. Remove
`--prepare-only` only for a separately authorized private ceremony. Reuse the
existing recovery operator password and three distinct original recovery shares.
The recovered root prepares two distinct non-renewable, 15-minute orphan
inspection tokens with exact read-only policy and is retired before their
private display. No token is printed through normal application or Docker logs.
The owner uses the appropriate token for the existing enrollment form.

Once exactly one unexpired committed challenge exists, repeat the same isolated
operator command with `--mode sign` and the explicit challenge confirmation.
A separate bounded quorum signs only that canonical possession statement with
the existing exact key version; the generated root is retired before the public
versioned proof is displayed. This preserves separation of native provider and
deployment custody. The checker must independently approve; neither command
creates an issuer decision, new signing key, or execution authority. The local
qualification ceremony is not the stable customer-facing enrollment workflow.

In the private operator terminal, run
`python3 .devcontainer/initialize-portable.py --publish-pending-issuer-custody <connection-id>`.
It re-reads the unique committed current challenge and prints the canonical
possession statement as Base64 for the independent provider operator to sign
with the existing exact native Transit key version. Supply that native
versioned signature to the private terminal; the isolated publisher qualifies
it against the current signed deployment evidence and committed public key.
The independent deployment operator confirms the exact challenge before using
the existing host-side signing custody. Only public, independently signed
custody bytes reach the qualified authority volume, written once and verified
by readback. No new signing key or provider mutation is performed by this
publisher. The designated checker submits the same native versioned signature
and their own bounded inspection token over HTTPS before the challenge expires. No token or
signature is echoed or persisted by the form; the existing service
commits only canonical lifecycle evidence and audit. Real independent
deployment, custody, typed credential version and SSH console evidence
are still required. The local revoker grant is separately approved for the designated checker.
A revoked draft invalidates its pending challenge; a new enrollment
must use the existing canonical lifecycle and key history constraints.
The local withdrawal action requires the same selected internal scope and
current receipt; the existing internal issuer revocation service retains
its broader unavailable-provider revocation behavior. Do not substitute
fixture authority.

### Runtime request and independent authority handoff (#5466 / #5562 / #4799)

From Plans, open Runtime Preparation after completing actual local grant,
remote draft and signed console trust for every pilot host. Both existing
local review flags and the exact disabled connection are required. The
authenticated maker requests the current source/inventory/access selector.
A separate authenticated Local Database Super Admin with explicitly assigned
checker and runtime permissions reviews and acknowledges the current request.
Once recorded, an unexpired independent request appears in that Super Admin's
Work Inbox as **Review Runtime**. This bounded, read-only projection shows
committed pending work only; opening the existing Runtime Preparation route
requalifies current inventory/access evidence under the security transaction.
A recorded acknowledgement or withdrawal removes the work item. No second
approval ledger, provider I/O, raw handoff output or runtime authority is created.
Both actors must retain explicit existing permissions and a fresh KAORI
sign-in. If the checker loses this authority, the acknowledgement is no longer
current. The page distinguishes missing access preparation, pending independent
review, expired/stale request windows and current authority handoff, without
presenting an acknowledgement as execution admission. Technical handoff details
remain collapsed unless explicitly opened by an authorized participant. Request and acknowledgement expire according to their existing
bounded windows; a participant may withdraw the acknowledgement. The
server rederives the selection under the existing transaction lock before
committing. The handoff shows only requalified current request and
acknowledgement to the two participants, for independent worker measurement
and admission. It is not a receipt or a permit. Worker/runtime identities
and signing authority come from the deployment-owned independent process,
not the browser. Never dispatch using the handoff alone. No connection
enablement, credential material or SSH execution is implemented here.


### Agreed operator flow: Kubernetes Lifecycle UI

The daily path stays inside Kubernetes Lifecycle: select registered targets,
review credential and SSH trust status, obtain committed worker preflight,
generate a review-only Plan, get independent approval, and launch from the UI
only after exact Run admission. Provisioning success requires independent API
readback of all three Ready nodes and a committed Cluster binding. Runner
success alone is not acceptance. An ambiguous result must not be retried
automatically.

OpenBao issuer enrollment and the operator-issued deployment receipt are
separate onboarding work. The app resolves the configured receipt, but the
independent deployment authority retains its signing key. Routine Runs do not
require DevContainer, SSH, editing inventory, or copying JSON. Authorizations
still expire and must be requalified when scope or evidence changes.

Plans uses the existing CSRF-protected review-only dispatcher and returns
to the same selected lifecycle connection. No new Apply route is provided.


### Current worker/EE measurement input qualification (#6460)

The protected Development operator command
`python3 .devcontainer/initialize-portable.py --qualify-worker-measurement 2`
connects the existing registered reviewer ledger read, independent registry
provenance for the installed worker and the separately accepted selected EE,
and the paired read-only Docker observer. It accepts only the exact current
source-only activation request and acknowledgement, rechecks both before
controller input preparation, and verifies the remote source from its
existing read-only/no-copy mount. A missing or expired current ledger returns
`CURRENT_MEASUREMENT_INPUTS=NOT_QUALIFIED` without invoking the role producers.
A successful qualification yields an unsigned transient controller candidate;
it is not a native signature, published receipt, runtime activation, host
access, Remote Preflight execution, or Apply authorization. No recovery,
provider credential material, image pull, worker restart, or source transition
is needed for this qualification. A changed source, ledger, digest, proof,
observation, or deadline fails closed.


### Guarded measurement delivery (#6460)

The distinct protected operator action
`python3 .devcontainer/initialize-portable.py --deliver-worker-measurement 2`
is deployment-only, requires explicit exact Development deployment authorization,
and cannot qualify or create a missing or expired maker/checker ledger. The
reviewer independently reconstructs the complete measurement from authenticated
worker and EE registry proofs, the observation and current canonical ledger,
then authorizes the exact statement and delivery under separate challenges.
The custody job mounts only the existing measurement purpose identity and
native CA; it authenticates using the existing JWT/Transit client and signs
only that authorized current statement. The root-only writer receives public
proofs/signature and the exact existing read-write authority volume, not a
provider identity, role key, database credential or Docker socket. For each
write/readback decision it requests fresh protected ledger and paired runtime
readback through the supervisor and compares with the original statement.
Currentness failure refuses the write or revokes only the exact new candidate.
No root provisioning, grant, worker restart, remote SSH or execution is
authorized by evidence delivery.


### Independent Runtime Admission and Credential Transition custody (#5562)

A separately authorized one-time Development deployment uses
`python3 .devcontainer/initialize-portable.py --prepare-runtime-authority`
from the exact clean holding source. It creates only the distinct admission
and transition RSA JWT workload identities, nonexportable native Transit
purpose keys and exact policy paths in a separate mount, using one existing
private native recovery quorum. The historical review and measurement
custody/intake, keys, policies and mounts remain unchanged. Recovery returns
only public pins after temporary root retirement. The supervisor authenticates
each new role independently, checks metadata and cross-purpose denial, and
appends the two public roots to the already mounted authority volume; the
root writer has no private keys or provider access. Both existing read-only
consumers must read back exactly all four public pins. No signature,
credential grant or replacement, source enablement, runtime transition,
remote host access, worker refresh or execution is authorized here.
Partial preparation or existing roots refuse; never rerun recovery blindly.


If native provisioning and two public roots were already installed but the
last consumer readback was interrupted, do not run provisioning again.
Use the noninteractive protected read-only recovery check
`python3 .devcontainer/initialize-portable.py --observe-runtime-authority`.
It validates both protected public handoffs (including source ancestry and
exact distinct pins), then reads four exact public pins from both existing
read-only consumers. No identity mount, native provider access, write,
signing or new recovery quorum is involved. An incomplete or mismatched root
set still fails closed; do not infer success from file presence alone.


### Technical witness custody preparation (#4800)

This is a candidate **deployment-operator-only** Development migration, not a
standard user workflow or a live deployment claim. The explicitly approved
private installer action prepares six independently scoped native workload
identities and nonexportable Transit keys: appointment, DNS policy, DNS
resolution, network path, privilege eligibility and independent clock. It
uses the existing native operator recovery boundary once, only when all exact
new paths are absent. Existing review, measurement, admission and transition
custody is preserved. The recovery receives public enrollment data only; the
six native readback children each carry one identity and the immutable public
receipt. A completed matching historical handoff is verified without repeating
root recovery. Missing, partial, expired preparation or differing native pin
is a hold, not a request to reenter recovery credentials. There is no automatic
retry or application attachment.

This candidate is not an observer or provider installation. Actual independent
provider source registrations, signed owner appointment and DNS policy,
immutable role mounts, current readback and the governed read-only combined
attempt remain separate acceptance requirements. Missing independent sources
remain Unknown. This does not admit Full Preflight, material use, Plan, Apply,
or a release. The ordinary product workflow must expose a clear status and
next action through KAORI, never ask users to paste signatures or tokens,
operate the native recovery CLI, or interpret infrastructure internals.
A stable distribution requires a separately verified installed-product
adapter rather than relying on the VS Code Development migration.

### Combined independent runtime decision evidence (#5562, #4799)

The explicit, deployment-authorized Development action
`python3 .devcontainer/initialize-portable.py --deliver-runtime-evidence 2`
is the measurement + paired decision evidence path. It requires the existing
current maker request, independent checker acknowledgement, currently valid
SSH/credential/trust evidence, exact worker and selected EE, and all four
already provisioned public roots. It first delivers the independently signed
measurement. A distinct reviewer challenge binds the DB-only reader to the
exact measured runtime, request and receipt fingerprint. Both canonical
preparation and three-host credential transition review must agree in a
read-committed transaction that rolls back. Only the redacted selectors leave
that reader. The separate appointed reviewer verifies the exact read-only source
and authorizes each exact statement and delivery. Admission and transition use
distinct native workload policies and Transit keys; the disconnected root
writer stages both signed receipts and performs fresh independent predecessor
readback before and after publication. It refuses drift, missing authority or
expiry and rolls back only newly installed exact evidence if final currentness
fails. It never extends the existing 60-second measurement limit. Receipt
delivery alone provides no credential replacement commit, runtime operation,
SSH material use, Remote Preflight execution, or Kubespray Apply authorization.
The final live activation/consumption path remains a distinct governed action.


### Paired activation transaction and post-replacement currentness

The independent runtime admission and credential-transition receipts must have
different issuers, equal signed source/target authority references, matching
validity, and the same locked predecessor preparation. The private paired
transaction stages the one-use runtime ledger, one inert facts attempt, all
three local-revoked/remote-active revision pairs, mandatory audit and a
separate post-replacement target fingerprint together. A missing or changed
receipt, source, inventory, assignment, trust, or audit aborts the savepoint.
No connection enable flag changes and no dispatch occur.

The checkpoint contains only redacted predecessor identities and fingerprints,
not credential material. A post-replacement reader in a fresh transaction
revalidates the original request/acknowledgement and measurement, both signed
receipts, the exact replacement, current inventory/source, one-use markers and
the canonical job binding. It does not reapply the invalidated local-active
predicate. The facts start and result candidate paths can explicitly require
that paired checkpoint; start still requires exact independent result-key
possession and result intake still records only partial facts. Terminal
readback is permitted only for the exact just-staged result fingerprint.

These are unregistered domain transaction candidates, not a live operator or
worker launch path. AuditEvent hot cleanup remains disallowed by the existing
archive-only contract. A separately authorized deployment owner must connect
protected result-key delivery, worker launch/cessation and safe recovery
before committing live replacement or dispatching. No automatic renewal,
credential access, SSH, full preflight, mutation or Kubespray Apply is implied.


### Worker-owned result key and isolated result protocol

The fixed authenticated reviewer/result-read transport resolves the queued or
started attempt only from the exact paired checkpoint and immutable measurement.
The disposable worker generates one ephemeral Ed25519 result key internally;
its public offer proves possession against the exact checkpoint, job, task and
isolated launch challenge. Independent reviewer proofs authorize the narrow
result-key statement and delivery. Existing OpenBao measurement custody signs
with the installed runtime root; the separate root writer installs only the
exact create-only public receipt. Neither private key nor credential material
crosses that pipe. A stale receipt, mismatched key, task, launch, or source
denies the flow.

The fixed worker handshake waits for the verified public receipt, emits an
exact start proof, and waits for independently confirmed committed start
before the fixed facts collector. The worker uses pinned source and strict
ephemeral SSH input contexts, replaces its environment, signs at most one
partial facts result and releases the key. The existing bounded non-root PID
namespace watchdog enforces local teardown. An independently observed
local removal with distinct observer/reviewer proofs can stage a one-way
failed/expired job outcome; remote cessation is explicitly not verified,
no automatic retry or credential-grant restoration is authorized.

The source has no live remote entrypoint. The pinned worker image is qualified
with a network-disabled synthetic handshake and namespace success, denied and
timeout cases; native OpenBao receipt signing is separately qualified with a
disposable provider. A protected deployment owner still must provide the
actual scoped credential-material broker, exact production worker launch
network boundary, current operator transaction transport and authorized
live read-only dispatch before any remote host connection. No new root,
recovery, live signing, grant activation, execution or Apply is implied.


### Scoped SSH material broker and committed use intent

The post-start material operator revalidates the committed paired checkpoint,
the exact current job/start proof, all three active remote revision pairs,
current issuer/version proof and independent console evidence. It derives the
single enrolled credential representation and the exact three endpoint/public
host-key records from locked canonical rows. A one-use material audit marker
binds the job, checkpoint, start, plan hash, path hash and version, giving no
authority by itself. The protected reviewer must confirm the committed marker
and current plan, and attest it to the isolated worker. No private key, token,
raw credential path or host address is written to ordinary audit.

The independent provider installer plan uses one separate scoped JWT service
identity and a native service-token issuer that cannot read credential data or
renew itself. Only the exact version child role is available. The child policy
requires the explicit version parameter and allows only the matching value,
with exact metadata/data paths plus self-lookup, capabilities and revocation.
The parent has a 120-second explicit maximum TTL (native JWT service login reports renewable, but the exact ACL denies renewal); child nonrenewable validity
is at most 60 seconds and is further reduced to the current signed deadline.
The qualified parent is revoked in every exit path; its non-orphan child must
also become inaccessible. Any uncertain retirement fails closed. The fixed worker protocol requests a fresh challenge-correlated reviewer proof before each native check, rather than replaying a previous authorization. The worker
acquires material in memory using the existing native exact-version reader,
rechecks the independently authorized plan before the data read, retires the
tokens, and passes the resulting three exact SSH targets only into its private
collection context. No token or key is serialized to the result or UI.

OpenBao 2.7.3 native disposable qualification exercises the exact-version ACL,
including omitted and wrong versions, the separately scoped JWT broker,
denial of direct parent data access/renewal, explicit child issuance and
retirement. The existing signed deployment and immutable version evidence
must remain current. No actual provider policy, role, credential read or
VM contact is implied by the fixture. Actual restricted network attachment
and deployment transaction/launch owner remain separately admitted work;
no generic enable flag, retry or Apply is added.


### Separate measurement freshness and one-use result attempt (#5562)

The original signed runtime measurement must be fresh at the complete atomic
paired activation and remains limited to 60 seconds. The two independently
signed version-2 runtime decisions authorize the same exact read-only attempt
intent. Fresh atomic consumption binds that intent, both receipt fingerprints,
canonical persisted scope and exact job/task/launch identities. The maximum
new attempt duration is 90 seconds from consumption, clipped to all signed
and current authority deadlines. An older signed 60-second intent cannot
be upgraded through replay. Individual reviewer/observer role proofs remain
limited to 60 seconds; historical measurement verification is evidence of
that consumed attempt only, never authorization to create a new activation.
Every subsequent independent reader and owner transaction requalifies current
source, exact membership, actor, native pins, credential/version/trust policy,
job and signed receipt. Failure or revocation denies use; material remains
private and no full execution or Kubespray Apply permission is created.

The disposable result network namespace is default-deny during prewarming;
its bounded process lifecycle is separate from the exact active material
allowlist. The owner activates it once only after committed material-plan
readback. The kernel allows exactly the OpenBao endpoint and three reviewed
SSH endpoint/port pairs, with both an absolute UTC cutoff rounded down from
the plan deadline and per-element kernel timeout. Both incoming and outgoing
traffic are subject to the cutoff and default-drop chains. No controller
retry or late pipe event may refresh the allowlist. A live gate process does
not prove current access after expiry, and local teardown is not proof of
remote process cessation. The unqualified watchdog default is unchanged;
a valid consumed attempt alone may opt into its exact remaining bounded
watchdog window.

Qualification of the source candidate uses disposable PostgreSQL and OpenBao
with isolated native custodian and root-only writer roles, exact guarded
receipt readback, native broker and three disposable SSH/Ansible facts
targets. Inventory/typed provider proof and some observer/registry inputs
remain fixture representations, not X300 production evidence. The kernel
fixture separately verifies the exact four allowed endpoints, denial of
others and reactivation, and automatic denial of all four on expiry even
while the namespace is still alive. These are Development source checks,
not deployment approval or official staging/production admission.

#### Renewal history and refusal diagnostics

Credential policies and revisions retain their immutable history. The
protected credential readers lock the complete exact principal/assignment
cohort in stable 64-row transport pages, then lock each page's actual latest revisions
using a set-based lookup. Any missing, inconsistent, malformed or ambiguous
latest record refuses. The 32-record relevance bound applies to still
unexpired active/draft intervals (including future intervals), not the
number of expired historical records. Existing remote-active, overlapping
grant, duplicate-current, maker/checker, exact target, proof and expiry
checks remain independent. No history is deleted or silently skipped.

The relevance maximum stays 32 independently of the transport page size.
Explicit permission qualification locks only the current account-state and
role identity columns, the active role row, and actual permission membership
rows; unrelated eager ORM relationship loading is not evidence. The
post-replacement reader locks the two exact targets and two exact predecessor
revisions in two bounded set-based reads, refusing any missing or ambiguous
row. Each independent initial, final, precommit and postcommit pass remains
mandatory. No permission result, policy, proof or source is cached across
transactions.


The owner projection reader can return a fixed, correlated terminal refusal
code on its private role pipe. Only source-owned codes are rendered; no
exception strings, credential data, raw receipt, wire or identity is
reported. A refusal closes the role session and cannot be accepted as a
projection, permit or retry. Supervisor proof, transport and decode failures
remain distinguishable from owner predicate failures.

The isolated native persisted-preflight qualification runner supports
`--renewal-stress`: a synthetic 34-policy-per-host history and the measured
27.721-second post-measurement freshness headroom, without extending the
original signed deadline. The ordinary fixture remains unchanged. The composed qualification mode
`--production-supervisor --full-supervisor-measurement --role-transport
--real-public-proofs` exercises actual prewarmed measurement/decision producer
roles, independent reviewer and owner role pipes, native result-key custody
and root writer, and the protected result transaction. The controller's
bounded Debug scope probe evaluates a fresh nonce-bound scope on every call,
with no cached scope or cold fallback; it closes at the lifecycle boundary.
Independent final projection and verified producer retirement may overlap,
but both must complete before atomic activation under the original deadline.

The stronger fixture uses freshly generated disposable signed typed credential
and console artifacts, exact persisted issuer metadata, a canonical historical
inventory receipt and the pinned native Ansible parser before measurement.
The separate owner uses the original public file and committed-state
verifiers. Historical provider readback, registry/provenance witnesses, worker
signature process and owner database startup are explicitly fixture
representations. This is not a live provider publication, native X300
credential/custody exercise, or acceptance of X300 transport. Qualification
requires complete exact commit and verified cleanup with positive measured
freshness/attempt margin, not a partial stage result.

The stronger observed-headroom stress variant additionally uses 66 retained
policy records per host and 12 expired, contiguous signed typed credential
generations, then deliberately spends real elapsed time after the guarded
measurement writer until the prior observed 27.721-second original
freshness headroom. It does not rewrite signed issuance, expiry, proof
identity or attempt authority; a missing history generation or stale
measurement still refuses. The complete protected result and exact teardown
must succeed under the original deadlines.
 These are
disposable-source evidence, not live Development acceptance.

Inside the atomic owner savepoint the already-qualified paired predecessor
has two initial independent full passes. The nested inert preparation now
compares one new complete locked pass against that same baseline and
reverifies signed admission, transition and measurement receipts. After
staging replacement, the initial exact locked replacement/target read and
final independent full readback bracket the inert consumption/audit writes.
No commit is allowed after freshness expires; denial rolls back the staged
revisions, job, and audit together. This composes checks within a single
transaction without caching a permit or extending any deadline.

The renewal stress fixture uses the production-shaped signer input: each
native signer independently decodes the fresh reviewer projection, rederives
its candidate from the immutable reviewed source and verifies the exact
authorization and public measurement. Unlike the deliberately stronger
ordinary fixture, it does not cold-read the database twice solely for the
two signers. The actual owner projection, independent guarded writer
readbacks and atomic activation remain real. The fixture signatures are
still serial, while the live supervisor runs the two purpose-separated
signers in parallel.


### Independent technical installation package (source candidate)

The protected operator can read completed technical purpose custody and
prepare an exact signed installation/registry package without introducing
another operational login, token entry or CLI step. Existing custody is
requalified rather than recreated. The independent deployment owner
approves the immutable installation intent and exact source/connection/EE
scope; the installer delivers public signed bytes once, and a separate
read-only owner rechecks the exact digest and scope. No package is mounted
by the passive worker and a missing provider remains unavailable. Actual
provider source admission, observer appointment, protected service
installation and Full Technical Preflight require separately approved
and verified native source adapters. This source candidate has not
performed those actions on X300. It does not authorize Kubespray Apply.

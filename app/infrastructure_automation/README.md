# Infrastructure Automation — guarded localhost worker pilot

Authority: #556, #4796, #4799, and OXY7O/kaori-operations#1. **Non-production read-only smoke only**. The operator-facing Ansible provider, remote SSH credentials, cluster create/upgrade/patch and production execution image are NOT implemented here.

## Review/UAT contract

- The immutable source revision is `OXY7O/kaori-operations@aa5ae076e0cd5e6a2cc4d236608cb470012a7ab2`. Its source manifest, playbook and localhost inventory are restricted to one allowlisted operation: `linux.host_facts.v1`.
- The pilot source is the accepted `kaori-operations#8` merge into the parent issue branch, with identical tree to reviewed `b47ee61042e161bf2f6ea22de0d57a6873459393`. Pin Ansible Core 2.19.15 and Runner 2.4.3; the former vulnerable source SHA is rejected. Parent upstream #2 remains subject to independent review. This exact source is restricted to localhost and is not the separate Kubespray source profile. No real-host SSH or cluster mutation is authorized.
- KAORI's existing `enqueue_canonical_job` dispatches a `JobExecution` through a **dedicated `automation` Celery queue**; worker concurrency 1. The task is in `app.infrastructure_automation.tasks`, not a synchronous Flask route.
- Both dispatch and execution **fail closed** unless `APP_ENV` is `development`/`testing` and `KAORI_AUTOMATION_LOCALHOST_PILOT_ENABLED=true`.
- Runner output is reduced to bounded Linux OS/kernel facts and a source SHA in committed JobExecution. Temporary Runner artifacts are deleted; **environment image attestation remains NOT VERIFIED**.
- There is no arbitrary host selector, SSH key, become, extra variables, Kubernetes mutation, schedule, or user-visible provisioning action.

## Guided Dev Container UAT (local host only)

1. On the approved Dev Container, clone `OXY7O/kaori-operations` into `/workspace/kaori-operations`, checkout exact SHA `aa5ae076e0cd5e6a2cc4d236608cb470012a7ab2`, and require `git status --porcelain` to be empty.
2. Install dependencies into the Dev Container test Python environment from `/workspace/kaori-operations/execution-environments/requirements.txt`. Never modify the production image during UAT.
3. Run normal KAORI PostgreSQL/Redis/app prerequisites. In its own terminal start the isolated automation worker with: `APP_ENV=development KAORI_AUTOMATION_LOCALHOST_PILOT_ENABLED=true celery --app celery_worker:celery_app worker --queues=automation --concurrency=1 --prefetch-multiplier=1 --loglevel=INFO --hostname=automation@%h`.
4. In a second terminal, invoke: `APP_ENV=development KAORI_AUTOMATION_LOCALHOST_PILOT_ENABLED=true flask --app run:app automation-localhost-probe --source-path /workspace/kaori-operations --source-sha aa5ae076e0cd5e6a2cc4d236608cb470012a7ab2`.
5. Review **Platform Operations → Jobs & Executions → Executions**. The new JobExecution must include the approved operation, immutable SHA, bounded OS/kernel facts, `changed=false`, and `environment_attestation=NOT VERIFIED`. Check worker log for no secret or raw event output.
6. Negative: disable the flag, provide an invalid SHA, dirty the Git checkout, or stop the automation worker; operation must be blocked and no false successful JobExecution created.
7. Record actual case IDs/commands/SHA, sanitized results and explicit Human Acceptance on issue #4799; stop the worker and disable the pilot flag afterward.

**Not a production-ready feature:** no remote provider identity, credential authority, image digest, trusted SSH inventory, managed Kubernetes capability or real infrastructure mutation. Do not treat localhost UAT as cluster provisioning evidence. See #4800–#4802 for subsequent gated workstreams.

## Focused pre-UAT quality checks (in existing Dev Container)

Run against this exact work-branch source before asking for Human UAT:

```bash
python -m ruff check app/infrastructure_automation app/commands/__init__.py app/config/default.py tests/contracts/platform_operations/test_ansible_localhost_worker_contract.py
python -m ruff format --check app/infrastructure_automation/*.py app/commands/__init__.py app/config/default.py tests/contracts/platform_operations/test_ansible_localhost_worker_contract.py
python -m pytest -q -p no:cacheprovider tests/contracts/platform_operations/test_ansible_localhost_worker_contract.py
```

Optional **image build-only** smoke (no deployment/runner execution) for the isolated pinned worker target:
`docker build --target automation-worker --tag kaori-automation-worker:uat .`

The default Dockerfile final target remains `production`; this opt-in `automation-worker` target is not part of either default Compose worker fleet. Both localhost facts and review-only Kubespray Plan tasks have explicit canonical routes to the existing dedicated `automation` queue (#4980). The Celery topology verifier validates this concrete isolated target, non-root command, exact two-task ownership and absence of default/Beat activation separately from the ten default worker queues. The ordinary fleet must never consume `automation`; a live, separately admitted worker advertising the task is still required by the canonical dispatcher. The manual Dev Container worker remains opt-in; do not enable it or the localhost pilot flag on hosted staging/production. A successful build is not equivalent to runtime/Dev Container/real-provider UAT. Record all command results, SHA, environment and any blocker; do not mark NOT RUN as PASS.

## Scoped host access reference qualification (#5162)

The existing reference review now has a stricter internal `assess_scoped_host_access_references` boundary for future authorized callers. It requires an active exact host membership, a matching active ready same-environment Vault source, matching ready collection generation within the existing 24-hour metadata freshness bound, and the exact current observed available KV v2 version. The guard requires undestroyed current version metadata with no deletion timestamp (including future deletion intent). It does not import the Secrets & PKI application domain or duplicate its lifecycle classifier; deleted, destroyed, scheduled-deletion, wrong-source, stale and mismatched records fail closed. The underlying reference-shape helper alone is not sufficient for operational selection.

The scoped and bound assessments share `HostAccessReferenceEvidence`, a frozen, non-repr wrapper around caller-resolved committed records, observation time and optional provider deployment reference. The scoped assessment receives the proposed host-key digest separately; the bound assessment derives it from the persisted binding. The wrapper does not freeze the ORM records or confer authorization.

Inputs must be resolved from authorized committed records under canonical #724 scope policy and audited access. This pure comparison does not execute that policy, establish complete collection coverage, qualify SSH key type or authorize material use. It does not persist a binding or expose a selector. The actual governed selector, credential-use policy, trusted host-key evidence producer and worker attestation remain gated under #5162/#4799/#5066. No raw material, SSH probe, queue dispatch or Run authorization is introduced.


### Persisted candidate identity (#5162)

`AutomationHostAccessBinding` owns one reference-only candidate per existing
inventory assignment. It stores the canonical Secret representation foreign
key, pinned version number, host revision, reference fingerprint, public-key
digest candidate and actor/time provenance. The version is a pin, not a
foreign key to transient version-observation rows: provider metadata refresh
or retention must not be prevented by a reference. Readback must requalify
the exact currently observed version and source using the existing guard.
An absent row, changed host revision, credential version, source/EE or
fingerprint cannot yield a current reference. A candidate key digest is not
a verified key or a known_hosts artifact.

The migration adds storage only; there is no backfill, automatic selection,
public writer or selector. A subsequent governed transaction must enforce
canonical Access policy, exact mount/host scope, independent credential-use
authority and mandatory audit before recording a reference. The internal
readback contract cannot authorize material retrieval, SSH or a Run.

## Independent SSH host-key trust — qualification proposal (#5183/#5185)

The accepted security direction in #5183 separates a recorded key digest from
independent trust. The initial proposed out-of-band source is the authorized
VM/hypervisor or physical console of the exact enrolled disposable Linux host,
with verification by a distinct authorized human. The console provenance must
be independently reviewable; a key first observed over the network, a
successful SSH session, or an operator-entered digest alone is not evidence.
This source and reviewer scope require explicit qualification before a writer
is introduced.

The future trust record must correlate the canonical assignment and host
revision (including exact IP address and SSH port), reference fingerprint,
key algorithm and canonical public-key digest, source provenance reference,
requester/verifier, verification time, expiry and revision/revocation state.
A first pilot should qualify a single supported host-key algorithm and exact
public-key encoding before accepting evidence; no generic arbitrary algorithm
or opaque digest substitution. Do not store private material or raw console
output in KAORI audit or JobExecution. A digest alone cannot construct a
known_hosts entry; the independently verified public key must be available
through the qualified trust source at the later worker boundary. Never disable
strict host-key checking, trust on first use or fall back to another key.

The existing metadata-only candidate remains non-authorizing even with a
current grant. Port, role and key-digest drift now have explicit persisted
reference/Plan correlation regression coverage. Independent trust must remain
separate from candidate evidence and must be requalified after endpoint,
assignment, key, credential version, source or policy changes. Revocation and
expiry must invalidate affected preflight/Plan evidence. No trust record
writer, live SSH, key acquisition, worker authorization or credential use is
enabled by this increment. The next storage and lifecycle implementation
requires independent review of the concrete source, verification and expiry
contract.

### Canonical public host-key encoding (#5185)

The first supported algorithm is OpenSSH `ssh-ed25519`. The canonical value is exactly the two ASCII fields `ssh-ed25519 BASE64` (no comment, newline, certificate, options or other algorithm). The encoded public key must parse and round-trip through the existing cryptography library; the stored candidate digest must match SHA-256 of the decoded SSH wire blob, encoded as `sha256:` plus 64 lowercase hexadecimal characters. This is not a digest of the text file, a private key, or a verified console attestation. No conversion from an unqualified opaque candidate is automatic: obtain the independently reviewed console public key and compare the exact digest.

The offline helper `qualify_ed25519_host_key` returns a canonical public key or denies. A match does not prove who collected it, host identity, expiry, authorization or reachability. The later governed trust lifecycle must bind this public key to the current committed host/endpoint and candidate, independent verifier and provenance; only the qualified worker may generate its ephemeral strict known_hosts file. No network acquisition, SSH, credential retrieval or execution is introduced by this increment.

### Independent SSH trust revision persistence (#5185)

`AutomationHostTrustRevision` preserves intended append-only evidence per canonical inventory assignment, with a unique monotonic revision number. Each revision pins the host revision, binding fingerprint, exact address/port, canonical Ed25519 public key and wire digest, independent console source and opaque evidence reference, requester, verifier, recording actor and validity timestamps. Draft, active and revoked are distinct; an active row requires an independent verifier and a valid verification timestamp. Revocation evidence may be retained even after expiration. No backfill or active trust is created by the migration; downgrade refuses to erase recorded evidence.

Storage shape alone is not trust. The subsequent governed writer must lock the assignment and latest revision, verify current candidate/source/endpoint and the exact public key, independently establish the console evidence and verifier authority, append the next revision with mandatory Activity Audit, and deny stale or ambiguous evidence. The runtime reader must requalify the latest active unexpired revision and never fall back to a superseded active row. No private material, network acquisition, known_hosts generation or SSH execution is enabled by this storage increment. PostgreSQL migration/concurrency and real independent console evidence remain separate admission requirements.

### Proposed independent console evidence protocol — review required (#5185)

The initial non-production pilot uses an independently authenticated existing VM/hypervisor or physical console, not a network SSH key scan. The verifier is a distinct authorized human, neither the trust requester nor the candidate binding recorder. The verifier independently confirms the console asset's canonical enrolled host identity, IP/port and actual configured Ed25519 server public key; the source host owner must resolve any ambiguity before verification. Only the canonical public key and SHA-256 wire digest are eligible; no private key, login token, raw console transcript or screenshots containing secrets belong in KAORI.

Proposed evidence reference: `sha256:<64 lowercase hex>` of a restricted, immutable, sanitized console verification artifact retained under operator evidence custody. That artifact must identify the canonical assignment/host revision, endpoint/port, binding fingerprint, public key/digest, console asset identity, authorized verifier and verification UTC instant/expiry. The independently authenticated reviewer must inspect and match the artifact and source; a hash or free-form operator assertion alone is not provenance. Artifact custody and concrete verifier authorization must be reviewed under #5185 before a writer is enabled. The recording actor for an active verification revision is the verifier. These are proposed additional constraints, not an already established provider integration.

The offline `trust_revision_candidate_matches` helper checks only the structure of the supplied latest revision against the current assignment and candidate binding, strict key encoding, proposed digest-shaped evidence reference, independence fields and unexpired UTC window. It does not query the latest row, prove audit or artifact custody, authenticate the verifier, qualify current provider/source metadata, or establish SSH trust. Future governed callers must lock the canonical assignment, resolve the actual latest revision without filtering to active rows, requalify full current reference and source metadata, verify the external evidence/actor authority, and append an audited revision. No writer, known_hosts generation, worker connection, credential access or trust activation is introduced here.

### Latest trust revision and audited revocation (#5185)

The internal `latest_host_trust_revision` reads the highest revision for the exact assignment without filtering by lifecycle state. Its caller owns access scope; writers must lock the assignment before reading the latest row, even when no history exists. A revoked latest revision may not be bypassed by an older active row. This read is not a trust or execution decision.

`revoke_host_trust` appends a revoked revision to the current active row using the authenticated actor, exact Ansible connection and assignment and expected revision. The proposed revocation authority reuses canonical Access grant-administrator eligibility (explicit roles.manage and users.manage), plus integrations.manage and inventory.view. This narrow internal administrative boundary requires independent review; no new permission or route is registered. Revocation intentionally remains possible for expired proof or disabled/retired inventory; it must not depend on an otherwise qualified current credential or live provider. The transition preserves prior evidence and stages sanitized Activity Audit in the same transaction, rolling back on failure. Audit excludes endpoint, key, digest and console evidence reference. No active trust writer, independent console verification, replacement, known_hosts generation, Plan authorization or SSH is enabled. PostgreSQL concurrency and real operational UAT remain mandatory.


### Local Kubespray provider KV v2 readback currentness (#5257)

The approved disposable `flask automation-inventory-store` CLI remains the only entrypoint for a provider KV v2 inventory/config readback. The existing `--publish` operation uses CAS-zero immutable creation, while default compare and `--check-ansible` are read-only and independently recheck source, host assignments, provider cluster, token authority and exact KV v2 version-one readback. Ansible parses the fixed compiled inventory offline; no arbitrary playbooks, SSH or inventory plugins run.

A successful new readback records a schema-versioned **historical receipt** on the canonical Ansible IntegrationInstance, including exact provider/cluster/mount correlation, SHA-256 of the registered provider origin (not an endpoint credential), immutable document fingerprint, reviewed Git source SHA/repository, committed host fingerprint, non-secret pod/service network intent, parser check result and observation UTC instant. It contains no KV value or token, secret path, private key, login material, executable inventory, or approval. Previous receipts lacking this schema remain `unqualified`; run the approved compare and native parser step again rather than interpreting them as current.

The permission-scoped Infrastructure Automation → Kubernetes Lifecycle detail now projects this receipt against **current KAORI committed intent** and the exact registered OpenBao or Vault provider record. Normal GET uses bounded database queries only; it never reaches OpenBao, Vault, GitHub, Ansible, SSH or the Kubernetes API and never hydrates provider SecretID. It renders `Historical Source Aligned` only if the source/host/network immutable document and provider origin still match the receipt, and shows `Review Required` for missing, changed, parser-unchecked or unqualified evidence. Credential-free UI never displays provider KV paths. The status is not an assertion that the provider entry currently exists, is fresh, or grants operational access.

**Dev Container verification sequence:** use an independently authorized disposable non-production Ansible connection and three registered lab hosts; keep the exact approved Vault/OpenBao KV v2 mount and provider-specific TLS/cluster constraints; run an explicit `--publish` once, then a separate `--check-ansible` readback using a bounded transient non-root token, and refresh the Infrastructure Automation page with `inventory.view`. Confirm historical-aligned evidence, then change one source/host/network/provider origin in a disposable fixture and confirm denial. Revalidate the actual external provider, authorization, audit delivery and independent human acceptance before treating any evidence as admissible. Source-only, no-provider, sealed, wrong-cluster or expired-token scenarios must report blocked/pending, not PASS.

This is independent review evidence only. It does **not** feed an executable Plan approval or grant worker access; #5162/#4799/#5066, maker/checker, approved change window, #4801 genuine non-production provisioning, Kubernetes API verification and final #5172 Human Acceptance remain mandatory. The review branch is a temporary UAT holding lane under #2227, not official staging, main, RC or release authority.


### Local OpenBao metadata-bound host access (#5204)

The canonical Access grant lifecycle accepts an isolated `openbao_mount` metadata-read
scope for the independently selected local development provider and exact KV v2 mount.
It does not inherit or reinterpret `vault_mount` policies. Request and independent
approval remain required; no defaults or credential-use grant activation are added.
Set `KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID`, `KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT`
and `KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT` to the independently approved local
provider, mount and exact non-production Ansible environment before recording a
candidate. A successful OpenBao validation stays degraded pending independent
credential authority; only its connected metadata reference is eligible, with
fresh complete inventory and exact version checks. OpenBao reference fingerprints
include the deployment identity, ownership, endpoint, cluster, mount and environment;
legacy Vault fingerprints retain schema v1. Changes to the selected source or
environment invalidate currentness. No key retrieval, issuer proof, SSH admission,
credential activation, execution or new HTTP action is enabled by this slice.
Migration and independent review are required before broader admission.


### Exact typed credential evidence and approval precondition (#5184/#5204)

The internal `resolve_current_credential_evidence` requalifies the canonical
automation credential target under the caller's policy/target transaction.
It resolves the latest issuer revision without filtering to active rows,
requires the current independently signed deployment receipt and matching
canonical source, and reconstructs the existing provider-qualified statement
from the exact committed representation/version/creation timestamp. No caller
can choose a verification key, provider path, proof, issuer revision or type.

Proposed independent evidence format for review: on the existing operator-owned
read-only `/run/kaori/issuer-authority` mount, `credential-<sha256>.json` is
named by SHA-256 of canonical JSON `{"selector": asdict(selector)}`. The
canonical signed envelope uses schema `kaori.secrets.typed_credential_evidence.v1`
and binds current deployment evidence digest, committed issuer evidence digest,
issuer public-key digest, exact statement SHA-256, 64-byte issuer signature
encoded as lowercase hex, independent source owner/checker IDs and UTC
issuance/expiry. The independent root signature attests that the provider owner
actually inspected the exact credential schema and that custody remains current;
the provider issuer signs the existing exact-version statement. Both signatures
and the independent deployment receipt must be current. This is a candidate
evidence contract, not a new general signing or secret-inspection API; the
provider-owned producer and actual native schema inspection require review/UAT.
Removal, expiry, identity/version/issuer drift deny. No raw secret is read.

The OpenBao publication candidate can prepare the canonical independent
attestation payload after verifying the exact-version Transit signature,
then verify the detached independent signature and assemble the existing
consumer-compatible artifact. It takes no raw credential, token, private
key or output path. The publisher must still obtain the latest enrolled
issuer revision from the canonical store, perform a fresh provider-owned
exact-version inspection, and install the resulting public artifact through
the existing independent authority workflow. The private Transit adapter
uses the pinned OpenBao deployment and key version, performs exact native
readback with a separate inspection token, and rejects extra signing-token
policies. Finalization checks that the latest issuer is still active and
verifies the detached independent signature against the existing public pin.
Provider-owned ACL provisioning, both signing decisions and authority
installation remain separate. There is no live caller or automatic mount
write in this candidate.

`review_credential_grant_approval` additionally locks the current policy,
latest draft revision, maker/checker/principal explicit permissions and target.
The approver is distinct from both maker and principal; proof must cover the
proposed grant window. The return is redacted evidence only. No active grant,
new route, credential material, provider call, SSH, worker dispatch or runtime
authorization is created by this review-only slice. PostgreSQL locking and
independent Access review remain required before adding an approval writer.


### Independent signed console evidence review (#5185)

The proposed console authority uses a distinct, operator-owned read-only
`/run/kaori/ssh-trust-authority` mount and independently pinned Ed25519
`root.pub` (lowercase raw public-key hex). The shared hardened authority file
reader rejects writable mounts, symlinks, non-root ownership and oversized
artifacts. The console authority must be independent of the managed host and
Secrets issuer. No private key is provisioned into KAORI.

The fixed artifact name `console-<sha256>.json` derives from canonical JSON
`{"target": asdict(target)}`. Schema
`kaori.automation.ssh_console_evidence.v1` is a signed canonical envelope
binding exact Ansible connection, assignment, canonical host and revision,
reference fingerprint, address/port, host-key digest, intended trust revision,
requester and distinct verifier. It carries the canonical public key,
independent console asset evidence digest, verification UTC and expiry
(maximum 24 hours), not a raw console transcript. The signature attests
independent console inspection, not mere possession of an opaque digest.
The native host key itself cannot act as the signing root.

`review_console_trust_activation` requalifies the locked exact committed
credential target, including provider/source/current version metadata, then
checks explicit requester/verifier permissions and the proposed next trust
revision. Initial or explicitly revoked prior state only; no active-row
overwrite. `review_current_console_trust` also re-resolves the latest active
revision and matches its public key, verification/expiry and evidence digest
against the current signed artifact; removed/revoked/changed evidence fails
closed. Neither service writes a trust revision or grants credential use,
creates known_hosts, probes SSH, dispatches a worker or authorizes a Plan.
The proposed console authority, artifact custody, verifier permission
combination and actual independent operator inspection require review and
real UAT before the activation writer is enabled.


### Local candidate activation and combined evidence (#5184/#5185)

The review-lane candidate implements internal `approve_automation_credential_grant`
and `activate_host_console_trust` writers. They are disabled by default.
The local deployment must explicitly opt in with
`KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW=1` and both environment and Flask
`APP_ENV=development`. Do not enable the flag until independent Access/security
review of the preceding typed proof and console custody contracts. PostgreSQL
READ COMMITTED and a clean transaction are required; the local writer lock
serializes activation, and canonical policy/assignment locks coordinate
revocation. No HTTP route, CLI command, role grant, fixture authority or
production enablement is added. The flag must never be interpreted as worker,
provider material or infrastructure-mutation authority.

Credential approval requires an independent checker distinct from requester
and principal, current exact target and typed provider proof covering the
grant window, and no overlapping active grant for the same principal/assignment.
The canonical active policy revision stores the exact proof digest, not secret
material. The nullable migration preserves legacy history and refuses downgrade
if approved evidence would be lost. The independent trust writer appends the
next revision only after initial or explicitly revoked state, verifies the
exact signed console evidence and rechecks the latest committed-shape record.
Both writers stage Activity Audit and requalify evidence before commit;
denial or audit failure rolls back the entire transition. Existing canonical
revocation remains available independently of evidence availability or opt-in.

`review_current_credential_grant` resolves a unique latest active exact policy
and rechecks actor, maker/checker, binding, issuer and pinned proof digest.
`review_remote_access_evidence` requires both this grant and current independent
SSH console trust, and returns only a bounded correlation digest and expiry
with execution_authorized=false. It cannot be used as a transferable permit.
The future remote worker must independently qualify signed EE/source,
actual operation/target approval, native credential material delivery,
strict host-key validation, and job/audit admission immediately before use.
The frozen source profile is still non-executable; no worker or provisioning
has been enabled by this slice.

Tests include isolated CI PostgreSQL candidate lifecycle cases with synthetic
provider proof, signed synthetic console artifacts, revocation, rollback and
combined readback. Native provider schema inspection, real independent console
custody, migration execution, quality gates and operator acceptance remain
pending on the exact review head.


### Remote preflight source, target and worker evidence candidate (#5186)

The accepted Kubernetes lifecycle profile remains pinned to its existing
review-only source. The upstream remote facts candidate in
OXY7O/kaori-operations#10 is still disabled and unaccepted. The new
`review_remote_source_candidate` checks the exact candidate Git SHA,
origin, clean checkout, fixed playbook/manifest/config/requirements blob
hashes and disabled manifest shape. It does not repin the accepted profile
or run Ansible.

`review_remote_preflight_target` reads the exact current canonical connection,
bounded 1-control-plane/2-worker inventory, historical provider KV v2
readback and parser evidence, and combined current grant/console evidence
for the same initiating actor on every member. It returns only correlation
and internal fact-target aliases, capped by the shortest evidence window and
15 minutes. Historical inventory readback is not live provider currentness;
the future admitted worker must check the native exact document again.
No material retrieval or dispatch occurs.

Proposed external worker review artifact: separate root-owned read-only
`/run/kaori/automation-worker-authority`, independent Ed25519 `root.pub`,
and a `worker-<sha256>.json` artifact named by the hash of the canonical
worker selector. Schema `kaori.automation.remote_worker_review.v1` binds
the exact candidate SHA/blob fingerprint, committed profile SHA, EE digest,
pinned Ansible versions, expected worker identity/automation queue, actor,
connection, inventory and target review fingerprints. The signed envelope
also binds independent provenance and target-ownership evidence digests,
reviewer (distinct from initiating actor), UTC issuance and expiry.
The reader verifies signature, exact selector and bounded expiry; the
external authority must actually verify OCI signature/provenance and
runtime identity. This does not measure runtime identity, authorize an
operation, consume a one-time job permit, or replace source acceptance.
No runtime permit is returned, and no task is registered.

`normalize_remote_facts` is a candidate three-host facts adapter. It accepts
only the exact aliases and one successful unchanged setup event per member,
rejects mismatched recap, failed/unreachable/changed/unknown actions and
unbounded events/mounts, and projects bounded OS/kernel/package manager,
CPU/RAM/root disk and effective user ID. Unsupported OS or insufficient
capacity is reported without promotion. It never treats effective UID,
setup network or clock observations as proof of sudo, inter-host reachability,
CIDR completeness, time synchronization or independent host identity.
The separate facts-only result contract is deliberately not the existing
canonical full Kubespray preflight result; no false Ready is introduced.

Independent source acceptance, actual signed EE/native runtime attestation,
separately approved disposable targets, ephemeral worker-only material,
strict host-key transport, canonical JobExecution/audit admission, and
native read-only UAT remain required. Regression cases are synthetic and
do not establish actual provider/host behavior.


### Exact SSH credential schema and transient worker preparation (#5204/#5186)

The shared provider adapter now has a candidate native material validator, not
a material retrieval API. The proposed dedicated KV v2 value is exactly
`schema=kaori.secrets.kv2.ssh_private_key.v1`, `username` and `private_key`.
Only a bounded canonical Linux account name (not the literal root account)
and an unencrypted OpenSSH Ed25519 private key are accepted. No password,
extra field, interactive authentication, PEM alternative or other key type
is accepted. The provider-side credential owner must independently inspect
the actual immutable version and issue the existing typed proof; schema
validation is not proof of ownership, ACL, UID or privilege. The exact fields
and algorithm choice are proposals requiring independent Secrets/Access review.

`qualify_exact_ssh_version` compares metadata obtained before and after
a native exact-version data read with the canonical selector, requiring
identical current metadata, selected version, creation timestamp and explicit
non-deleted/non-destroyed state. It validates the native response metadata
and actual credential schema, returns an in-memory object with redacted repr,
and raises only a generic denial for malformed input. It does not perform a
request or establish provider identity: the future admitted worker must verify
exact endpoint/cluster, path digest, provider ACL, short-lived token, current
grant/issuer/console/target/job and mandatory audit before material retrieval.
Do not use the integration metadata AppRole as worker material authority.

`prepare_ephemeral_ssh` is an internal, non-dispatched context manager. It
requires the exact three bounded private IPv4 endpoints and canonical aliases,
independent console Ed25519 public keys matching their recorded digests, and
separate qualified client credentials. It prepares only on the fixed Linux
`/dev/shm` tmpfs mount in a non-root process, with a private mode-0700
directory and exclusive mode-0600 key/config/known_hosts files; no disk fallback.
Host entries include the actual port when non-default. Candidate SSH config
uses strict key checking, fixed per-host identity, no agent/password/keyboard
interactive fallback, no proxy for selected targets, no forwarding, no shared
connection and a deny proxy for unknown aliases. The future worker must use
only the generated config and fixed allowlisted aliases, sanitized environment,
and never accept user-provided SSH arguments or inventory.

Ordinary context exit, partial write and consumer failure remove the transient
directory. This is not cryptographic zeroization of Python memory; tmpfs may
swap unless the deployment prevents it. Actual worker admission must require
a dedicated isolated tmpfs lifecycle, no swap or appropriate encrypted swap,
no core dumps, no secret-bearing logs/artifacts, and cleanup on worker death,
timeout and cancellation. No native SSH invocation, Runner integration,
provider material read, canonical task registration, new route, or
execution authorization is introduced. Synthetic regression tests exercise
schema/metadata drift, strict configuration, file modes and cleanup, not a
real provider or worker. Native UAT and independent review remain outstanding.


### Canonical remote preflight review job (#5186)

The internal `dispatch_remote_preflight_review` uses the canonical dispatcher
and isolated automation queue, with one attempt and the initiating human in
the parameter fingerprint. Only opaque connection/job identifiers cross
Celery. The job is disabled by default; review-lane development requires
the existing local security review opt-in plus
`KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW=1`. The worker independently reads a
deployment-selected absolute candidate checkout from
`KAORI_LOCAL_REMOTE_REVIEW_SOURCE` and compares its Celery hostname with
`KAORI_LOCAL_REMOTE_REVIEW_WORKER`. These settings are local review inputs,
not runtime identity measurements or execution admission.

The worker locks and claims only its exact queued canonical job (attempt
zero), rejects replay, foreign queue/actor/scope or expired requests, checks
the current target/source/signed external worker receipt, and rechecks the
same evidence before atomic Activity Audit and JobExecution completion.
The distinct operation/result type `automation_remote_preflight_review` /
`automation_remote_preflight_review_v1` records only sanitized correlation
fingerprints and explicit false runtime, full-preflight, material, SSH and
mutation flags. It cannot satisfy the existing full preflight consumer.

**Important scope separation:** the current canonical credential grants bind
the accepted localhost facts playbook and the existing non-executable
Kubernetes profile source. Their combined evidence is review-only for the
remote candidate. They must never be interpreted as grants to the different
remote playbook or candidate revision. Source acceptance and an independently
approved exact remote operation/version scope are required before a future
worker can access material; no implicit grant migration or reuse.
The current job has no HTTP/CLI action or schedule and no provider read or
SSH. Native worker/OCI, operation/target approval and actual facts remain
separate admissions. Existing worker topology verification allowlists this
additional review-only task; no default worker activation.


### Remote-specific credential draft scope (#5184/#5186)

The remote candidate now has a distinct canonical draft writer
`request_remote_credential_grant_draft`, limited to the existing explicit
local security review gate. It reuses the existing Access policy/revision
and exact host binding storage and mandatory Activity Audit. It pins the
fixed remote playbook and remote candidate Git SHA, not the localhost
playbook or a caller-supplied operation/source. There is no schema change,
route, permission seed or implicit migration of existing grants.

The remote draft validator shares only the host/provider/version
currentness checks with the existing selector. The existing credential
approval and active-grant evaluator explicitly require the original
operation/source pair and cannot activate or resolve the remote draft,
even when typed credential evidence exists. The candidate source remains
disabled and requires independent acceptance plus an approved remote
grant activation/use contract before any material access.


### Native exact-version SSH transport candidate (#5204/#5186)

The private native credential reader is implemented but intentionally has
no application/worker caller until independently admitted remote operation
authority exists. It reuses provider-specific HTTPS/CA/approved origins,
canonical signed deployment scope and native cluster health. It derives
one bounded exact path from the canonical representation and verifies its
SHA-256 against the typed selector. No generic user path or provider fallback.
The shared transport accepts only an explicit positive KV v2 version on
a GET to a qualified data path, keeping arbitrary query strings disabled.

The proposed dedicated provider policy identity is
`kaori-ssh-read-<sha256>`, derived from provider, deployment, namespace,
mount, path digest and exact version. The candidate reader requires a
non-renewable token with only this policy, no inherited identity policy,
TTL at most 300 seconds and no longer than the operation deadline.
Native lookup-self and capabilities-self must report read-only access for
the exact metadata/data paths. This does not prove global least privilege
or parameter constraints: provider policy content and token issuance,
revocation and custody still require independent qualification. See
https://developer.hashicorp.com/vault/api-docs/system/capabilities-self
and https://developer.hashicorp.com/vault/api-docs/secret/kv/kv-v2.
The candidate policy naming/TTL and native response shapes require actual
OpenBao/Vault review and UAT before enablement.

Metadata is checked before data access; explicit version GET is followed
by metadata, health, token and independent deployment rechecks, then
native data schema validation. Deleted/destroyed/stale/mismatched version,
root/broad/expired token, wrong provider/cluster, signature/deployment drift
or response failure never yields credential material. The result is memory
only, with sanitized errors and redacted repr. No real provider token,
material retrieval, AppRole login, policy apply or SSH occurred in this
source slice. Do not use the integration's metadata AppRole or any
review-only job/grant as material authority. Canonical admitted worker
operation, actual signed EE/runtime identity, independently approved
disposable target, job/operation-specific grant and mandatory pre-use audit
are still required before wiring this private transport to the worker.

## Integration review dependency boundary (#6025)

The shared pure `app.common.kubespray_contracts` owns the single immutable source-profile values, exact committed source-evidence predicate, reservation key contract and review rejection type; Infrastructure Automation retains authority over changes to those contracts. The Ansible Integration consumer uses the application-scoped `AnsibleAutomationPort` composed during blueprint registration. Automation retains the actual committed preflight, compatibility and Plan currentness projections, review-only dispatch, and transactional reservation check. Missing registration blocks review dispatch and reservation-sensitive source writes; it does not enable a fallback or authorize a Run. GitHub continues to own source transport and Git objects. No change to the source pin, job admission, mutation authority or target locks.

### UI publication handoff (local development boundary)

The status modal does not admit publication. A prospective publisher is an
independent deployment-side identity, separate from KAORI web users, the
OpenBao issuer and the SSH/Kubespray worker. It may create and read exactly the
immutable OpenBao KV v2 entry for the current connection and inventory digest.
Do not reuse bootstrap/root, a browser-supplied token, or the general runtime
identity. The single-entry policy can be derived with the existing inventory
policy renderer; deriving it does not install it.

Before exposing a write action, the deployment adapter must independently
verify the current short-lived publisher enrollment, actual native ACL,
provider deployment/cluster, and current maker/checker scope. The
`require_inventory_publish_handoff` contract then binds that exact enrollment
to the current independently reviewed snapshot; its deadline is the earlier
of review and enrollment expiry. The handoff does not itself grant provider
access. Publication must keep CAS-zero immutable creation and exact
readback; a matching existing version is not written a second time. Ansible
parser verification remains a separate read-only step. There is no authority
to contact hosts or execute a Plan.

No publisher is provisioned by this change. Keep the write action unavailable
until the dedicated identity and its exact policy have independent admission.

### Portable Development console authority preparation

For #5185, the portable deployment discovers only the separately labelled,
project-bound local SSH trust authority volume and mounts it read-only in the
workspace and automation worker. This volume is not the Secrets issuer volume.
No private signing material enters the application or worker. The Access
Checker offers Record Console Trust only after the same exact current
credential, checker and console evidence predicates as its writer qualify.

The local operator tool supports a read-only preparation pass. It requires a
current source-only connection, current bound host references, bounded host set,
and explicit independent reviewer. It verifies previously retained public
pins without networking. The operator independently observes each current
fingerprint at the trusted VM console, then attests the bounded batch. A
dedicated operator custody root is installed separately from the existing
Secrets issuer; a disconnected installer accepts only canonical signed public
evidence and preserves conflicting prior files. The signed public checkpoint
is retained before installation so a refusal does not repeat the attestation.
Console evidence is valid for at most one hour for this Development ceremony.
The standard portable transition must attach the readonly volume before the
application can qualify the evidence. No trust state, credential grants,
remote preflight, worker admission or cluster execution is implied by
publication. All such decisions retain their existing independent gates.



### Expired console trust renewal preparation

The local Access Checker exposes an explicit, recent-session, CSRF-protected
preparation only for an independently recorded latest active trust revision
whose original expiry has elapsed. It requires the exact disabled local
connection and a distinct current canonical Super Admin checker with explicit
permissions. The writer requalifies the assignment, binding, host revision,
record, actor and expiry under the existing governed PostgreSQL transaction
and appends the normal audited terminal revocation; prior proof, public-key
history and expiry remain unchanged. Credential proof and grant expiry are
separate: expired trust may be retired even without a current credential
grant, but recording the next trust revision still requires fresh independent
console evidence and a qualifying current grant. The UI lists metadata-only
expired history with a bounded fallback, never provider or key details. No
credential reimport, automatic revocation, proof reuse, host access or worker
admission is performed.

### Independent worker authority delivery comparison (#6460)

The deployment-side candidate `scripts/devcontainer/worker_authority_delivery.py`
compares caller-supplied volume and container inspection metadata only. The
dedicated external volume is project-bound and distinct from SSH console and
Secrets issuer authority; its fixed destination is
`/run/kaori/automation-worker-authority` for the workspace and isolated
automation worker. Both observed mounts must be the exact read-only/no-copy
local volume, with no competing or overlapping mount. Missing authority is a
normal non-authorizing result; inconsistent or malformed observations refuse.

This pure comparison has no runtime caller, volume creation, Compose rendering,
pin installation, signing or delivery permission. Labels and mount metadata
are not verified independent custody. The existing hardened
`app.security.authority_files.read_authority_file` remains the first actual
consumer filesystem check. Verified external observer/provenance identities,
independent signer custody, exact authority schema and live delivery review are
separate gates. No SSH, credential use, worker activation, dispatch or Apply is
implied by a passing comparison.

### Internal deployment evidence controller (#6460)

`scripts/devcontainer/worker_authority_controller.py` coordinates the two
existing external-evidence schemas. It is a deployment-side candidate, not an
application or worker entrypoint. The independent deployment owner must supply
authenticated policy, deployment observation, registry provenance, current
maker/checker ledger and custody ports. IDs and volume labels alone are not
authentication. The controller pins distinct review and measurement public
keys and distinct reviewer, observer, provenance verifier and custodian
principals (also separate from maker/checker). It compares the actual named
volume read-only/no-copy metadata and exact container ID to the independently
observed artifact. Classic image stores expose the verified config digest;
containerd image stores may expose the verified single-platform manifest
digest instead. Accept only those exact identities after independent artifact
comparison, never an index digest or an unqualified indexed manifest. Neither
worker digest is the EE digest. No fallback to other mounts or shared issuer keys.

For review, it submits only the canonical bounded
`kaori.automation.remote_worker_review.v1` statement to its specific custody
port, using the enabled runtime's exact review target. Measurement instead
requires the canonical source-only activation intent before runtime admission;
it compares the independent observation against the existing request/ack
selector, never an enabled-target review selector or a fabricated runtime
target. It binds that selector, independent EE observation and evidence reference to
`kaori.automation.remote_runtime_measurement.v1`; measurement must be after
acknowledgement and expire no later than 60 seconds after observation. The
deadline never extends target, provenance or request expiry. It verifies the
returned detached signature with the preconfigured purpose pin, not a returned
key, and repeats role/pin and evidence readback before producing the fixed-name
canonical in-memory artifact candidate. Missing, revoked, mismatched, expired
or changed input, custodian error and wrong signature refuse without automatic
retry or partial delivery. Existing consumer readers independently verify the
result, and absent authority continues to block activation.

The existing deployment controller also exposes explicit delivery methods for
the independently authenticated deployment owner. They require a scoped
authorization for the exact canonical statement, the pre-provisioned purpose
pins and the root-owned writable mount of the exact project authority volume
before requesting custody. The writer rechecks policy, scope, measurement and
pin readback under a directory lock, atomically installs only the derived
fixed-name signed artifact, and preserves authentic expired evidence before
renewing that same selector. Live/conflicting, forged, stale or unqualified
evidence refuses; if final currentness changes, only this invocation's new
exact file is revoked. The app and worker retain their read-only consumer
mounts and existing reader checks, and cannot use the writer.

The independent custody port uses the existing OpenBao workload JWT
enrollment/login contract rather than user-entered or stored operator tokens.
Each Development project and purpose has a separate JWT verification mount,
workload identity, native Transit key, and exact policy limited to token
self-lookup, that key's public metadata, and that key's sign endpoint. The
custodian's protected read-only identity is matched to its enrolled public
fingerprint, obtains a fresh non-renewable bounded token in memory, verifies
native cluster, key version and policy root, and signs only the exact
independently approved canonical statement. It verifies native signature and
rechecks current approval and root before returning to the existing controller.
No shared issuer/SSH root, application identity, key lifecycle or generic
signing API is exposed.

Native smoke uses a disposable stock OpenBao TLS instance and synthetic
separate JWT identities, keys and policies; real review and measurement
native signatures are checked by the controller, cross-purpose sign, key
rotation and provider administration are denied. The connected smoke relays
only public fixture statements and native signatures between distinct
isolated custodian processes and a networkless root writer, then verifies
the exact observed workspace and pinned automation-worker read-only mounts
using the existing consumers. No JWT private identity enters the writer or
either consumer. The host relay is fixture-only, not a deployed authentication
transport. Source-only tests use
ephemeral fixture keys and isolated disposable Docker volumes; actual live
policy provisioning, independently authenticated observer/provenance and
custody deployment, root pin installation, canonical Compose attachment,
runtime admission/transition and transaction-owner contracts remain distinct.
No real provider access, key creation, deployment, worker admission or
dispatch is performed by these tests.

#### Independent deployment observation and registry verification

`scripts/devcontainer/worker_authority_observation.py` now provides the two
read-only data sources for the independently administered deployment controller.
The committed `.devcontainer/automation-worker-release.json` identifies the
same exact immutable worker reference as the existing image selector, together
with the approved protected publisher source revision, manifest-linked config
digest and platform. A mismatched or malformed contract refuses. The registry
verifier checks the raw single-platform immutable manifest digest, config and
platform, pinned Cosign signature from the protected worker publisher ref,
original GitHub-hosted provenance and SPDX with exact subject, source digest,
signer digest and issuer. Output is bounded public verification metadata and
an evidence fingerprint, never a publisher action or a runtime permit.

The independent deployment observer uses fixed project/service Docker queries,
reads the two running consumer identities and their read-only authority mounts,
the worker source attachment and immutable image twice, and only accepts
matching readbacks. The inspect template projects only required labels,
mount/identity metadata and the known nonsecret review/execution selectors;
other environment variables and logs do not enter the observer. The existing
controller still independently compares the paired delivery metadata. No
worker operation, Docker socket in web/worker, source activation, signing or
execution is performed. Neither data source assigns its own actor ID:
authenticated deployment principal policy and independent custody transport
remain mandatory before the controller can issue a measurement. The existing
`worker_authority_controller.bind_verified_worker_ports` now converts both
current data sources to the controller's existing observation/provenance
types only after two separate deployment-authenticated callbacks and the exact
canonical review or source-only ledger selector match. It does not derive EE
measurement from the worker image or fabricate a principal.

#### Canonical current ledger input for measurement

The deployment controller's measurement port needs the current source-only
request and independent acknowledgement before the runtime measurement can
exist. The existing `remote_runtime_preparation.resolve_current_runtime_ledger`
reader exposes only the redacted intent and requalified canonical request and
acknowledgement to an independently authenticated deployment-side caller
inside the caller-owned PostgreSQL read-committed transaction. It checks
the exact three-host scope internally, never returns host addresses or targets,
re-reads the locked request/ack and scope, and bounds validity by all current
deadlines. The normal runtime preparation consumer uses the same underlying
ledger evaluation before and after the independent measurement. It does not
create an acknowledgement, infer deployment actor appointment, activate a
runtime, or authorize execution. This is an internal source contract, not an
application API or manual JSON export; a separately authenticated deployment
transport and independent observation/provenance/custody remain required.

#### Protected deployment principal appointment

The existing portable private operator now has a create-only
`--prepare-worker-principals CONNECTION_ID` action. It binds the exact
Development project, registered connection, clean source, workspace image
and completed native custody readback under existing lifecycle locks.
After explicit deployment confirmation, an isolated networkless job creates
three separate role-authentication identities (reviewer, observer and
registry verifier) and a public appointment registration. Role identity
files remain in separate operator-only compartments; only the registration
subdirectory may be mounted read-only as the appointment input. Custodian
identity is bound to the two existing verified native workload identities
and distinct Transit verification pins, never an additional recovery root.
External principal IDs derive from the registered public identities, with a
separate namespace from Application user IDs. No file in the web/worker
authority volume is written by this registration.

The controller accepts only bounded role-specific proofs bound to the
appointment fingerprint, project, exact connection, controller-generated
challenge and canonical observation or registry evidence hash. The
protected deployment ledger readback adapter authenticates the reviewer
before opening its fresh transaction. It discovers the current committed
request/ack selectors for the appointed connection, reuses the existing
canonical locked ledger validation, checks the same role and appointment
again, and always rolls back its transaction. The response carries the
exact challenge and redacted canonical ledger; no browser route, arbitrary
query, account impersonation, request creation or signing operation exists.
A successful registration is not delivery authorization, runtime
admission or execution. The portable `--observe-worker-ledger CONNECTION_ID` action now carries
the registered reviewer proof through the existing private lifecycle locks
into a separate database-only reader. The networkless signer reads only
the reviewer identity and public registration; the reader receives only
its challenge proof, the protected runtime database material and public
authority pins. It checks the active official Debug review scope before
starting. Canonical currentness is checked under read-committed locks and
the transaction is rolled back. An authenticated but missing, expired or
otherwise unqualified ledger reports `not_qualified`, not an admitted
measurement or a transport failure. Only this status is printed, never
ledger content, role proof or database material. `--qualify-worker-producers CONNECTION_ID` connects the deployed observer
and provenance verifier to actual public evidence using the existing private
operator locks. The native operator captures two exact projected Docker
readbacks; networkless observer requalifies the ordered bounded capture
before authenticating its typed result. The separate provenance producer
receives only public signed bundles and pinned public CLI binaries. Its own
anonymous registry requests verify the exact raw manifest/config digest,
Cosign signature, and both signed bundles with independently fetched
trusted roots and exact protected workflow/source/runner policy. No GitHub
credential, Docker socket, database material or native custody key enters
either role job. A third job with only the public registration rechecks
the distinct challenges and proofs. The proof selector explicitly marks
producer qualification only and cannot satisfy a canonical current
request/ack measurement. The selected EE and live current measurement
remain separate; no receipt or execution is authorized.

#### Optional portable deployment attachment and setup

The portable operator projects an existing protected, project-scoped
`worker-review-attachment.json` configuration only after both exact
external local volumes qualify. Volume labels and the marker do not
authenticate policy, roots or statements. With no marker, existing
startup remains unchanged. The authority volume is read-only/no-copy in
workspace and automation-worker; the pinned public source volume is
read-only/no-copy in automation-worker only. The source selector
`/run/kaori/remote-preflight-source` is fixed, and both review and execution
remain disabled in the attachment projection. Workspace normalization and
publisher transition preserve only the canonical authority mount. Worker-only
refresh refuses missing workspace authority, conflicting attachments and
unexpected source selectors, never recreating workspace.

The existing native startup operator now derives a create-only custody
enrollment plan from distinct externally held public workload identities.
The independently authenticated deployment caller must provide exact,
current plan approval and hold the lifecycle lock. The function preflights
absence of the exact project Transit mount, JWT roles and ACL policies,
creates distinct nonexportable Ed25519 keys and purpose-restricted
JWT/ACL resources, and verifies native readback. It returns only public
pins. Existing or partially created resources refuse rather than silently
repair or overwrite. It does not appoint deployment actors, publish trust
pins, create the attachment marker, sign application proof, or grant
execution. Live invocation, root pin installation and actual source/authority
projection still require the separate deployment operator authorization;
no fixture approval or label may substitute for that decision.

The isolated native tests use stock HTTPS OpenBao with synthetic identities
and the real installer function, and real Compose with new synthetic named
volumes and the actual published worker. The Compose reproduction accepts
an exact public source checkout and pinned cached tool/worker identities;
it reconstructs the clean pinned source object, checks metadata and both
read-only mounts, verifies source through the worker while review/execution
remain disabled, and cleans only its generated fixture project. These are
source/deployment-path QA, never live X300 admission or remote preflight.

The one-time Development preparation now uses the existing portable installer
entrypoint `.devcontainer/initialize-portable.py --prepare-worker-custody` in
a private terminal, under the existing global and project lifecycle locks.
It requires the installed source/cluster recovery receipt, clean reviewed
source and exact running workspace image/network. It generates distinct
protected operator-only workload identities inside the private portable
state; the isolated recovery job mounts only public plan material and a
protected handoff directory, never those private identities or Docker
socket. The preflight plan job is networkless. The private recovery job
requires explicit target and purpose confirmation, independently verified
existing native recovery operator and quorum, and a current exact bound
plan; only the existing temporary-root mechanism provisions custody. Root
and scoped operator token are retired before publishing the public handoff.
A partial attempt is preserved and cannot retry automatically.

This is initial deployment preparation, requires explicit deployment
authorization, and stops before installing trusted root pins, attaching
authority/source, appointing review/observer/provenance principals, or
enabling remote review. It does not require normal users to enter
recovery credentials for each Run. Keep the actual independent signer,
policy and activation boundaries separate.

After the completed custody setup, the portable deployment operator may use
`.devcontainer/initialize-portable.py --stage-worker-attachment` under the
same lifecycle locks and explicit deployment authorization. It validates
the protected historical intake and public-pin handoff against the current
Development project, cluster, running image and committed ancestry. Fresh
purpose-specific native workload metadata readback independently matches
each pin and denies opposite-purpose metadata access; no new recovery,
privilege grant or signing is needed. It creates only the two fixed local
named volumes, initializes the root-owned authority directory with the two
completed public pins using an isolated networkless create-only writer, and
fetches the exact public remote source into the separate source volume
using an isolated unprivileged public-network job with no operator or
provider identity. Published worker source verification and public-root
readback both use actual read-only mounts. The protected opt-in marker is
published last, only after exact readbacks and source/hand-off currentness.
An existing marker or volume/partial attempt refuses; inspect rather than
overwrite. This action stages attachment only; current workspace and
worker are not recreated, no runtime or actor approval is inferred, and
review/execution remain disabled. A separately authorized canonical
workspace reopen and worker refresh are required to realize the new mounts.

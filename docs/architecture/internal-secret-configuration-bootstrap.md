# KAORI internal configuration and secret bootstrap model (#5206)

Use the [internal OpenBao access standard](../../deploy/server/secret-store/ACCESS_STANDARD.md) for normal KAORI
service access and separate troubleshooting/recovery authority. Operator-only
qualification and historical evidence do not define the routine UI flow.

Status: maintainer-selected target design (#5723), refined 2026-12-01
WIB after PR #5725. Source baseline `4841f281ded1b2d92577fc280fae1f61041a9f49` on
`kaori/review/staging-uat`. This design supersedes the earlier proposal
to put all static application and identity-provider credentials in
OpenBao. It does not migrate any deployed data, grant privileges or
authorize deletion of existing material. Current source and admitted
operating/recovery contracts remain in force until qualified successors
are accepted.

See [names-only inventory](internal-secret-configuration-inventory.md),
[server profile](../../deploy/server/secret-store/README.md),
[storage runtime history](../../deploy/server/secret-store/REPORT_RUNTIME.md)
and [fresh installation](../../deploy/server/secret-store/FRESH_INSTALL.md).
Original authority: #5200/#5204 for provider-backed governed credentials
and automation (including the Kubespray pilot); #5202 for independent
deployment/recovery; #5206/#5632 for platform startup material.

## Fresh-only delivery decision (2026-12-03)

The maintainer directs fresh installations for Development and Production, including
replacement of the current production target. The canonical ownership model below
is the required destination, not a compatibility target. Supersede earlier requirements
for legacy adoption, old-state migration, historical recovery and preservation of
superseded configuration as prerequisites for fresh delivery. Retire obsolete
inputs and runtime paths through their owning implementation issues. Fix failed
standard-path checks at the source rather than inventing recovery workarounds.

Preserve normal schema initialization, least privilege, trust, independent bootstrap
custody, operational backup/restore for the new installation, and protected release
admission. This decision does not itself authorize executing a destructive reset or
claim that the current native server candidate is admitted. Historical sections
below are retained as evidence, not acceptance requirements for the fresh baseline.

## Native-first target architecture

**PostgreSQL manages KAORI configuration, state and encrypted static
application credentials. OpenBao manages platform cryptographic material,
governed Secrets & PKI credentials and native secret lifecycle. KAORI
manages operations, authorization, orchestration and audit.**

A value being secret does not by itself require OpenBao. Prefer the
existing credential boundary for ordinary registered application
connections. Use OpenBao when native secret authority, cryptographic
custody, independent scoped access, short-lived issuance, version proof
or worker-only delivery is actually required. Do not build another
secret engine, generic secret-reveal interface, token daemon or PKI issuer.

```mermaid
flowchart TD
    UI["KAORI UI / API"] --> App["Existing domain services + RBAC"]
    App --> DB["PostgreSQL: state + encrypted static credentials"]
    Bao["OpenBao: governed KV, Auth, SSH / PKI, audit"] --> Files["Protected startup keyring and runtime material"]
    Files --> App
    App --> Ref["Governed credential references and execution grants"]
    Ref --> Worker["Authorized execution worker"]
    Worker --> Adapter["Existing Secrets & PKI adapter; private Auto-Auth if needed"]
    Adapter --> Bao
    Worker --> Target["Approved external targets / Ansible / Kubespray"]
    Setup["Setup CLI and independent recovery"] -.-> Bao
```

### Configuration ownership and default storage

| Class | Authority | Examples |
| --- | --- | --- |
| Deployment (non-secret) | Git / HCL / YAML / reviewed ENV / Compose / Helm | Image digest, port, host, resource limit, trust references, endpoints, deployment defaults |
| Application configuration and state | PostgreSQL, existing domain models | Integration and identity-provider configuration, S3 backend profile/endpoint/bucket/region, user settings, enabled state, revision, bindings, evidence, audit, governed credential references |
| Static application credential | PostgreSQL, existing `EncryptedText` / canonical Fernet keyring | Harbor password, MinIO access/secret pair, GitHub App PEM/webhook secret, external Vault/OpenBao connection SecretID, LDAP service bind, Google/GitHub SSO client secret, Report/Archive S3 access/secret pairs |
| Local account authentication | PostgreSQL using existing password-hash contract | Local KAORI account password; never reversibly encrypted as an integration credential |
| Platform startup cryptographic material | Existing protected startup delivery backed by OpenBao | Flask signing, integration keyring (including previous keys), resolver signing, runtime PostgreSQL and Redis client material |
| Governed secret and cryptographic authority | OpenBao native engines and existing Secrets & PKI contracts | SSH CA signing authority, short-lived SSH certificates, governed automation credentials, PKI/Transit where qualified, explicit provider-managed KV version |
| Independent bootstrap/recovery | Protected target/operator custody or independent KMS/PKI | OpenBao storage DSN, seal/unseal, TLS/bootstrap trust, DB admin/migrator, Redis server bootstrap, disaster-recovery access and backups |

The existing native startup design is retained. Do not relocate working
startup material back into the app DB or create a circular dependency:
the keyring is needed to decrypt app credential ciphertext, and OpenBao
storage credentials must remain accessible before OpenBao starts.
PostgreSQL's separate OpenBao storage database is provider-owned encrypted
storage, never an application API or direct SQL integration.

Static application credentials default to the existing encryption boundary,
even for Report and Archive S3. Do not introduce a blanket migration or
an optional source toggle merely because both mechanisms exist. Explicit
provider-managed references remain valid when a governed use case needs
them; never silently fall back between native, encrypted DB or ENV.
The new installation must not inherit prior native/ENV configuration; the
fresh-only delivery decision above supersedes earlier migration prerequisites. The keyring
protects a database-only compromise, not a compromised authorized runtime
that can decrypt the same credentials. Native provider access controls and
audit offer different isolation; require them where the threat model
demands it, not for every static connection.

### Existing encryption and UI contract

Reuse `app/security/credentials.py` (`EncryptedText`, Fernet,
`enc:v1:`, current/previous keyring, protected-file delivery). Existing
MinIO stores its access identifier in a normal column and its secret in
`EncryptedText`; existing Harbor, GitHub App, Vault/OpenBao and other
models use encrypted credential fields. This is source evidence, not a
claim that every sensitive field is already encrypted. Review actual
fields and legacy serialization; do not place raw secrets into
`configuration_json`, ordinary JSON, logs, audit or evidence. For new
S3 pairs protect both fields, validate/replace as one atomic pair, and
never mix generations or inherit credentials from another profile.

Use existing Violet forms/workspaces and domain service ownership.
CLI is for install/start/stop/doctor/upgrade/backup/restore/bootstrap and
exceptional independent recovery. UI is the normal configure/test/save/
replace/disable interface. Normal users do not run `bao kv put`, enter
OpenBao tokens or RoleIDs, plan LDAP IDs or run publication CLI commands.

- Authorize configuration mutations with existing RBAC/resource scope,
  CSRF and applicable fresh/step-up authentication. TLS and write-only
  password inputs are required; a password field alone is not encryption.
  Do not return stored values, serialize them to connection proof, retain
  them in browser storage, task payloads, logs or audit.
- Test actual provider credentials via the existing adapter. Preserve
  actor-bound, short-lived proof and canonical configuration binding; at
  save, revalidate the supplied secret rather than trusting an earlier
  proof for a different secret. For edit, unchanged means retain the
  existing encrypted value; replace is explicit. Reject ambiguous/partial
  pairs and invalid input; no silent defaults.
- Encrypt static material on the existing persistence boundary and commit
  the credential plus non-secret configuration/revision in one DB
  transaction. Keep last accepted configuration active when a replacement
  cannot be validated. Apply existing session invalidation, authorization
  and cache/readiness generation rules. For Identity Providers preserve
  local break-glass, LDAP TLS/service bind separation and unchanged
  end-user authentication/MFA. Do not require native publication.
- Report and Archive use independent profiles and least-privilege S3
  service credentials; do not use MinIO monitoring/admin credentials by
  default. Qualify actual write/read/delete as applicable, historical
  artifact read/restore, readiness invalidation and Local-only operation.
  Store backend/endpoint/bucket/region and encrypted pair in existing
  domain-owned persistence; the exact schema is a bounded implementation
  decision after checking existing settings ownership. No new generic
  credential database or redundant writer service.
- A DB restore that needs Archive access before the app DB exists must
  have a separately recoverable, narrowly scoped restore identity or
  independently protected recovery envelope. Prove actual paired restore
  before retiring native or legacy Archive delivery. This is exceptional
  recovery custody, not duplicate normal runtime authority.

### OpenBao role in automation and Secrets & PKI

Preserve #5200/#5204, #724 and existing canonical SecretIdentity,
Representation, Version, execution grant and provider-qualified scope.
OpenBao remains the bundled default provider for governed credentials;
external OpenBao and Vault reuse the same provider family and existing
explicit identities without automatic fallback.

For the Kubespray pilot, use reviewed Git source and pinned execution
environment; KAORI authorizes the Plan/run and exact host/SSH principal
scope. The existing Secrets & PKI adapter requests approved material or
short-lived SSH certificate signing from the native provider when
qualified. Signing authority stays at the provider; the worker receives
only the required short-lived material in its isolated execution
boundary, with independent host-key trust and sanitized evidence. Ansible
executes; KAORI orchestrates; Git defines; Evidence proves. Native SSH
secrets engine/certificate roles are a qualification target, not proof
of current live CA issuance or actual Kubespray success. No arbitrary
host access, unconstrained signer or public administrative endpoint.

Use native KV v2 CAS/exact version, ACL, audit and native expiry/revocation
for explicitly governed credential documents. Retain exact provider,
cluster, namespace, mount, version and grant validation; no domain-wide
shortcut for tenant/host/execution boundaries. Use typed material schemas
and independent issuer/target proof where required. DB stores references
and committed sanitized evidence, not duplicate governed secret values.
If cross-store publication is necessary for a governed credential, keep
pending state until native CAS/readback and consumer qualification; do
not imply a distributed atomic transaction.

### Deployment and native workload authentication

One KAORI image and provider adapter, deployment-specific identity.
Use native Auto-Auth/Proxy or Agent only for consumers that actually
need direct OpenBao access or startup delivery. A private proxy is
workload authority; do not deploy a proxy for every registered integration
or IDP. No blanket policy, runtime root, issuer/policy administration,
token ENV or direct-token fallback. Preserve independent operator
authority and read-only status/doctor.

| Environment | Target |
| --- | --- |
| DevContainer / Docker / VM | Retain protected startup delivery; qualify native certificate Auto-Auth/Proxy for remaining native consumers only when an independent renewable PKI identity exists. |
| Kubernetes | Same application image and schemas; Helm/ConfigMap for non-secret inputs; scoped ServiceAccounts/projected audience-bound tokens and native Kubernetes auth for remaining native consumers, private Pod-local Proxy/Agent as required. |

Auto-Auth owns token login/renewal/reauthentication. It does not renew
the underlying workload client certificate. Verify independent PKI,
replacement/revocation and TLS; no custom certificate issuer merely to
replace SecretID rotation. Qualify actual OpenBao 2.7.3 binary/config,
finite token TTL, required self-renew permissions, forced token
forwarding, private network isolation, no stale cache success, sealed/
unavailable denial, wrong identity and exact scope. Use native
configuration documented upstream, not new ad hoc auth code. Existing
startup protected files are sufficient until Agent delivery proves
equivalent exact-version, permissions and recovery semantics. Kubernetes
deployment is separate future qualification.

### Disposable native Proxy qualification (#5756)

From a trusted Linux/WSL Docker host, with the existing exact OpenBao 2.7.3
image already available locally and host Python 3/OpenSSL installed, run:

```bash
python3 -m scripts.devcontainer.qualify_native_proxy
```

This operator-only fixture creates its own non-root, network-none,
read-only-rootfs container; no host bind mounts, exposed ports, existing
provider or deployment credentials. Its independent synthetic CA signs
server, approved reader and negative-control certificates. OpenBao native
certificate authentication and private loopback Proxy use the forced
Auto-Auth token with no cache or token sink. The fixture requires exact
scoped read, wrong-certificate and cross-scope/admin denial, renewal beyond
initial TTL and a new accessor after revocation, and removes only its own
container. Only sanitized stage results are printed. The final marker is
`DISPOSABLE_PROXY_QUALIFICATION=PASS`; any failed stage blocks progression.
A direct positive certificate-login control precedes Proxy startup. On failure,
`PROXY_DIAGNOSTIC` reports fixed categories only, followed by the exact failed
stage (process exit, token lookup/contract, scoped read or forced-token denial).
Raw provider logs, response bodies and tokens are never printed.
The token contract distinguishes the exact initial 30-second creation TTL
from remaining lease duration after native Auto-Auth renewal. Both paths
require a renewable service token, exact fixture-only policy and the exact
90-second explicit maximum lifetime; the direct unrenewed control must
remain within 30 seconds, whereas the Proxy may have already renewed up
to that absolute cap.

Do not require the workload-facing lookup to expose the token accessor.
After revoking the direct certificate-login control, the isolated operator
must observe exactly one baseline accessor, then exactly one additional
accessor for native Auto-Auth. The existing synthetic bootstrap root
queries the provider directly, never through the Proxy for positive
operator evidence. The direct lookup must satisfy the complete token
contract including its nonempty accessor; any visible Proxy accessor
must match. Ambiguous accessors or changed baseline fail closed. The
forced-token denial also checks that the workload cannot list accessors
even with a supplied synthetic root token. Renewal must preserve the
operator-observed accessor past the initial lease; revocation must
invalidate that accessor and a new accessor must be observed alongside
successful scoped read. No token sink, added workload permissions or
production operator integration is introduced.
`TOKEN_CONTRACT_DIAGNOSTIC` reports fixed failing field names only.
See [token renew](https://openbao.org/docs/commands/token/renew/) and
[operator accessors](https://openbao.org/docs/concepts/policies/#root-protected-api-endpoints).

The original 2026-12-01 operator run failed `NATIVE_PROXY`; the follow-up
at `74db6b35a` failed `PROXY_TOKEN_LOOKUP_TOKEN_CONTRACT`. At
`92e349cd6`, pinned TLS, wrong-certificate denial and direct login passed,
and `TOKEN_CONTRACT_DIAGNOSTIC=ACCESSOR` isolated the remaining Proxy lookup
failure. The precise upstream reason for the unavailable accessor is not
established. Independent direct operator evidence replaces reliance on
workload-visible token identity, without weakening lifecycle acceptance.
The maintainer's WSL/Docker run at
`f1aba45db33c336ae42ffe334a69b22940df47ec` passed all ten original
qualification markers. Evidence is recorded in #5756; this qualifies the
disposable token primitive only.

### Independent identity replacement boundary (#5756)

Extend the existing disposable fixture. The synthetic issuer generates
a distinct replacement keypair outside the provider container. The
operator replaces the exact leaf enrollment using the same role and
policy, proves old-certificate login denial, revokes the active token by
accessor, and verifies the Proxy cannot read the previously allowed
resource before replacement delivery. Native cert Auto-Auth with
`reload = true` must recover after delivery with a new accessor, the
exact original token contract and scoped read. Repeat old-certificate
and cross-scope/operator endpoint denial. This exercises explicit
interruption, not atomic pair replacement, overlap, zero downtime or
CRL-based issuer revocation. The replacement private key is synthetic
and retained in the operator process until delivery. The CA key is not
delivered to the provider. The shared disposable container boundary
does not prove deployment identity custody. New markers:
`CERTIFICATE_RETIREMENT`, `CERTIFICATE_REPLACEMENT_FAIL_CLOSED`,
`CERTIFICATE_REPLACEMENT_REAUTHENTICATION`; actual execution required.

| Consumer | Current authority / decision |
| --- | --- |
| Startup material | Exact-version protected files; no OpenBao network access at application startup. Retain. |
| Native internal registration | Existing scoped JWT registration or separately admitted legacy source; no automatic switch. |
| Native checkpoint comparison | Existing independent operator JWT identity and exact startup paths; retain until qualified replacement and paired recovery. |
| Governed Secrets & PKI / automation | Existing provider-qualified grant and worker boundaries (#5200/#5204); select an actual narrowly scoped consumer before Proxy deployment. |
| Report, Archive, LDAP/SSO | Encrypted PostgreSQL successor; no new native identities. Preserve existing transition/recovery paths until accepted migration. |

No independently renewable deployment issuer is established by the
reviewed fresh-install and recovery contracts. Do not use bundled
OpenBao as its own sole bootstrap/recovery certificate authority.
Docker/VM deployment requires an independently approved issuer and
renewal mechanism, protected generation handoff, exact consumer ACL,
expiry/revocation and interrupted replacement tests, independent recovery
with provider unavailable/sealed, and actual workload admission. Select
the real issuer and consumer through existing #5690/#5204 authority;
do not create a KAORI CA or issuer daemon as a workaround. Kubernetes
projected identity remains a separate deployment contract.
See [native cert Auto-Auth](https://openbao.org/docs/agent-and-proxy/autoauth/methods/cert/)
and [certificate auth](https://openbao.org/docs/auth/cert/). Native Auto-Auth
reloads certificate material on authentication attempts; this is not
certificate issuance or renewal.

The extended fixture is not deployment configuration or acceptance of
actual independently renewable identity. Protected-file startup and
independent recovery remain unchanged until equivalence is proven.

Upstream:
[Auto-Auth](https://openbao.org/docs/agent-and-proxy/autoauth/),
[Proxy](https://openbao.org/docs/agent-and-proxy/proxy/),
[SSH](https://openbao.org/docs/secrets/ssh/),
[Kubernetes auth](https://openbao.org/docs/auth/kubernetes/),
[KV v2](https://openbao.org/docs/secrets/kv/kv-v2/).
The pinned version remains unchanged.

### Setup and recovery

```text
Independent bootstrap and recovery custody
  -> PostgreSQL / Redis / OpenBao preparation
  -> native initialize once, unseal, audit, scoped bootstrap and root retirement
  -> retained exact-version protected startup delivery
  -> KAORI migration, admin bootstrap, web/worker/Beat admission
  -> UI-managed encrypted operational configuration
  -> governed Secrets & PKI / automation operations when admitted
```

Keep native operator recovery available without Flask. Retain original
Shamir shares unless an independent native auto-unseal KMS/HSM is
qualified. Never save keys/shares in ordinary ENV or app DB. Coordinate
PostgreSQL backups (including encrypted credential state), OpenBao
storage backups, original keyring/current and previous key history,
independent trust and restore credentials. No forced key regeneration,
mixed-source rollback or automatic reset. Preserve exact current
operating contracts until source migration, rollback and recovery pass.

### Implementation disposition and work order

| Workstream | Decision |
| --- | --- |
| #5632/#5683 | Keep existing native startup/bootstrap and recovery; qualify lifecycle end-to-end, simplify only after accepted successor. |
| #5690 | Limit native Proxy/Auto-Auth and lifetime qualification to remaining real native consumers. Do not build IDP/Report/Archive-specific native publishers, reader roles or custom JWT/SecretID refresh. Existing active native paths remain operational until migration. |
| #5611 | Existing encrypted credential persistence for LDAP/Google/GitHub service secrets, preserve provider identity, revision, actor proof, TLS, session/MFA and Local recovery. Supersede CLI-only LDAP branch `633ef358d4ba63287c9124b98002eba085bbc578`; no planned IDs or native ACL enrollment. |
| #5532/#5609/#5675 | UI-owned independent Report/Archive configuration and encrypted pairs; explicit migration from ENV/native candidate, actual S3 and restore qualification. No new custom publication/rotation work for the DB successor. |
| #5604/#5605 | Maintain only existing admitted legacy expiry/recovery boundary as needed during transition; do not extend new Report SecretID lifecycle code for successor. |
| #5200/#5204/#4800/#4801 | Preserve OpenBao's primary governed credential, native SSH/PKI and Kubespray use case; qualify actual scoped material, host trust and worker-only delivery before Plan/execution. No live mutation authorized. |

Review exact current consumers and data before deletion. No runtime
change in this documentation increment. The existing per-instance KV
schema, native publication/approval, startup keys and external provider
contracts remain valid for their original candidates and recovery.
Retire obsolete paths/scripts only after explicit migration acceptance;
do not delete live KV secrets automatically.

Qualification order: (1) existing setup/startup and encryption keyring
continuity; (2) UI-owned encrypted persistence and exact credential
replacement/negative tests for identity and storage; (3) separate
native workload identity and governed Secrets & PKI qualification for
actual remaining consumers; (4) fresh/upgrade/restart/paired restore and
legacy retirement; (5) Developer Check, Full Admission, functional and
visual UAT, human acceptance; (6) separately approved disposable
Kubespray preflight/Plan/run. CI, protected promotion and real
infrastructure mutation remain HOLD. Disposable native token qualification
is recorded above; no deployment-level runtime success is claimed.


### Report and Archive S3 configuration workspace (#5762)

Use **Reports → Storage → Storage Overview** and **Operations Center → Data
Lifecycle → Archive Storage**. Authorized fresh local sessions can save an
independent encrypted S3 configuration candidate (endpoint, bucket, region,
prefix, addressing style and write-only access/secret pair) after current
KAORI password confirmation. A missing candidate is a valid empty state;
metadata failure is a separate unavailable state and disables mutations.
Archive full-page and workspace requests retain the same permission boundary.
Saving does not change the active backend. Worker verification still requires
an independently deployment-approved destination and exact revision/target
proof; activation and recovery remain separately admitted. Do not reuse a
Report credential for Archive or expose credential values in evidence.

Report candidate verification (#5774) qualifies the full target profile,
including region, prefix, addressing style, CA and independent peer target,
before credential loading and provider operations. The worker must upload
a unique synthetic object, confirm existence, download and compare exact
bytes, delete the object, confirm absence and remove the synthetic download
cache. GET failure, content mismatch or incomplete cleanup cannot publish
proof or active readiness. The Report qualification digest includes the
readback contract version; previously verified Report database revisions
require re-verification. Archive and legacy active verification semantics
remain unchanged. This is candidate qualification, not a destination
cutover: existing Report artifact references do not identify the destination.
Keep activation fenced until retained-artifact compatibility, rollback and
recovery have been separately qualified.

Initial Report S3 activation preflight (#5778) uses the existing committed
artifact summary on Storage Overview. A Local active backend with zero
retained S3 and zero unclassified references is a necessary metadata
condition, not activation approval. Missing or inconsistent counts are
unqualified. Existing S3 references contain object keys without destination
identity; their presence requires independent provenance and recovery
evidence. A successful read from a newly configured bucket does not prove
historical object identity. Preserve retained Local artifacts and the Local
reader. No backend selection, artifact rewriting or S3 access is performed
by this preflight. Before first activation, recheck the exact verified
revision and destination/trust binding, quiesce writers, qualify consistent
web/worker/maintenance configuration and independently recoverable rollback.
Do not use a UI presentation result as an activation receipt. Existing S3
credential replacement or destination migration needs its own bounded
admission and historical evidence, following the exact-locator precedent
in #5688 where applicable.

### Report database consumer qualification (#5781)

The existing Flask `report-credentials-store` command supports two
read-only database actions. Use the exact revision from Storage Overview
after successful worker candidate verification; never pass credentials.

```bash
flask --app run:app report-credentials-store --action verify-database-initial --revision "$REVISION"
flask --app run:app report-credentials-store --action verify-database-runtime --revision "$REVISION"
```

Run the first action in the current Local profile. It requires the latest
verified generation, unchanged exact target/trust proof, Local-only
retained-reference metadata, no native storage overlays and no observed
active canonical jobs or generating Report rows. This deliberately broad
job check is conservative. It is an observation, not a writer fence or
activation receipt. Stop admission and drain through the existing lifecycle
procedure before relying on any subsequent recheck.

Run the second action only in a separately prepared isolated qualification
profile, with the same explicit database source/revision in application
configuration and environment, S3 backend selected, approved destination
and no raw Report S3 credential assignments or incompatible peer source.
Run inside each of web, reports-worker and maintenance-worker. The command
uses the existing database pair resolver to validate decryption, the exact
revision, peer independence and committed proof, then rechecks the digest
and qualified selection. It prints only the revision and non-secret
target/proof digest. Require identical markers across consumers. Matching
markers do not establish common database custody, worker quiescence or
actual provider permissions; verify those independently. Neither action
touches S3, changes application config or publishes active readiness.

The existing governed server `native-preflight.sh` explicitly rejects
database storage selectors. Do not bypass or remove this fence for the
CLI check. Governed activation still requires a staged shared profile,
writer drain/recheck, actual consumer S3 verification, retained Local
access and rollback/recovery including S3 reads for artifacts created
after activation. No server profile mutation or browser activation is
authorized by these qualification actions.

### Offline Report database profile staging (#5784)

The existing host-side `report-candidate-settings.py` supports
`database-stage`. This produces two **offline** profiles from a
root-owned mode-0600 existing Local application profile; never use the
active configuration path as a destination. The input must already
declare the approved literal HTTPS Report endpoint, bucket, region,
prefix and addressing style, explicit Local Report and Archive backends,
an explicitly empty Archive S3 bucket and system trust. Native overlays,
raw S3 credential assignments, existing database pins and private CA
profiles are out of scope. Use the exact revision from the independently
successful initial qualification, not an implicit latest revision.

```bash
sudo python3 deploy/server/report-candidate-settings.py database-stage "$LOCAL_PROFILE" "$REVISION" "$NEW_PRIVATE_STAGE_DIRECTORY"
```

The destination must be a new absolute canonical directory under a
root-owned mode-0700 parent. Outputs are private `s3-write.env` and
`local-write-retain-s3.env`. Both retain all unrelated settings and the
same Report target and database revision. Only the Report write backend
differs. No credential is added or printed. Inspect incomplete stages
independently; never overwrite or replay one automatically. The stage is
not proof of successful database/provider access, or a checkpoint.

Rollback of new writes to Local is different from restoring the old
Local-only profile: after S3 report generation, retain the same exact S3
reader so persisted `s3:<key>` references remain resolvable. Qualify
the retained-reader profile in each isolated consumer using:

```bash
flask --app run:app report-credentials-store --action verify-database-retained-reader --revision "$REVISION"
```

This reuses database runtime qualification with the Local write backend.
It does not make a provider request or prove artifact continuity.
Before admitting a transition, test both profiles using the same
database, Local root and approved S3 destination, with actual report
generation/download and lifecycle reads. Require writer drain, exact
profile/consumer agreement, readiness qualification and independently
recoverable checkpoint custody. After an activation that writes S3
artifacts, do not automatically restore an old database or unpinned
Local profile. Existing governed server database-selector fence remains
in place; these staged profiles are not authorized for live deployment.

### Disposable Report adapter qualification (#5788)

Run on the trusted local Docker host (WSL or Linux) from the exact
review checkout. Use the existing development image with application
dependencies and explicitly selected trusted locally available PostgreSQL
16, MinIO server and Redis 7 images. No image is pulled by the fixture. References
are resolved to immutable local image IDs before creating containers.

```bash
python3 -m scripts.devcontainer.qualify_report_database_storage \
  --app-image "$APP_IMAGE" \
  --postgres-image "$POSTGRES_IMAGE" \
  --s3-image "$S3_IMAGE" \
  --redis-image "$REDIS_IMAGE"
```

The runner creates a uniquely named internal Docker network and four
disposable containers, without published ports or existing volumes or
bind mounts. PostgreSQL, MinIO and Redis data use disposable tmpfs. The runner
generates synthetic credentials and a one-day TLS CA and server
certificate; only the public CA reaches the application. It copies the
tracked `app` and `scripts` trees from the recorded Git SHA into the
temporary non-root application container, not the working-tree secrets
or DevContainer instance/database. Source and local image IDs are
printed; raw logs and credential material are not emitted. Cleanup
targets only IDs created by this invocation. If interrupted, inspect
the uniquely labeled fixture resources independently; do not prune
the working DevContainer.

The fixture uses real PostgreSQL and MinIO with the existing
`ReportStorageCandidate` encrypted persistence, candidate verification
and canonical Report storage adapters. It verifies ciphertext, real
upload/HEAD/GET/delete with cleanup, distinct Local/S3 artifact bytes
across Local -> S3 -> Local-write retaining the same S3 revision,
wrong revision and wrong encryption keyring denial. The S3 certificate
uses the explicitly scoped fixture CA, not production trust admission.

The original adapter fixture (#5788) passed all 11 runtime markers at
`ac59fa61aca24e6de92de0f6343b19237699f209`. Its proof assignment was
synthetic. The extension (#5792) creates the required mapped tables
and foreign-key dependencies in the disposable database, seeds a queued
canonical candidate job with matching task identity, and runs the
existing Celery verification task synchronously in an isolated Flask
context. No direct verification proof assignment remains. After a
fresh database session, the fixture requires terminal success, cleared
active deduplication key, exact revision and matching verification
evidence on the canonical job, and the committed target digest.
It persists synthetic Local and S3 Report references and calls the
existing initial activation preflight: a quiescent Local estate must
pass; active canonical jobs and retained S3 references must deny it.

The #5792 eager fixture passed all 16 runtime markers at
`bce6abdfed69a842126520b0bccfcc8fe33085a1`. That historical run qualified
synchronous canonical task completion and the initial preflight, not
broker delivery. The #5795 extension below supersedes its synthetic
queued-record dispatch path. Synthetic provider administration
credentials and a fresh PostgreSQL bootstrap role remain fixture-only.

### Disposable broker and consumer convergence (#5795)

The extension adds a separately pinned local Redis 7 image (required
`--redis-image`), without published ports, external networks or existing
storage. The broker and result backend use separate Redis databases in
the disposable server. The canonical domain enqueue function now creates
the candidate job and subscriber for a synthetic user and delivers the
existing task to a separate maintenance worker process via Redis, using
the existing Flask context task initialization. Eager execution is disabled.
The original committed proof and preflight controls remain required.

For S3-write and Local-write retained-reader profiles, the controller and
two separately started solo Celery workers (reports and maintenance)
must agree on the exact qualified target proof, configured write backend,
and SHA-256 content of retained Local/S3 artifacts. The worker probe is
fixture-only and does not register a production task. Distinct process IDs,
exact queue registrations, idle worker inspection, empty ready/unacked
broker state before and after graceful shutdown are required. No broker
purge or live service transition is performed.

These are real broker and separate process checks, not full web HTTP,
production prefork/Compose topology, report rendering, deployment profile
replacement, readiness publication, production ACL or independent
checkpoint recovery. The production governed deployment fence remains.

### Guarded database activation preparation (#5797)

The accepted disposable broker run (#5795) passed all 19 runtime markers
at `547a35b8964981f8b5bd23a67c5229df78ddf2c3`. The next increment uses
the existing native candidate lifecycle and paired checkpoint machinery.
It is intentionally **preparation, not activation**. The original
Local application profile remains byte-for-byte unchanged.

On an independently qualified, distinct server candidate target only,
use the exact clean checkout, immutable image, version and verified
Report candidate revision. The target must have an independent Local
Archive profile, explicit approved Report HTTPS destination and system
trust. Follow the existing native lifecycle host custody requirements.

```bash
sudo --preserve-env=KAORI_DEPLOY_ENV_FILE bash deploy/server/deploy.sh \
  --native-report-database-prepare "$IMAGE" "$SOURCE_SHA" "$RELEASE_VERSION" "$REVISION"
```

This is a **planned downtime** operation. Confirm external writers are
fenced and independent checkpoint custody is ready before entering the
existing interactive target confirmation. The action runs under the same
exclusive lifecycle lock and qualified release/profile identity checks.
It stages the two existing private database profiles under
`$KAORI_STATE_DIR/report-database-stage`, compares the exact initial
qualification proof across web, reports-worker and maintenance-worker,
and invalidates stale checkpoint eligibility without deleting any old
checkpoint payloads. The shared drain stops web/Beat, inspects all ten
workers, checks the broker, and stops workers. A one-shot current Local
profile CLI rechecks exact proof and database quiescence after drain;
writer absence, broker state and original/staged profile binding are
checked again.

The existing checkpoint action then captures PostgreSQL, native provider
and instance state, checks the manifest and stops infrastructure.
Only after the eligible checkpoint and staged profile digests match,
and the entire target is stopped, does it publish a private
`report-database-prepared` receipt. It binds project, immutable release,
original profile, provider cluster, candidate revision/proof, staged
profile hash and checkpoint manifest hash. It is not a recovery receipt
or activation authorization. Keep the checkpoint and protected staged
profiles in independent operator custody; never paste them into issues.

Expected markers are `REPORT_DATABASE_PRE_DRAIN=PASS 3/3`,
`REPORT_DATABASE_POST_DRAIN=PASS`, the existing
`NATIVE_SERVER_CHECKPOINT=PASS`, and `REPORT_DATABASE_PREPARATION=PASS`.
Failure leaves original profile, any staged files and checkpoint data
intact. Inspect actual writer/service state before any explicit
recovery; never replay or delete partial preparation automatically.
If the source is fully stopped and its original qualification is
unchanged, the existing `--native-start` may explicitly resume the
original Local target; it invalidates checkpoint eligibility. The
preparation receipt alone is never sufficient to authorize transition.

No profile replacement, S3 write activation, service recreation,
readiness publication or independent restore is performed here.
The governed database-selector fence stays intact. The actual isolated
server preparation, recovery of original/retained-reader state, and
coordinated transition require separate qualification before admission.

### Report database readiness identity (#5800)

Database-backed Report storage now separates shared Redis, process and
request readiness by the explicit database source/revision, configured
write backend, Local root, exact S3 target and bounded CA content.
System trust is an explicit identity. A changed CA at the same path,
an unqualified CA or a mismatched process revision cannot reuse the
previous qualified fingerprint. The existing database source guard
still checks committed metadata before consulting S3 readiness; a
fingerprint is not credential or provider-access proof.

Both Local and S3 observations in an S3-write profile are distinct
from those in a Local-write retained-reader profile. Legacy ENV and
native OpenBao fingerprints are preserved. Cache reads must match
the current fingerprint. Redis publication uses the same identity as
the serialized snapshot, and a probe whose identity changed during
observation fails closed rather than publishing new readiness.

An identity change is not a recovery or activation receipt. A
coordinated profile replacement still requires fenced writers, exact
staged profile and checkpoint binding, explicit invalidation of the
selected profile's readiness (including a previously used fingerprint),
fresh strong worker verification, strict shared readiness convergence
and independent recovery before admission. Do not purge Redis or
treat a lightweight connection probe as proof of write admission.
The governed deployment database-selector fence remains unchanged.

### Stopped preparation revalidation (#5804)

The preparation receipt format is now `report-database-prepared-v2`.
In addition to the original binding, it records the exact eligible
checkpoint path digest and the stopped lifecycle history of every
expected target container (identity, state, start/finish timestamps
and restart count). Older unversioned preparation receipts are not
accepted for the successor. Preserve them as historical evidence;
never upgrade or replay them manually.

On the same isolated candidate target, using the same clean source,
immutable image, version and explicit candidate revision as preparation:

```bash
sudo --preserve-env=KAORI_DEPLOY_ENV_FILE bash deploy/server/deploy.sh \
  --native-report-database-check-prepared "$IMAGE" "$SOURCE_SHA" "$RELEASE_VERSION" "$REVISION"
```

The check holds the existing lifecycle lock and requires the original
qualified Local profile, no pending native activation/upgrade or
recovery fence, the unchanged eligible private checkpoint, exact
source/cluster/image/startup-version/profile metadata and complete
manifest checksums. It rederives both staged profiles byte-for-byte
from the original profile and revision, checks protected file custody,
and compares the exact stopped container inventory and history before
and after validation. Missing/failed Docker observations, changed
profiles, checkpoint pointer, container restart/recreation or invalid
receipt deny the check. The existing native-start invalidates the
eligible checkpoint pointer; a newer backup does not revive an old
preparation receipt.

Expected marker:
`REPORT_DATABASE_PREPARED_REVALIDATION=PASS; source stopped; activation not admitted`.

This is an offline custody and stopped-state observation, not a fresh
provider or database proof, independent checkpoint restore, external
writer fence, or wall-clock authorization. No service is started and
no profile or receipt is changed. The host administrator must maintain
the writer fence. Actual runtime proof and recovery evidence must be
re-established under the same lock before any future replacement.
The governed deployment fence remains in place.

### Strict database readiness at transition (#5807)

After coordinated writer fencing and exact database profile selection,
the existing Report credential CLI can invalidate only the two shared
readiness keys for that selected profile:

```bash
flask --app run:app report-credentials-store \
  --action invalidate-database-readiness --revision "$REVISION"
```

This requires the exact qualified database revision and runtime pair;
it checks Redis deletion and absence of both Local and S3 keys, clears
local caches and rechecks proof. Missing Redis, failed deletion or
profile changes deny the operation. It does not purge other keys or
grant activation. Do not run against an unfenced deployment as a
substitute for the lifecycle transition.

The existing canonical active verification task now requires unique
synthetic content readback, deletion/absence confirmation, unchanged
database profile/proof and actual fresh shared Redis readiness for
database-selected write profiles. The strong result records readback
evidence and must match the queued fingerprint. The shared readiness
reader must observe the exact healthy manual snapshot; best-effort
publication alone is not sufficient. Existing ENV/native verification
is unchanged. For retained-reader Local writes, the strong probe uses
Local and leaves S3 historical reader qualification separate; no S3
write is required for this Local probe.

The extended disposable fixture runs the existing canonical job over
Redis for S3-write, Local-write retained-reader and S3-write recurrence.
It verifies scoped invalidation, fresh shared readiness and preservation
of unrelated Redis state; the recurrent profile must observe its actual
previous forward snapshot before replacing it. Existing adapter,
broker and historical artifact regression markers remain required.
Fixture-only Redis readiness uses database 2, separate from broker and
results. This tests application profiles, not protected server profile
replacement, independently restored checkpoints, production permissions
or a deployment-wide writer fence.

The ordinary lightweight readiness monitor remains a connectivity
observation, not transition authorization. A future guarded lifecycle
must require fresh committed strong verification and matching Redis
evidence before admitting writers. No governed deployment fence is
removed in this increment.

### Consolidated Report database and artifact recovery (#5810)

Run the existing four-image disposable qualification command once.
The fixture now creates a fifth container, an independent fresh
PostgreSQL 16 target with a different synthetic database password.
After forward, retained-reader and recurrent-profile readiness checks,
all fixture workers and broker messages must be drained. A private
archive of the synthetic Local artifact tree and recovery handoff
remain inside the disposable application tmpfs. The host runner uses
the pinned PostgreSQL 16 image's pg_dump and pg_restore, verifies
the recovery database is empty, restores the custom-format dump
transactionally, and stops the source PostgreSQL container before
running a fresh application process.

The recovery process selects the independent restored database,
original exact credential revision, original synthetic encryption
keyring and a distinct Local artifact root restored from the archive.
It must recover the committed proof and exact Local/S3 report references,
read all historical bytes, write a new Local artifact and deny the
wrong keyring while preserving Local reads. The same external fixture
S3 bucket remains available; the fixture removes only its own synthetic
objects after validation. No dump, key or raw provider output is printed.

The four additional markers are RECOVERY_LOCAL_CHECKPOINT,
RECOVERY_POSTGRES_RESTORE, RECOVERY_RETAINED_READER and
RECOVERY_WRONG_KEYRING_DENIED. Together with the 22 readiness/broker
markers, the expected consolidated result is 26/26 PASS. A PASS is
bounded Report credential and artifact recovery using a separate
database container and restored Local directory, not off-host custody,
OpenBao paired native checkpoint recovery, full server profile
replacement, production ACL or deployment admission. The governed
database-selector fence remains intact.

### Coordinated Report database candidate transition (#5813)

The accepted 26/26 disposable run at `820aee02f872d83188090e937927338de1398b10`
qualifies the application credential/adapter, Redis readiness and separate
PostgreSQL/Local artifact recovery. It does not authorize production cutover.
This trial reuses the existing native lifecycle and is restricted to an
independently restored, isolated native server candidate whose predecessor
is still stopped and fenced by the existing paired native recovery contract.
Use the exact clean review source, locally available immutable matching
application image, and the same approved, disposable Report HTTPS test bucket
with system trust and Local Archive. Never use a production bucket. Do not use an active production host.

The consolidated operator sequence is:

1. Prepare the isolated source with the existing native setup command and
   exact immutable identity. Set the explicit non-secret approved HTTPS Report
   destination, region, prefix and path-style fields, Local Report/Archive
   backends and empty Archive bucket in its protected app.env **before** initial
   native installation; do not change the qualified profile afterward. Install
   using the existing native lifecycle. Use the Report Storage UI to save and verify
   the independent database candidate; create and download a Local report.
2. Capture its paired checkpoint (`--native-backup`). Independently prepare
   a different virgin target using the existing `./kaori prepare-recovery
   --environment staging --qualification` path, original protected custody
   and checkpoint. Restore with `--native-restore`; verify native startup,
   UI login, committed candidate, and historical Local download. Keep the
   original source fenced; never resume both targets.
3. On the restored target only, select its canonical deploy.env and same
   exact image, source SHA, release version and verified Report revision.
   Fence external writers before each mutation. The following actions
   each require their existing private interactive confirmation/unseal as
   applicable. Preserve original checkpoint and independent custody.

```bash
sudo --preserve-env=KAORI_DEPLOY_ENV_FILE bash deploy/server/deploy.sh \
  --native-report-database-prepare "$IMAGE" "$SOURCE_SHA" "$RELEASE_VERSION" "$REVISION"
sudo --preserve-env=KAORI_DEPLOY_ENV_FILE bash deploy/server/deploy.sh \
  --native-report-database-activate "$IMAGE" "$SOURCE_SHA" "$RELEASE_VERSION" "$REVISION"
```

Activation revalidates the stopped receipt inside the lifecycle lock and
requires the protected restored-data/material lineage, predecessor fence
and stopped predecessor inventory. It preserves the original profile,
binds pending state to the exact paired profiles, source, image, proof
and checkpoint; restarts only infrastructure first and verifies original
native material and fresh initial proof. Atomic profile replacement is
followed by explicit isolated production-environment validation, bounded
retained artifact download (up to 500 references), scoped Redis invalidation,
maintenance-worker registry admission, fresh canonical strong readback and
exact shared Redis publication. Only then are web and the other workers
recreated, followed by Beat and final verification. The original forward
receipt is retained. No governed release receipt is written.

4. In the restored candidate UI, generate/download an actual new S3 report,
   verify the earlier Local report, readiness and operational job history.
   Keep the S3 artifacts and destination unchanged. Quiesce the operation
   estate; fence external writers again. Execute the bounded retained-reader
   rollback on that running candidate:

```bash
sudo --preserve-env=KAORI_DEPLOY_ENV_FILE bash deploy/server/deploy.sh \
  --native-report-database-rollback "$IMAGE" "$SOURCE_SHA" "$RELEASE_VERSION" "$REVISION"
```

Rollback requires an actual historical S3 reference and successful retained
artifact reads. It captures a **new** paired checkpoint under the S3 profile,
drains/stops the target, rechecks the exact estate and switches only to
the paired Local-write/retained-S3-reader profile. It never restores the
pre-S3 database or falls back to ENV-only Local. Repeat actual new Local
generation/download and both historical downloads; collect sanitized
verification/transition markers and human acceptance.

Expected activation and rollback markers:
`REPORT_DATABASE_CANDIDATE_TRANSITION=PASS mode=s3-write` and
`REPORT_DATABASE_CANDIDATE_TRANSITION=PASS mode=local-write-retain-s3`.
The readback, retained estate, readiness and consumer markers must also pass.
Pending state is written before profile mutation; failure attempts to stop
application writers and preserves the pending receipt, both profile files,
checkpoint payloads and broker. Keep the external fence, inspect actual
container state and do not replay or manually remove receipts.

The default production validator continues to deny database selectors.
Native preflight admits only the exact protected pending/committed Report
candidate receipt, not an environment opt-out; Archive remains fenced.
After database selection, ordinary lifecycle is intentionally restricted to
doctor, stop and the one forward-to-retained rollback. Do not stop and
expect ordinary restart; active-database native backup/restore, later
upgrade, general rotation, off-host custody and recovery after a failed
transaction are not yet admitted. This is a bounded qualification, not
a production deployment or a replacement for Full Admission.

### Storage configuration UX and backend ownership (#5816, #5820, #5821, #5935)

The maintainer's 2026-12-03 decision supersedes the previous development-only
cutoff and legacy migration/recovery requirements. KAORI is in pre-production
development; the normal storage configuration contract is global, independent
of APP_ENV. Report and Archive use separate domain destinations and credentials
with the existing shared Violet Local/S3 choices and Verify & Save action.
The PostgreSQL capability, not the deployment environment, admits the normal
configuration workflow. Local paths are managed, disjoint and verified under
paired runtime ownership. S3 destination and explicit TLS trust are admitted
independently; credentials are encrypted, candidate revisions are immutable,
and a worker verifies write, readback and cleanup before committing selection.
The existing actor/session, CSRF, RBAC, canonical job and audit boundaries apply.

No historical handling checkbox, reader adoption, reference cutoff, provider
object relocation or offline recovery is required to configure a destination.
The configuration-only selector receipt (version 2) records exact target
verification and explicitly has no historical-estate fingerprint. Version 1
receipts are still read without converting existing rows. Existing artifact
records and objects are not changed by Verify & Save; old references without a
valid exact binding do not gain access to a new target. This is not a guarantee
of historical access after a destination change. No production data mutation
or protected promotion is authorized by this source change.

Legacy implementation history below is retained for traceability, not authority
for the normal configuration workflow. Complete retirement of legacy deployment
selectors and the clean startup/restart contract remains tracked by #5822;
runtime and browser UAT and protected admission require executed evidence.

## Historical architecture and implementation increments

The original #5206 proposal and subsequent candidate history follow.
Their previous direct OpenBao ownership of static application secrets,
manual publication and AppRole/SecretID steps are historical operating
contracts only, not the refined target. See PR #5725 for the superseded
intermediate design (all static credentials in OpenBao); the target
above is authoritative.

## Ownership and dependency order

OpenBao v2.7.3 is the bundled default secret provider, with the existing
PostgreSQL service and a separate database/role. Runtime topology and
immutable image identity remain deployment-owned. An external OpenBao or
Vault instance is optional and must never be an implicit fallback for
platform secrets. Reuse the provider-neutral SecretIdentity, version and
scope lifecycle; KAORI does not implement a competing secret engine.

| Configuration class | Existing examples (names only) | Proposed final authority |
| --- | --- | --- |
| Independent OpenBao bootstrap | OpenBao storage DSN, TLS/CA, seal and service authentication roots | Target-owned restricted files / operator-held recovery; never depend on the uninitialized service |
| Deployment identity / public configuration | KAORI_IMAGE, KAORI_COMPOSE_PROJECT, POSTGRES_DB, TRUSTED_HOSTS, KAORI_PUBLIC_BASE_URL | Reviewed deployment/app configuration, not automatically secret material |
| Application runtime secret | SECRET_KEY, INTEGRATION_CREDENTIAL_KEY, DATABASE_URL, REDIS_PASSWORD, REDIS_URL, CELERY_BROKER_URL, CELERY_RESULT_BACKEND, RATELIMIT_STORAGE_URI | Candidate versioned app-runtime secret scope, with independent emergency recovery; migrate in dependency order only |
| Integration / object storage secret | REPORT_S3_ACCESS_KEY_ID, REPORT_S3_SECRET_ACCESS_KEY, ARCHIVE_S3_ACCESS_KEY_ID, ARCHIVE_S3_SECRET_ACCESS_KEY, KAORI_LDAP_BIND_PASSWORD, KAORI_GOOGLE_CLIENT_SECRET, KAORI_GITHUB_CLIENT_SECRET | Versioned service-/integration-specific scopes, no cross-component wildcard |
| Privileged/bootstrap identity | ADMIN_PASSWORD, PostgreSQL admin/migrator credentials, OpenBao root token, unseal shares | Separate controlled bootstrap/recovery; never grant routine web/worker access or place the only copy inside OpenBao |
| Operational configuration | Worker concurrency, retention, schedules, feature flags | Canonical typed application config; candidate versioned settings after separate review; preserve reproducible deployment values |

These are representative variables from the example files, not a complete
inventory or migration instruction. Never dump actual environment values
into an issue, CLI report, evidence or audit. An existing encrypted
integration credential is not safe to migrate merely because its value is
encrypted: preserve decryption/key-rotation compatibility and prove recovery.

```text
Target-owned bootstrap envelope + independent recovery custody
    -> PostgreSQL storage / TLS
    -> OpenBao starts, initializes once, unseals, audit and policies ready
    -> scoped service identity acquires short-lived token
    -> authorized exact-version configuration resolution
    -> typed validation and component-specific runtime activation
    -> KAORI readiness, credential management and audit
```

## Proposed logical scope model

Use separate KV v2 mounts or reviewed exact namespaces/prefixes for
application runtime, integration credentials and automation credentials.
Mount names are to be finalized against the existing provider and #724
scope policy. Store per-consumer typed keys/versions, not a universal
environment dump. Separate read, write/rotate, bootstrap, metadata
observation and break-glass capabilities. Do not use one root token,
blanket KV data permission, or generic UI secret reveal. Native provider
administration remains independent. Bootstrap storage DSN and the only
copy of recovery material cannot live exclusively in OpenBao.

## Phased migration (future work)

1. Inventory variable names, owners, consumers, dependencies, secrecy,
   restart/rotation requirements and validation; no values captured.
2. On verified fresh staging, exercise initialization and synthetic secret
   fixtures. Prove restart, sealed/unavailable fail-closed posture,
   independent recovery and paired PostgreSQL backup/restore.
3. Review one bounded runtime consumer, exact configuration schema,
   provider access policy and immutable version/generation. Validate before
   activation; do not silently fall back to a different value on failure.
4. Separate approved cutover per component; keep legacy copy only for the
   explicitly reviewed rollback window, not indefinite dual-write or
   hidden fallback. Audit metadata, version and result only.
5. After accepted operational and recovery evidence, remove legacy copies
   under a separate reviewed change. Non-secret deployment settings may
   stay declarative where that improves portability and startup.

The long-term objective is minimal host-local bootstrap and simple
operator experience, not putting every setting or its only recovery key
inside the secret backend. A protected first-run trigger can orchestrate
steps but cannot carry recovery keys or reset existing state. Native
`bao` recovery must work when Flask is unavailable.

## Acceptance boundary

No real ENV import, value migration, key generation, secret write,
provider initialization or destructive staging operation is authorized
by this model. #5206 remains open until complete inventory, reviewed
scope/consumer contracts, synthetic simulation and recovery evidence are
accepted. Real migration requires separate bounded implementation
authority and Human UAT.

The internal capability is **KAORI Internal Secret Store** (`secret-store`); the selected provider is OpenBao. Preserve stable capability-level deployment and CLI names, but keep provider-specific transport, identity, native configuration and storage format explicit. A change of provider is a governed migration, not an in-place rename or implicit fallback.

## Credential issuer candidate resolution (#5204)

The initial internal read-only resolver selects the latest persisted issuer
revision across the exact integration instance, namespace and mount before
checking provider, deployment, requested revision or lifecycle. A newer
draft/revoked/mismatched revision denies; no older active key fallback.
It uses an independent non-writing database session, checks the canonical
source state, independent approval metadata, validity window, evidence
reference shape and public-key digest. It returns only a candidate public
verification key; neither the stored evidence reference nor a valid key
proves independent custody, actual provider identity, current credential
version, actor/operation grant or execution permission. No activation,
HTTP route, worker wiring, secret material or provider request is added.
Future governed use must revalidate within the operation admission boundary;
this standalone read is not a durable authorization or concurrency lock.


### Independent credential issuer enrollment authority (#5245)

The approved design separates provider-native Transit Ed25519 key custody
from deployment recovery/attestation authority. The latter retains its
private signing key outside KAORI and the provider under enrollment.
The runtime receives only a read-only operator-managed root pin and current
signed receipts through `/run/kaori/issuer-authority`; missing or writable
authority configuration denies. Do not populate the directory from the web
UI, the provider response, general runtime ENV or synthetic CI fixtures.
No default trust pin is supplied. The deployment operator must separately
qualify mount ownership, read-only flags, native provider cluster identity,
exact scoped short-lived inspection ACL, independent approval, atomic
receipt publication/revocation and anti-rollback controls in disposable UAT.
No live mount, key creation, migration, sign or recovery operation is
introduced by the source resolver.

## First local inventory/config migration slice (#5257)

The canonical Ansible source connection and host assets remain the identity
authority. For the disposable one-control-plane/two-worker pilot, the
`automation-inventory-store` command builds a deterministic KV v2 document
containing the approved source and Kubespray versions, exact host identities,
role topology, SSH endpoints (not credentials), and explicitly selected pod
and service networks. The data is protected in an independently approved
local provider mount; this is not a runnable inventory or an authorization.

Before use, select an existing registered OpenBao or Vault connection and
independently establish its native cluster UUID, TLS trust, mount policy and
audit delivery. Configure the local process with APP_ENV=development,
KAORI_LOCAL_INVENTORY_PROVIDER_ID=<canonical IntegrationInstance ID>,
and KAORI_LOCAL_INVENTORY_KV_MOUNT=<approved disposable KV v2 mount>.
These are local UAT scope selectors, not approved production mount names.
Vault additionally requires the mount in its approved KV v2 configuration.
Use a non-root operator token with at most one hour TTL and native access
only to the exact derived data path. The token is prompted without echo.
Do not use root, a general app credential, or a production store.

`flask automation-inventory-store --help` shows the exact command.
The default is read/compare only. Explicit `--publish` creates the
content-addressed `kubespray/connection-<id>/<digest>` entry using CAS 0,
never updates/deletes a previous version, and reads it back as version 1.
The current source and inventory are rechecked before committing a sanitized
Activity Audit and reference in canonical Ansible connection metadata.
The UI shows the last observed receipt, not live currentness. A failed audit
or concurrent inventory change can leave an unreferenced immutable provider
entry; retry only after reviewing current intent and the exact native version.
This is not a distributed atomic transaction. No secret values are printed,
no ENV is migrated, no host access, credential activation or Plan execution.
Worker consumption of exact current provider versions and its approval
boundary remain separately owned by #5204/#4800/#4801.

### Local Ansible inventory parsing

After publication, repeat the exact command without `--publish` and with
`--check-ansible` in a local operator environment with pinned ansible-core
2.19.15 installed. The exact native KV readback is compared to the current
canonical document, converted to the fixed Kubespray groups
`kube_control_plane`, `kube_node`, `etcd` and `k8s_cluster`, and parsed
with the installed Ansible YAML inventory plugin. The generated inventory
exists only in a private temporary directory; no playbook, SSH, credential
or external inventory plugin is invoked. The parser result is checked for
the exact host/group memberships and allowed network/endpoint fields;
only a sanitized historical result is committed. This is not remote host
preflight, source/EE execution authorization, or a provisioning Plan.

### Candidate destination authority (#5820)
An authenticated verification request may bind a latest encrypted generation to the exact independently deployment-approved destination and TLS trust digest. The approval and verification-request audit share a transaction; the worker cannot create approval. The committed digest is distinct from terminal worker verification evidence. Candidate-only verification can resolve a previously bound destination without legacy endpoint/bucket/region/prefix/addressing declarations, provided its trust identity remains exact and no conflicting peer destination exists. While legacy destination declarations remain, their exact qualification still applies; incomplete or conflicting declarations fail closed. Unbound generations require legacy qualification. This is not an active runtime selector: active readers and writers continue to use the existing deployment-fenced authority. Custom CA custody, fresh destination admission, revocation, activation, retained-reader recovery and ENV retirement are not yet admitted. Do not remove active deployment ENV based on candidate evidence alone.

### Candidate TLS trust custody (#5820)
Authenticated exact-target approval captures bounded public PEM CA material in the same immutable candidate generation. Previously approved generations can backfill only the exact original trust bytes. No private key or mixed PEM file is accepted. Candidate workers materialize the verified CA in a private temporary directory for the operation, with explicit SDK TLS verification even for system trust, and never use a changed legacy CA silently. Candidate qualification can use the committed CA after the legacy file declaration is removed. Active runtime qualification deliberately retains its original deployment trust fence until coordinated activation and recovery are admitted.

### Retained S3 reader qualification (#5821)
The backend-only retained-reference preflight resolves a specifically approved and worker-verified generation, never the latest candidate or an ambient credential. For legacy Report URIs, compare the recorded size and streamed SHA-256 of content from the exact existing reader and candidate; a key or size match alone is insufficient. For Archive, require the full typed historical locator and recorded checksums for data, manifest and supplemental objects. Readback uses isolated temporary caches and never writes/deletes provider objects. The initial bounded preflight rejects estates exceeding 250 registry rows or 1,000 Archive objects rather than sampling. It returns a revision/target/estate fingerprint, not runtime admission; the coordinator must drain writers and recheck scope before changing any reader binding. Independent pre-database recovery remains separately required. No UI or active runtime mutation is introduced.

### Storage runtime operation fence (#5821)
The existing retention-lock approach is extended to a domain-specific shared/exclusive PostgreSQL advisory lock for storage operations. Report generation retains its shared lock from readiness and rendering through artifact registry commit, including failure recovery. Direct save, active verification and integrity scan also participate. Archive execution, reverification and purge hold the Archive lock through registry and cleanup commits; Generated Report archival additionally holds the Report lock before reading supplements or deleting source artifacts. PostgreSQL session-level ownership survives intermediate ORM commits, and contention fails without waiting. SQLite uses a process-local test/development lock, never a cross-process admission claim. The exclusive API is a backend primitive only: it does not grant activation, expose an Apply action or remove legacy authority. A persistent transition fence, worker rollout/convergence, download and remaining direct/CLI paths, exact retained-reader admission, and independent recovery must be completed before invoking any live transition. All old workers must be drained before relying on this cooperative lock.

### Persistent runtime authority and transition intent (#5821)
The `storage_runtime_authority` registry seeds separate Report and Archive rows in `legacy/idle`; it does not infer or switch the existing backend. Active authority fields and requested backend/revision are separate, with a monotonic epoch and unique transition token for stale request rejection. PostgreSQL shared operation ownership checks committed authority on the lock-owning connection; missing rows, draining/failed phases and committed selectors unsupported by the existing adapter deny operation. The internal intent/abort primitives require exclusive ownership and stage Activity Audit in the caller's transaction, which must commit before releasing the lock. They are deliberately not exposed to UI, CLI or workers yet: no provider mutation or activation is supported, no failed-state recovery or rollback is implied. SQLite remains test/development-only. Run the migration before the new runtime code, and drain old workers before relying on the fence. Existing ENV must be retained until exact reader bindings, active adapters, full consumer coverage, independent recovery and qualification are complete.

### Committed S3 operation adapter (#5821)
The operation-owned committed S3 adapter resolves an exact approved and verified generation using only its own stored destination, explicit credential pair and public CA custody; missing custom CA material cannot fall back to a legacy file. The existing cross-domain target independence check remains enforced. The adapter uses explicit HTTPS verification, explicit path/virtual addressing, bounded existing default SDK timeouts, key-prefix validation before transport, and a domain/revision-isolated download cache. TLS material and SDK client are owned for the duration of the operation and cleaned up afterwards. Mutation is denied by default at the adapter boundary; no existing caller opts into write ownership. Retained-reference preflight is the initial read-only consumer and still checks the existing candidate/deployment fence. Existing active runtime selectors remain legacy; no unqualified revision, active writer or retained-reader binding is authorized by this factory alone. Before runtime admission, integrate the authority guard, per-artifact binding, committed Local configuration, egress/redirect policy, recovery, and full consumer/concurrency qualification. Do not remove ENV or treat construction as activation.

### Managed Local profile and artifact reader identity (#5821)
A separate qualified Local profile persists the existing managed root per domain and exact revision; the first migration never creates a new root or silently relocates artifacts. An internal exclusive-lock qualification runs isolated synthetic write/readback/delete in that filesystem, then stages profile metadata and Activity Audit in the caller's transaction. The Report and Archive registries have nullable non-secret `storage_binding` fields. Migration leaves existing references unbound rather than assuming their destination. A binding captures domain, backend, exact revision, target digest and exact complete object set. The read-only resolver requires existing runtime lock ownership, closes its operation scope on exit, rechecks the exact S3 target digest at adapter construction, and denies mismatched identity and access outside the object set; it never falls back to active configuration. A binding alone is not historical content verification. The coordinator must requalify and persist bindings with the registry under drain, and all consumers must use them before activation. Archive pre-DB recovery remains separate. No public route, live authority switch, automatic migration or ENV removal is admitted.

### Initial historical binding persistence (#5821)
The internal initial-binding coordinator requires the exact legacy draining token/epoch and exclusive runtime ownership, locks the complete bounded registry estate (maximum 250 rows/1,000 objects), resolves only explicit retained S3 and qualified Local generations, verifies actual content, rechecks the registry snapshot and stages all bindings and Activity Audit in one caller-owned transaction. Legacy Local Report evidence is full readable content and recorded size on the unchanged root, not a historical checksum claim. Archive requires exact destination locator, matching data/manifest/supplement URIs and stored checksums. Existing different bindings deny the transaction; there is no repinning, URI rewrite, provider mutation, implicit commit or activation. The audit receipt identifies the pre-binding estate fingerprint, not a post-activation admission. Old processes/external writers must already be drained. The coordinator is not exposed to routes or CLI; active/historical consumer integration, retained purge and independent recovery are still required.

### Bound historical read consumers (#5821)
Report detail/restore probes, download, integrity scan, regeneration retained-artifact probe and generated-report archival supplements use exact per-record binding when present, without fallback or active readiness invalidation. A successful legacy regeneration clears the old binding on the new artifact; failure preserves the retained reference and binding. Archive re-verification and download resolve the complete bound data/manifest/supplement object set; bound downloads check stored size/checksum. Legacy unbound behavior remains for the current legacy authority. Bound archive purge, generated-report cleanup and legacy HTTPS locator rewrite are denied until retained mutation admission is implemented. The download operation protects provider I/O and local path resolution, not the entire HTTP response streaming lifetime; that remains a cutover qualification requirement. This does not activate committed writers or permit ENV retirement.

### Committed writer and new registry bindings (#5821)
Shared operation ownership carries the exact runtime selection snapshot from the lock-owning connection. Existing legacy guard remains in force; committed writer integration is not activation. Report generation selects the operation writer and stages the new binding with its final registry commit; legacy generation retains its previous behavior. Archive execution owns a single committed writer through data, supplements, manifest verification and lifecycle commits, stages incremental binding with corresponding recorded metadata, and closes client/CA custody at operation end. The writer derives and validates expected keys, rejects existing keys before upload, tracks only matching returned object keys, checks Report SHA-256 readback, denies deletion and unrelated read scope, and rechecks target digest before binding. The existence check is not a provider atomic conditional write; external writers must be excluded. Failed/incomplete archives must remain non-downloadable; provider/DB atomicity and orphan reconciliation still require qualification. Existing committed selectors remain rejected by the shared guard until all consumers, readiness, recovery and transition admission are complete. No ENV retirement or public activation endpoint.

### Requested target readiness receipt (#5821)
The exact draining transition can stage a persisted, non-secret requested-target proof following fresh synthetic write/readback/delete on the qualified Local root or exact custodied S3 generation. Reuse Report strong verification and Archive data/manifest checksum verification; no active Redis readiness publication. The receipt includes domain, token, epoch, backend, revision, digest, fingerprint and timestamp; verify exact identity and a five-minute freshness window before later admission. Initial intent, abort and failure clear the pending receipt. Proof failure must rollback; a staged proof cannot be silently overwritten. The initial receipt does not establish canonical worker execution, worker convergence, retained purge authority, independent recovery, or activation. No public entry point; existing runtime guard remains legacy-only. Coordinator renewal and recovery handling remain required.

### Retained Archive purge authorization (#5821)
The canonical retention purge dispatches bound Archive records to an exact-generation purge primitive only for committed runtime selection; the current legacy-only guard still prevents its live use. Recheck the persisted enabled retention policy and cutoff, verified registry state, complete typed object metadata, exact binding and historical locator, independent Local roots, and a conservative bounded cross-reference check before mutation. Local references with ambiguous or overlapping roots/symlinks deny mutation. Bound purge is serialized across retention domains; unbound references are denied under committed authority. Initial purge verifies all content and commits a non-downloadable `purge_failed` intent with an exact binding/object fingerprint in existing registry metadata; after that commit reacquire policy and row locks and revalidate the scope. Retries may accept absent objects only with an identical durable intent; verify every remaining object before deleting any and confirm absence after deletion. The caller records terminal lifecycle state or existing failure state. AuditEvent and Notification Delivery exclusions remain. No provider version purge or physical erasure is implied; old readers/external writers and overlapping destination aliases must be excluded by admission. Bound Generated Report source cleanup remains denied pending per-record verified Archive evidence. No new route, UI, ENV retirement or live mutation.

### Committed Generated Report source cleanup (#5821)
The canonical Generated Report archive execution prepares bound source cleanup only under committed ownership of both domains. The archived record includes its non-secret source binding. Reverify the committed archive data, manifest and supplemental copies; correlate the exact archived record, original URI, size and checksum with the current locked Report row and source bytes. Before source delete, persist one exact pending receipt in Archive metadata, reacquire policy/registry locks and recheck source and archive identity. Confirm deletion before removing the Report registry row and clearing the receipt. Interrupted deletion leaves the verified Archive protected against purge; explicit reconciliation is required, not automatic missing-object acceptance. Initial source scope is bounded at 250 records/other references, and requires independent managed Local roots, no alias/external writer, full consumer fencing and recovery evidence before admission. Existing committed runtime guard remains closed. Direct legacy cleanup does not gain bound mutation authority.

### Consolidated initial transition preparation and readiness (#5821)
The initial preparation coordinator owns a clean transaction and exclusive runtime lock, commits the drain intent, qualifies necessary managed Local roots and historical bindings, performs requested target proof, and commits the bindings/proof together. Success remains `draining`; any acknowledged-intent failure records durable `failed` state. Abort after target preparation is denied. Local root overlap requires explicit remediation rather than relocation. Read-only runtime metadata is available for Report status/queued identity, including a fenced state. Exact committed readiness fingerprints include domain/backend/revision/target digest/epoch and do not read legacy domain credentials. The existing strong Report worker verification has a committed adapter path and publishes only full readback/cleanup proof to existing shared readiness; normal committed status reads this evidence rather than probing an ENV adapter. Stale evidence fails closed. Periodic committed health renewal, complete worker/queue convergence, remaining direct/presentation consumers, post-preparation rollback, independent recovery and transport admission remain unresolved. The shared operation guard remains legacy-only, and the preparation coordinator has no public entry point; no live transition is authorized.

### ENV retirement readiness inventory — initial reviewed scope (#5822)
This names-only review covers the pinned application defaults and major storage/retention consumers, deployment examples, Compose entrypoints, native preflight and recovery. It is not a full repository inventory or removal admission. Domain-owned selectors and material: `REPORT_STORAGE_BACKEND`, `ARCHIVE_STORAGE_BACKEND`, the independent `REPORT_S3_*` / `ARCHIVE_S3_*` destination, source, revision, credential, CA and addressing fields, `REPORT_OPENBAO_*` / `ARCHIVE_OPENBAO_*`, and candidate `*_S3_CA_MODE`. Existing native publication markers `KAORI_REPORT_NATIVE_*` / `KAORI_ARCHIVE_NATIVE_*` must be retired only after their deployment/recovery authority is replaced. Domain policy: `REPORT_RETENTION_DAYS`, `REPORT_ARCHIVE_RETENTION_DAYS`, `REPORT_ORPHAN_DETECTION_ENABLED`, `REPORT_SCHEDULE_TIMEZONE`, `REPORT_PDF_CLASSIFICATION`, `ARCHIVE_OBJECT_PREFIX`, `ARCHIVE_PURGE_BATCH_SIZE`, `ARCHIVE_SCHEDULED_DOMAINS`; reconcile with persisted lifecycle/schedule policy and documented defaults. Runtime/platform contracts: `REPORT_LOCAL_STORAGE_DIR`, `ARCHIVE_LOCAL_STORAGE_DIR`, `REPORT_RENDER_STAGING_DIR`, `ARCHIVE_STAGING_DIR`, `REPORT_DOWNLOAD_CACHE_DIR`, `ARCHIVE_DOWNLOAD_CACHE_DIR`, `REPORT_STORAGE_HEALTH_*`, `REPORT_STORAGE_STATUS_CACHE_SECONDS`, bounded Report transport timeouts/retries. Preserve actual mounts and queue topology; remove domain selectors only after independent managed roots and code-owned defaults are proven. Sources reviewed include `app/config/default.py`, `app/config/storage_helpers.py`, `app/artifact_storage/service.py`, Report storage health/S3/state/service, Archive retention service, `.env.example`, `deploy/env/app.env.example`, both candidate env examples, root/server/DevContainer Compose, `native-preflight.sh`, `native-upgrade.sh`, `native-recovery.sh`, and both native active overlays. Existing Archive fallback to Report Local/S3 settings is not a qualified independent configuration. Native preflight still validates legacy/native source flags; recovery still validates checkpoint profile cluster identities. Generic pre-database Archive recovery custody, active consumer and worker admission, S3 egress/redirect control, rollback and actual ENV-free restart/restore remain required. No variables or examples removed by this review.

### Exact S3 request origin enforcement (#5821)
Candidate and committed adapters use explicit credentials/TLS, no ambient proxy or SDK endpoint override, and a Botocore before-send guard on every S3 request. Only the configured HTTPS origin and the exact bucket-derived virtual host (when virtual addressing is selected) are allowed, including retry/redirect paths. Ambiguous host syntax, loopback/link-local literal addresses and non-HTTPS origins are denied. Existing legacy runtime transport is not changed. This is URL-origin enforcement, not DNS/IP pinning, a network egress policy, or authorization for a new destination. DNS aliasing and rebinding must still be controlled by deployment network authority; current exact legacy target approval remains required. No active cutover or ENV retirement.

### Independent pre-database Archive recovery and periodic readiness (#5821)
Native paired checkpoint v2 adds a checksum-covered owner-only Archive recovery catalog for verified retained records, including failed cleanup with complete verified object evidence. V1 checkpoint validation retains its original file inventory and exact source/image/config continuity; it has no offline catalog. Bound S3 catalog entries include only the matching committed CA hash and target digest, never secret or CA bytes. The new offline S3 recovery command reads that catalog and an independently provisioned Archive-only reader file, exact target and CA custody; it does not instantiate the app or connect to application DB/Redis. It checks the catalog and format against the protected checkpoint checksum inventory, streams and checks every data/manifest/supplement object into a new private output directory, verifies manifest correlation, never writes/deletes provider objects, and does not restore the database. Existing Local recovery remains through the checksum-covered instance archive. Operators must validate the complete checkpoint checksum/identity first and retain an independently managed least-privilege read-only reader (not exported runtime credentials). Actual provider permission/restore and checkpoint-v2 compatibility qualification remain required. The committed Report periodic worker path renews exact previously admitted strong readiness via existing write/readback/delete, and does not automatically heal a failed/absent proof. No committed runtime guard relaxation, ENV removal or live action.

### Exact same-destination credential rotation without legacy selectors (#5820)
After legacy destination declarations are removed, a new S3 candidate revision may inherit only the public trust custody of a previously verified identical endpoint, bucket, region, prefix and addressing style for its own domain. Resolve and requalify that exact earlier generation without loading its credentials. The new pair must independently pass the canonical candidate verification. Unapproved target changes still deny; no fresh endpoint admission, automatic credential selection, retained binding repin or live rotation is implied.

### First-time destination approval without domain ENV (#5820)
For a new S3 destination after legacy declarations are absent, reuse the existing `read_authority_file` root-owned/read-only mount contract. `/run/kaori/storage-egress/origins.json` is independent deployment network/trust authority, not domain configuration: version 1 with at most 64 HTTPS origins and `trust: "system"` or exact public CA filename/SHA-256. The UI-selected bucket, region, prefix, addressing, encrypted pair and generation remain committed PostgreSQL authority. Private CA bytes are bounded, checked by hash and the canonical certificate validator before custody. Prior identical verified targets use their original trust. Missing/invalid mount, origin, trust, or conflicting legacy declarations deny; do not automatically fall back or expand the scope. Use the existing site-specific Compose override mechanism to mount this directory read-only for web target staging; do not expose provider credentials in the authority. Actual deployment DNS/egress enforcement, mount provisioning and worker qualification remain necessary. No active runtime guard relaxation.

### Exact retained estate and repeat transitions (#5821)
Requested target proof now includes the complete bounded registry fingerprint (exact bindings, object metadata, status and locator, excluding updated timestamps changed by binding persistence). Recheck it before accepting or explicitly renewing proof. Committed-to-committed switches and rollback preparation reuse the existing durable intent, qualify the requested exact generation or managed Local profile, read every retained object through its historical revision without repinning, and stage a fresh proof. A rollback is a newly prepared explicit target, never implicit legacy fallback. Report historical size-only evidence is not a previously persisted checksum. Old credential generations must remain usable until separately qualified repin. The active receipt is written only by the internal atomic selection transaction, with the previous selector and exact prepared target/estate identity. Shared runtime accepts a committed selector only with its exact receipt; malformed, absent or pending authority fails closed. Writer and readiness recheck the target digest. URI-only Report and generic legacy factories deny committed/fenced state. A committed rollback prepares the exact previous committed target as a new transition; no automatic legacy rollback. The internal selection function has no public route, CLI or task dispatch, and must not be invoked in a deployed estate before actual worker/consumer/recovery admission. No live selection, UI or ENV retirement in this increment.

### Interrupted committed transition recovery (#5821)
An explicit internal recovery transaction can reopen only the last exact committed target after a failed preparation. Validate the old active receipt, fresh target and full retained object readback, synthesize write/readback/delete, then atomically advance the epoch, retain prior rollback identity and clear the failed fence. The original legacy recovery path remains explicitly separate and fenced. Active receipt validation recomputes the exact prepared identity fingerprint and validates the previous selector schema. None of these internal selection/recovery functions is dispatched by a public route or worker yet; actual deployment and worker admission are prerequisites, not inferred from the synthetic proof.


### Reports configuration ownership (#5822, #5856)

The Reports Storage workspace preserves the existing top page navigation
(Storage Overview, Integrity & Verification, Lifecycle Governance).
Its content follows the Generated Reports layout: canonical Hero, independent
four-indicator posture panel, section introduction, then standalone operational
cards. Storage Overview owns inactive Local/S3 inspection and credential
candidate operations through the existing configuration modal, while Integrity
& Verification owns worker evidence and Lifecycle Governance delegates
retention to the existing Data Lifecycle policy.
The Local configuration displays the planned managed destination
`instance/artifact-storage/report`, separately from any active legacy root.
A planned path is not a qualification or activation receipt.

The following is the maintainer-reported configuration inventory (names only,
not environment values). Domain fields are not deployment contracts; runtime
controls should use code-owned safe defaults or generic deployment contracts,
rather than requiring per-domain ENV entries. This table is a migration
classification, not evidence that these variables have been removed.

| Existing name | Target authority | Migration state |
| --- | --- | --- |
| `REPORT_STORAGE_BACKEND` | Committed storage selector | Legacy adoption and worker admission required |
| `REPORT_LOCAL_STORAGE_DIR` | KAORI-managed independent persistent root | Reconcile legacy artifacts; never silently change existing root |
| `REPORT_S3_BUCKET` | Storage UI / exact encrypted configuration generation | Candidate save and verification exist; activation pending |
| `REPORT_S3_REGION` | Storage UI / committed generation | Same |
| `REPORT_S3_ENDPOINT_URL` | Storage UI / admitted origin and trust | Same |
| `REPORT_S3_PREFIX` | Storage UI / exact object scope | Same |
| `REPORT_S3_FORCE_PATH_STYLE` | Storage UI / committed generation | Same |
| `REPORT_S3_ACCESS_KEY_ID`, `REPORT_S3_SECRET_ACCESS_KEY` | Independent encrypted generation | Adopt or explicitly enter both keys; never display them |
| `REPORT_S3_CREDENTIAL_SOURCE`, `REPORT_S3_DATABASE_REVISION`, `REPORT_S3_CA_BUNDLE`, `REPORT_OPENBAO_*` | Committed authority and protected bootstrap/recovery custody | Retire legacy selectors only after admitted recovery; do not discard bootstrap material |
| `REPORT_SCHEDULE_TIMEZONE` | Persisted schedule timezone; domain default policy | Retired from normal ENV; built-in default until saved |
| `REPORT_PDF_CLASSIFICATION` | Reports publication policy | Retired from normal ENV; built-in default until saved |
| `REPORT_RETENTION_DAYS` | Retired; canonical `GENERATED_REPORT_RETENTION_DAYS` | Persisted Data Lifecycle policy takes precedence; no legacy fallback |
| `REPORT_ARCHIVE_RETENTION_DAYS` | Retired; canonical `GENERATED_REPORT_ARCHIVE_RETENTION_DAYS` | Persisted Data Lifecycle policy takes precedence; no legacy fallback |
| `REPORT_ORPHAN_DETECTION_ENABLED` | Governed lifecycle/integrity policy | Audit actual consumers before moving or retiring |
| `REPORT_RENDER_STAGING_DIR` | Managed render scratch directory | Preserve current mount; move to code-owned layout/generic runtime mount contract |
| `REPORT_DOWNLOAD_CACHE_DIR` | Managed transient download cache | Same |
| `REPORT_S3_CONNECT_TIMEOUT_SECONDS` | Code-owned bounded transport default | Remove domain ENV override after legacy transport and recovery qualification |
| `REPORT_S3_READ_TIMEOUT_SECONDS` | Code-owned bounded transport default | Same |
| `REPORT_S3_MAX_ATTEMPTS` | Code-owned bounded retry default | Same |
| `REPORT_STORAGE_STATUS_CACHE_SECONDS` | Code-owned cache policy | Preserve readiness semantics until qualification |
| `REPORT_STORAGE_HEALTH_MONITOR_ENABLED` | Runtime readiness contract | Do not disable required monitoring during cutover |
| `REPORT_STORAGE_HEALTH_INTERVAL_MINUTES` | Code-owned readiness cadence | Keep worker/scheduler aligned |
| `REPORT_STORAGE_HEALTH_STALE_SECONDS` | Code-owned freshness bound | Keep worker/web aligned |
| `REPORT_STORAGE_HEALTH_STATE_TTL_SECONDS` | Code-owned evidence TTL | Keep worker/web aligned |
| `REPORT_STORAGE_HEALTH_CELERY_QUEUE` | Generic deployment worker topology | Retire domain-specific override only after consumer routing evidence |

System ENV remains appropriate for bootstrap secrets, database/broker
connectivity, trusted deployment identity, network and persistent mounts,
generic worker topology, and other system-wide deployment contracts. Report
and Archive storage choices, destinations, domain policies and credentials
must not require domain ENV values after admitted migration. The Archive
counterparts, inherited defaults, native/deployment/recovery scripts and
worker consumers remain in #5822 scope. The existing values must not be
deleted from a running deployment before #5820/#5821 acceptance. This
presentation workstream does not activate a target, relocate files, edit
local ENV or claim ENV-independent operation.

Reports Storage uses a distinct evidence posture per workspace: active storage registry/readiness, worker verification and current completed integrity scan, or effective lifecycle policy. The Overview groups candidate configuration, incidents, retained reference coverage, target, access and ownership in one divided panel. Committed Report presentation resolves exact custodied S3 metadata or the qualified Local root against the active receipt digest; fenced authority exposes no target details and never falls back to legacy. Legacy deployment and credential source remain explicitly labelled until adoption is admitted. Candidate active revision follows the selected runtime authority. These presentation changes neither activate storage nor retire ENV values.


For the fresh-install contract (#5822), Report Domain Defaults use built-in `Asia/Jakarta` and `Internal` values until explicitly saved; both former ENV inputs are retired. PDF, XLSX, CSV and scheduling share the existing policy reader. Earlier adoption notes below describe the superseded ENV-backed path.

Report domain defaults now have a dedicated singleton persisted policy
(`report_domain_policy`). The authorized Reports Storage operator saves the
displayed legacy values or explicitly supplies new ones with fresh local
factor assurance, permission for both storage and schedules, exact revision
and an atomic Activity Audit event. The initial migration creates the table
without guessing or overwriting deployment settings. A missing policy row
continues the existing defaults; once saved, new schedule defaults and newly
rendered PDF classification read only the committed row, including after
restart. Existing schedule timezone and published artifact content are
unchanged. Database/schema failures are not interpreted as missing policy.
Downgrade denies a committed policy. Retention continues to use the existing
Data Lifecycle policy, not this singleton. Storage ENV retirement, Archive
independent recovery, and any orphan-detection consumer retirement remain
gated by #5820/#5821/#5822.


#### First committed Local target and interrupted drain recovery (#5821)

A committed S3 estate without historical Local bindings may qualify its first fixed managed Local root within the drained preparation transaction, after exact retained-estate readback. Existing profiles are revalidated, not recreated; missing current or previous Local identity fails closed. The existing independent-root guard remains authoritative: overlapping roots require separately qualified reconciliation. Only the fixed managed namespace may be created for a first committed Local target; no historical artifact relocation occurs in this path. Explicit committed recovery may also abandon an interrupted `draining` transition under exclusive ownership, with the exact token and epoch, requalifying the previous active target and retained estate before restoring idle authority. Failed recovery requires the exact failure epoch. Legacy recovery, live worker admission, public dispatch and ENV retirement remain separate gates.

Managed Local root qualification also rejects equal or nested filesystem identities, including existing bind-mount aliases, rather than relying solely on textual paths. Inaccessible identity evidence denies qualification. An existing peer committed root must be canonical and present. This does not reconcile an already overlapping legacy estate or move any files; explicit drained relocation and verified historical registry continuity are still required.


#### Paired Local reconciliation, exact historical S3 repin and interrupted cleanup (#5821)

A legacy estate with overlapping Report and Archive Local roots uses the explicit paired coordinator. Both durable drain intents commit together under exclusive PostgreSQL locks in Archive/Report order; the managed destinations are the independent `instance/artifact-storage/archive` and `instance/artifact-storage/report` roots. Only registered, bounded, exact Local objects are copied, using private temporary files and no-replace publication, full source/destination SHA-256 comparison, persisted Archive checksums and directory durability. Aliasing, conflicting destination content, invalid locators, pending lifecycle receipts and unexpected bindings deny preparation. Original artifacts and immutable manifests remain intact. The Archive registry keeps its original locator as historical evidence and binds the copied location only in the same transaction as both prepared profiles and historical bindings. Existing S3 references still require exact qualified retained revisions; an explicit request for both Local selectors is not an inferred fallback. An interrupted preparation retains both durable drain fences and allows exact-token resume of identical copies. Prepared paired selection commits both exact receipts together; neither preparation nor copied files imply live admission. Purge and source cleanup use the qualified independent root identities, not an obsolete peer ENV path once committed authority exists.

A committed S3 transition can explicitly repin references from a specified prior verified credential generation to the requested verified generation only if endpoint, bucket, region, prefix, addressing mode and TLS trust are identical. Verify the bounded retained estate, read every affected object independently using both credential pairs and compare full content; Archive additionally checks the recorded checksums. Recheck exact authority, estate and pending deletion state, then stage all replacement bindings and fresh requested-target proof in the same transaction as the active selection. Ordinary transitions preserve existing bindings. No old credential removal, rollback custody change, recovery-envelope retirement, provider object mutation or arbitrary destination migration is admitted by repin.

Generated Report cleanup persists its count with each registry deletion. Explicit recovery of a single durable pending source-cleanup receipt acquires the canonical Report/retention/Archive locks, rechecks persisted policy, archive data, manifest, supplemental checksums, exact source snapshot and binding, and accepts an absent source only under that receipt; if present, it revalidates the copy before retrying deletion. Count, source registry deletion, receipt removal and Activity Audit commit together. Other records are not retried implicitly. Remaining partial cleanup remains visible. These internal paths require actual operator authorization and deployment qualification before public dispatch; no protected staging promotion, live activation, credential retirement or ENV removal is authorized.

The Report and Archive storage presentation consumers now resolve non-secret active metadata from exact committed selector and target digests. A fenced selector exposes no legacy destination; Archive committed/fenced status does not create directories or issue web-side TCP probes. Historical Archive verification is displayed for an exact matching retained generation and locator only, not merely a matching bucket or root. Report detail health uses the committed managed root or S3 metadata, while candidate selected revision reflects committed authority. These read-side changes do not establish worker convergence or admission.

After an exact active committed receipt is present, S3 candidate admission no longer compares the domain's endpoint, bucket, prefix or TLS material against obsolete legacy ENV. Candidate target approval still requires independent origin/trust admission or a verified identical custodied destination; the stored approved digest and CA are mandatory. Legacy domains retain their deployment fence. Peer isolation uses legacy declarations only while the peer remains legacy and always rejects collision with its retained admitted generations. No activation or old credential retirement follows from candidate approval.


#### Disposable committed runtime qualification (#5821, #5822)

The existing `scripts/devcontainer/qualify_report_database_storage.py`
runner supports `--committed` as a separate qualification mode. It uses
trusted local immutable image IDs, disposable PostgreSQL/Redis and two
isolated TLS MinIO providers with distinct synthetic credential pairs.
No production paths, published ports, live credentials or external volumes
are used. The fixture stages exact candidates, obtains canonical worker
proof for both domains, drains and commits independent Local profiles,
then exercises committed Local → S3 → rollback to Local, retained
Report/Archive content and manifest checksum verification, fresh worker
processes without any domain ENV, and committed Report defaults.
The initial Report artifact probe used the exact registry-bound writer.
The extended fixture below replaces it with canonical inventory CSV
generation and adds independent offline Archive object recovery. Mapped
fixture schema is not a production Alembic migration. The older legacy adapter and
PostgreSQL restore mode remains available without the switch. A missing
marker or cleanup failure denies fixture qualification.

For committed authority, Report render staging and download cache use the
managed instance layout, and new Archive objects use the canonical
`archives` key namespace and managed archive staging directory. Legacy
paths/prefix remain available only on the legacy execution path so existing
artifacts are not moved. The independent recovery custody, public Apply /
Rollback admission, actual report generation, and final ENV removal gates
remain open until real runtime evidence exists. No validation marker is
asserted merely by merging this source.

The committed fixture requires fresh, independently started maintenance and
Reports worker processes at all three active boundaries (initial Local, S3,
and rolled-back Local). Each boundary requires the canonical Report strong
verification receipt (readback, cleanup, exact readiness fingerprint),
exact selector revision/epoch for each domain, historical Report content,
and canonical Archive verification of retained data, manifest and
supplements. The outer runner rejects missing Local/S3 convergence markers.
These are source-level qualification requirements, not executed evidence;
the independently executed offline recovery, native admission and ENV
retirement remain independent gates.

The committed runner also requires a trusted, locally available MinIO Client
image (`--mc-image`); it resolves and records the immutable image ID without
pulling. The client provisions a distinct Archive-only GetObject identity on
the disposable Archive provider with the fixture TLS CA. The native checkpoint
catalog query is shared with the runner through
`deploy/server/archive-recovery-catalog.sql`. After the committed lifecycle
fixture exits, the runner exports the actual catalog from PostgreSQL, builds a
private checksum-covered catalog envelope and stops both PostgreSQL instances
and Redis. The existing offline recovery CLI must recover the retained S3
archive data, manifest and all supplements; the same reader must independently
succeed on HeadObject and be denied PutObject and DeleteObject. Missing evidence
fails the committed qualification. This exercises the offline object-recovery
contract, not full native checkpoint/instance/database restoration; no runtime
PASS or deployment admission is claimed from these changes alone.

#### Committed Report publication and readiness consumers (#5822)

The actual export staging consumer now uses the same authority-aware path
resolver as storage health; the committed writer cannot inherit a legacy
render staging path. The legacy configured path is preserved until migration.
PDF, analytical CSV and analytical XLSX classification consume the same
persisted Report domain policy instead of consulting the obsolete PDF ENV
setting independently. Inventory tabular classification retains its existing
contract. Readiness timing and scheduler routing remain unchanged until cadence,
freshness and TTL can be admitted together. Generated Report retention settings
must be explicitly persisted and qualified before removing migration fallbacks;
changing destructive retention thresholds implicitly is not authorized. These
changes do not retire deployment ENV ahead of qualification.

#### Canonical generated Report lifecycle qualification (#5821)

The committed fixture now seeds two isolated Kubernetes cluster identities
and exact committed inventory generations in PostgreSQL. It dispatches a
real Nodes Inventory CSV job through the existing Reports worker, after
canonical active readiness verification, at the initial Local, active S3
and rolled-back Local boundaries. The canonical download service must return
a ready, registry-bound artifact with exactly the selected current-generation
node and no stale or other-cluster data. The generated binary then enters
the existing Archive retention engine, and independent maintenance and
Reports workers re-verify every retained Report and Archive. The additional
`CANONICAL_REPORT_GENERATION_DOWNLOAD` marker is mandatory; source-only
changes do not assert that it passed. PDF/XLSX and broader report families,
native migration/startup and operator Apply/Rollback still require their
separate acceptance evidence.

#### Cross-process drain and recovery matrix (#5821)

The existing disposable qualification dispatches Generated Report archival
through the canonical Maintenance Worker and requires terminal JobExecution
success, retained checksums, and exact worker PID identity. Before the forward
S3 transition, a separate fixture worker must demonstrate shared/shared
admission and shared/exclusive contention for each domain. After preparation,
wrong token and stale epoch are denied, an intentionally injected Archive
failure and interrupted Report drain deny worker operations, and explicit
recovery requalifies the exact prior Local target. Old transition tokens and
old-epoch Report readiness cannot admit the recovered runtime; all retained
bytes and Archive checksums must remain available. The three new markers are
mandatory. These are disposable fault-injection and concurrency requirements,
not permission to activate an existing installation or a claim of executed
runtime evidence.

#### Committed operation-estate quiescence (#5821)

The internal single-domain and paired-Local coordinator now checks the
committed job registry and incomplete Report/Archive lifecycle records before
preparing or selecting a backend. It follows the native transition preflight's
existing global active-job and generating-Report exclusion, adds the canonical
active Archive status set, and repeats the check before selection commit.
A rejection before intent leaves the prior authority unchanged; a rejection
during selection rolls back the staged selection and preserves the existing
durable fence. This is defense in depth for the existing drained-deployment
contract, not a broker drain, a producer freeze or an operator admission
receipt. Explicit recovery of an interrupted fence remains independently
qualified and is not silently changed into automatic activation.

The disposable matrix also persists a fixture-only queued JobExecution to
prove that an idle advisory lock does not authorize a transition with a
non-quiescent job estate. Preparation must deny without changing active
authority; selection must deny while preserving the exact drain. For each
domain a fixture-only timestamp injection expires its persisted target
receipt: selection must reject that exact stale-proof error, and explicit
renewal must retain the same target and estate fingerprints. The additional
`STALE_STORAGE_PROOF_AND_ACTIVE_ESTATE_DENIED` marker is mandatory; real
provider fault injection and scheduler/producer freeze remain separate.

#### Canonical storage producer fencing (#5821)

Canonical JobExecution creation and broker publication now hold the same
shared storage runtime advisory ownership as the corresponding consumers.
Report generation, Report schedule dispatch and Report storage jobs use
Report ownership; Data Lifecycle jobs use Archive ownership, with Generated
Report retention additionally holding Report ownership in the existing
consumer lock order. Report generation holds ownership through its final
registry association commit. A durable drain or exclusive transition denies
new canonical storage dispatch before worker inspection, job creation or
broker publication. Other job types retain their existing dispatcher behavior.
This closes the cooperating canonical producer race, but does not prove
external producer shutdown, existing broker drain, delivery convergence or
live activation admission.

Report schedule occurrences now acquire the shared producer guard before
creating the run or changing its next due time, and keep it through dispatch
and final association. A transition admission denial skips scheduled
occurrences without advancing their due time and rejects a manual request.
Scheduled Data Lifecycle dispatch reports a bounded transition deferral
without emitting a retention failure or recording a dispatched occurrence.
Only failure while acquiring ownership is classified as a pre-publication
deferral; an uncertain release after a job was committed remains an error.

#### Independent S3 credential rotation qualification (#5821)

The same isolated MinIO Client provisions a distinct scoped non-root replacement
writer per domain on the disposable providers. Canonical candidate Jobs verify
the exact new revisions while the old S3 writers remain selected. The internal
coordinator performs an explicit same-target rotation and atomic historical
reader repin; the fixture checks the peer selector is unchanged, generates
new Report and Archive objects under the rotated writers, and verifies retained
content through separate workers. Explicit rollback to the previous S3 writers
must preserve the rotated historical bindings; a subsequent explicit Local
switch must keep both S3 archives available. Offline recovery uses an independent
read-only Archive identity to recover both S3 archives from the actual catalog
with PostgreSQL and Redis stopped. Old synthetic writers are retained for
rollback; credential revocation or live provider rotation is not authorized.
The committed runner's bounded timeout accommodates the expanded matrix.
No executed qualification is claimed by these source changes.

The durable-fence matrix additionally invokes the actual canonical dispatcher
for Report generation, Generated Report retention and an Archive-only
retention domain while fenced. It requires pre-publication deferral, unchanged
JobExecution count and an empty dedicated broker. The
`FENCED_CANONICAL_PRODUCERS_DENIED` marker is mandatory; it does not represent
a real deployment-wide producer shutdown.


### DEV Report Local relocation preflight

The existing UI-owned Local relocation checks the entire bounded registry inventory under exclusive Report ownership before copying any report: exact source size/content, destination identity, conflicts and available filesystem capacity for missing copies. Matching independent copies may be reused; an estimate does not reserve disk space. Actual copy uses the preflight content digest, verifies source and destination again, and keeps original files. Profile and committed bindings change only in the caller transaction. A failed transaction may leave qualified copies on disk but does not authorize their deletion. The job reports bounded, non-secret capacity/source/conflict failure codes. This does not authorize production relocation, old-root deletion, cross-filesystem mount admission, unbounded migration or exact previous-root rollback.


DEV Report Local same-root configuration also qualifies every registered Local reference before saving; committed relocation validates the old exact artifact bindings before copying or repinning. Report configuration terminal success is tied to the saved runtime epoch and target revision. Legacy DEV Local post-commit readiness requires an isolated write/readback/cleanup proof and readback of the matching published shared readiness, rather than a synthetic existence probe alone. A failed post-commit check is reported as committed with verification incomplete, not as a reverted configuration. Shared web/worker mount identity and actual generated-report download/restart evidence remain admission requirements.


### Built-in Local storage boundary (current DEV Report scope)

Maintainer decision: use the existing shared instance volume only. UI-selected Report roots must be canonical dedicated descendants of `instance/artifact-storage`; the shared root itself, Archive namespaces, other runtime directories, external paths, symlink escapes and detectable nested mounts are denied before directory creation. Worker access qualification and the existing verified relocation transaction remain mandatory. Existing persisted readers are not silently changed by this restriction. The deployment must still supply the shared persistent instance volume; lexical containment and filesystem device checks alone do not prove mount identity across containers or detect every same-device bind mount. Custom host disks, NFS/PVC, multiple approved roots, installer mount/permission provisioning and cross-worker mount admission are deferred design work, not current UI capabilities. No production activation or automatic host privilege elevation.


### DEV Local rejected input and degraded configuration access

Validate the built-in Local destination boundary without filesystem mutation before dispatch; the maintenance worker repeats the check and peer-root qualification before mkdir. Invalid input remains an audited rejection, not a transition. Storage overview health inspection failure rolls back its read transaction and may render the existing permission-guarded Local/S3 configuration modal using metadata-only recovery presentation and the existing encrypted S3 candidate save route, without admitting a fenced runtime or changing active authority. Restore unavailable retained sources before relocation; no automatic reset or fallback to the default root. External paths remain unsupported. Actual exception and current persisted authority must be established for any observed degraded runtime before attempting recovery.

Recovery configuration keeps both backend choices visible and the active selection distinct from the operator's selected destination. S3 candidate metadata is loaded without credential columns; a metadata failure leaves the choice visible but its submission unavailable. Normal worker verification, retained-reader qualification and transaction fencing remain authoritative; choosing S3 cannot silently discard unreadable Local artifacts.


### Generated Reports retained reference presentation

The registry presents size and backend metadata without claiming exact object existence. For bound Report records, qualify the exact stored object identity under shared runtime ownership using metadata only. Active readiness may apply only to the selected target and revision; a different qualified retained binding has unknown current reachability, not a failed active backend. Its download action remains a guarded handoff to the existing exact bound reader. Unqualified bindings and unavailable access remain warning states; a missing object may be asserted only by an exact probe. No per-row provider requests, credential reads or generation lifecycle mutations are authorized by the registry. Detail and download remain the authoritative artifact access paths, including exact size qualification for bound downloads.


### DEV Report new destination admission (#5907)

Before initial committed activation, the DEV PostgreSQL Report operator may select an independent bucket at the exact deployment-declared path-style HTTPS origin using its existing validated TLS trust, or use the independently mounted outbound origin authority for a new origin/addressing style. The complete selected candidate and public CA are bound to the immutable approval digest. A bound DEV candidate is subsequently checked against its stored digest and trust rather than the obsolete own-domain legacy bucket; active and peer isolation still apply. Other environments and Archive keep their existing fences. After a committed transition, existing exact prior generation or independently admitted origin remains required for new targets. Initial activation must never bind unbound S3 reports to a different bucket: the worker rejects with a specific historical qualification error until their original retained reader is independently qualified. Legacy shared-bucket reader custody is scoped to the separate historical read-only role described below; no shared bucket writer, silent repin, or deletion is authorized.

### Original Report S3 read-only custody (#5907)

The initial DEV Report S3 transition can stage a second immutable encrypted generation with `retained_read_only=true` for the original deployment-declared bucket and nonempty prefix. The operator supplies a separate provider-side GetObject/HeadObject read-only credential pair for that prefix; the provider policy must be provisioned and reviewed independently. A credential pair is not proof of provider IAM policy. Shared legacy buckets are tolerated only for original read-only access where the legacy peer prefix is nonempty and nonoverlapping, and no previously admitted Archive bucket conflicts. The role is included in the approved and verified digest, excluded from normal candidate selection, and denied by ordinary qualification, writer, cleanup and purge paths. Its keys are limited to registered historical Report objects; no old-bucket synthetic writes or deletions are performed. The original reader must pass full bounded key/size readback under exclusive ownership before original bindings, new target readiness and activation can commit together. The worker rechecks all retained objects before commit. New writes require a distinct bucket, independent credentials and the normal writable candidate. No historical file is moved or overwritten. If original proof fails, active authority remains unchanged. Unverified historical generations remain inactive encrypted records and cannot reserve a writer destination. Only verified historical generations reserve their bucket; an admitted writer still reserves its target before worker verification. Both original-reader qualification paths serialize the final writer/peer conflict checks and readback with the existing storage-target advisory transaction lock. If a writer has been admitted after reader staging, qualification fails closed before provider access. A failed or undelivered reader request does not grant access or permanently reserve a bucket; no automatic credential-row deletion or provider mutation is authorized. Own-domain legacy destination and credentials can be retired only after actual committed Local/S3 readback and restart evidence; peer isolation declarations and independent outbound trust remain deployment responsibility. Legacy read-only generation is not eligible for credential repin or source deletion; its lifecycle migration/retirement requires a separately admitted policy. DEV only; production promotion requires full admission.

### Explicit historical artifact disposition (#5907)

Report DEV storage destination changes default to Retain Historical Access. An explicit Disconnect choice requires operator acknowledgement and a fingerprint of the previous S3 scope (epoch, destination, exact reference identities, sizes, lifecycle state and job linkage). Initial legacy S3 references or the exact currently active committed S3 revision are eligible; unrelated historical revisions and Local artifacts are retained. A same-destination credential rotation cannot disconnect, and already-active legacy Local configuration cannot disconnect unrelated S3 reports. Worker recomputes the scope while holding exclusive ownership, rejects active generation jobs and commits the detachment evidence, new verified target and retained bindings together. The original URI, binding, size, destination and operator decision remain in `Report.storage_disconnect`; operational file URI/binding are cleared to prevent any legacy or active-target fallback. No original file or record is deleted. Registry and detail distinguish disconnected storage from outage; download and in-place regeneration are denied, and lifecycle cleanup holds those records. New reports use the new destination and may differ from historical content. Restoring access to a disconnected record requires a separately qualified recovery operation; no automatic reattachment, migration or destructive cleanup is admitted. Existing Archive behavior is unchanged.

### Reconnecting disconnected Report access (#5907)

The Generated Report detail exposes Restore Historical Access for eligible disconnected records in the committed DEV PostgreSQL runtime. Recovery is per record and cannot select or mutate the active destination. The operator reviews the original bucket/prefix/origin; the request carries only the server-derived evidence fingerprint and, for previously unbound references, a dedicated read-only credential pair. The exact previously bound generation is reused without requesting or displaying credentials. For an unbound original, a separate encrypted read-only revision requires the exact original legacy declaration/trust or the independent outbound origin authority after ENV retirement; it must not conflict with an admitted writer. Previously bound generations with invalid or expired credentials require separately governed reader rotation; this operation cannot silently repin them. The maintenance worker revalidates actor/session generation, active epoch, disconnected evidence, original profile and exact key/size readback under the exclusive runtime fence. The original binding and URI are restored only on success, atomically with canonical job success and the audit receipt preserving disconnect evidence. No provider write, delete, migration, active selection or Archive mutation is performed. Legacy records have no historical checksum; key/size/full readback is not proof of byte identity against an original checksum. Failed qualification preserves the disconnected state. Report detail polls requester-owned job evidence and shows bounded in-progress, restored or incomplete feedback.

### Historical disposition acknowledgement preflight (#5909)

DEV Report configuration rejects a missing or invalid Disconnect acknowledgement before saving candidate credentials, qualifying S3 TLS trust, or validating a Local destination. The exact server-owned scope and changed-destination checks remain mandatory before queueing, with the worker independently rechecking the scope under the existing exclusive fence. In the shared native configuration dialog, Retain hides and clears the acknowledgement; Disconnect exposes the required checkbox and disables Verify & Save until checked. Direct POST cannot bypass the server preflight. Once acknowledged, all existing candidate admission, independent outbound trust, audit and worker checks remain in force; an actual TLS error is still reported separately. No schema, provider or active selector changes are introduced by this correction.

### Existing DEV private CA trust adoption (#5911)

Reuse the persistent provider trust convention from #4775 and #5686. DEV PostgreSQL Report target admission can explicitly capture the existing deployment-owned `AWS_CA_BUNDLE` public CA bytes when qualifying the declared legacy HTTPS destination (including the existing same-origin path-style bucket admission) or the exact original historical destination. An explicit `REPORT_S3_CA_BUNDLE` takes precedence. The legacy path must be absolute when adopting ambient trust; the bounded PEM validator rejects invalid/mixed material. No CA bytes or private key are committed to Git. The admitted revision stores and digests its own public CA; subsequent candidate/committed and retained-reader connections explicitly use that CA or explicit SDK default verification. The unrelated process-wide AWS path is not a runtime authority for those DEV Report connections and cannot override the stored proof. New origins/addressing changes still require independent outbound admission; the legacy CA is never an automatic grant for another origin. Existing Archive and non-DEV/native ambient-trust fences remain unchanged. No environment removal or global trust-store change is required. Verify actual private-CA hostname/chain, worker readback, historical restore and restart in the operator runtime before acceptance.


### Provider-neutral storage TLS selection (#5920)

Artifact Storage is independent from Object Storage Integration. DEV Report configuration explicitly selects System CA Trust or Custom CA Trust. The operator selects the expected trust mode; the server resolves material through the existing exact legacy admission, prior qualified identical target, or independent outbound authority. The selection must agree with that material before candidate approval, audit and dispatch. Existing qualified candidate metadata shows the mode only. No arbitrary CA approval/path, integration-specific CA fallback, certificate verification bypass or new trust store is introduced. Immutable generation proof continues to digest exact public CA bytes (or explicit system trust). A mode change cannot silently replace existing target trust; independently governed trust rotation remains separate. The UI change is limited to admitted DEV Report activation; Archive/native activation is not expanded.

For ENV-independent new destination and previously unbound historical recovery, provision the existing `/run/kaori/storage-egress` authority in the deployment, not a Report/Archive ENV selector. Each admitted HTTPS origin is provider-neutral. For example, the manifest shape is:

```json
{
  "schema_version": 1,
  "origins": [
    {"origin": "https://s3.example.com", "trust": "system"},
    {
      "origin": "https://private-s3.example.invalid:9000",
      "trust": {"file": "private-s3-ca.pem", "sha256": "<exact SHA-256 of the approved public PEM>"}
    }
  ]
}
```

The example is illustrative only; use independently approved actual origins and actual SHA-256, not placeholders. The manifest and public CA files must be root-owned regular files, not symlinks, not group/other writable, within the existing authority reader's 16 KiB per-file limit. Mount the directory actually read-only using the existing site-specific Compose host override for the web process (DevContainer workspace) and maintenance worker, which rechecks original trust during historical recovery. A provider integration certificate can be reused only if independently approved for that exact storage endpoint; neither its filename nor its integration registration grants storage trust. System trust does not require a custom CA file. Preserve existing authority entries when adding an origin; do not overwrite another provider's policy. Actual DNS/egress enforcement is a separate deployment boundary. Qualify both consumers and the exact original read-only credential, restore/download the retained artifact, and prove ENV-free restart before retirement under #5919. No live authority provisioning or removal is inferred from this source change.


### Report storage Custom CA upload and modal hierarchy (#5922)

The DEV Report Storage dialog separates destination/credentials, TLS Trust and Historical Artifact Handling using shared Violet form and dialog primitives. System CA Trust hides and disables the public CA file input and clears any selected file. Custom CA Trust reveals it. The existing exact verified destination may reuse custodied CA bytes; a new custom-CA destination requires the approved PEM file. Multipart native/HTMX POST accepts exactly one named file, bounded at 1 MiB, and rejects empty, duplicate, unknown file fields, invalid/mixed PEM, and mismatched material. Uploaded bytes are evidence of operator intent, not independent outbound authority: the existing admitted material must match byte for byte, and only that qualified material is stored in the immutable candidate. Upload does not provision a new origin, authorize CA replacement, or accept a private key. No uploaded file name or raw bytes are included in audit or feedback. System trust rejects supplied custom material. Existing approved origin manifest, CA hash and root-owned read-only mount requirements remain unchanged. Existing historic Retain/Disconnect acknowledgement and exact worker qualification remain mandatory. No schema change.


### Independent Archive candidate trust and migration boundary (#5929)

DEV PostgreSQL Archive manual configuration reuses the shared System/Custom CA controls and bounded upload reader. The selected backend label reads the actual Archive runtime posture, not the legacy ENV selector. Manual candidate Save requires strict current-password proof, exact revision and independent origin/CA admission; while legacy Archive declarations exist the target must still match all independently declared Archive destination fields. Archive never adopts the ambient Report CA. An approved candidate uses its explicit custodied TLS material for worker verification; non-development/native admission fences are unchanged. A new custom target requires matching public PEM bytes. Saved candidates are inactive. Existing canonical synthetic verification is separate and is not activation, historical verification or independent recovery proof.

For migration, establish an approved provider-neutral origin manifest and read-only CA authority for both web and maintenance consumers, save and qualify the Archive candidate, then qualify exact retained Archive data/manifest/supplement bindings and independent offline recovery (protected checkpoint catalog plus separately provisioned exact read-only recovery credentials). Only after coordinated drain, worker readiness, selector admission and real archive/verify/restore UAT can Archive be committed and legacy Report/Archive ENV retired. Preserve the current Archive configuration and recovery material until acceptance under #5821/#5822/#5919. No automatic deletion or implicit ENV fallback after a committed selector.


### DevContainer independent storage trust provisioning (#5931)

The existing DevContainer includes `secrets/devcontainer/compose.host-overrides.yml` after the canonical Compose files and preserves it on initialization. Merge the optional read-only storage-egress bind example from `.devcontainer/examples/compose.host-overrides.yml.example` into that ignored overlay; preserve existing service entries and host aliases. Provision the directory on the Docker host outside the workspace's writable bind. `/etc/kaori/storage-egress` is an illustrative host path, not a required location. The container target is fixed at `/run/kaori/storage-egress`. Use long-form bind options with `create_host_path: false` to avoid silently creating an empty directory. Only the web/workspace and maintenance worker need this staging/recovery authority; committed readers and writers use stored CA custody. No S3 credentials, private keys or legacy storage variables belong in this directory. Root ownership, non-writability by group/other, actual read-only mount and exact PEM SHA-256 remain mandatory. The site owner approves every HTTPS origin independently. Public CA material may be shared between consumers only if approved for that origin; provider integration naming does not establish approval.

After validating the existing Compose target with `config --quiet`, use the normal DevContainer rebuild/reopen procedure (not volume removal) so both consumers receive the bind. Read-only admission checks can call `require_new_target_trust(endpoint_url)` using exact configured endpoints; do not print the returned PEM. Check both consumers. Save and verify the independent Archive candidate, but keep the current Archive selector and legacy ENV until the existing committed fixture runner and actual offline recovery/activation gates are qualified. The commented example does not automatically provision a host authority or confer deployment admission.


### Archive storage configuration modal alignment (#5929)

The DEV Archive modal reuses the Report destination and TLS fieldsets and shared dialog footer. The inactive Local view shows the declared managed root (when available), without an unqualified activation action or editable path. The primary S3 action is Verify & Save Candidate: the admitted DEV session authorizes the atomic candidate save and subsequent canonical verification enqueue, as specified in the DEV Archive session parity section below. A dispatch failure leaves the saved inactive candidate and reports the distinct outcome; a retry requires an admitted session and exact revision. The existing non-DEV flow remains separate and requires strict current-password proof. Candidate verification is not active selection, historical reader qualification, independent restore or ENV retirement. Those gates remain under #5931 and #5822.


### DEV Archive session parity (#5929)

The maintainer explicitly approved the same DEV PostgreSQL session-based admission as the Report simple storage configuration flow. Only the combined Archive candidate save/verify request and explicit saved-candidate verification retry omit the additional KAORI password. Both require the existing CSRF validation, locked active local actor, matching authenticated session generation, lifecycle permission and rate limits; no global session freshness change is made. Non-DEV requests, legacy/manual candidate save/adoption and verification without the DEV-specific flow retain strict current-password proof. Independent TLS admission, inactive candidate state, worker verification and activation/recovery gates are unchanged.


### Explicit DEV Archive clean cutoff (#5935)

The maintainer authorizes an alternative DEV PostgreSQL-only clean cutoff rather than requiring historical object recovery before exercising new storage. This supersedes the earlier DEV UI activation hold only for the explicit acknowledged cutoff path; it does not change the native/non-development recovery admission. Local Verify & Save qualifies a dedicated managed instance/artifact-storage/archive root (or reuses an already qualified Local profile). S3 Verify & Save saves an independently approved encrypted candidate and queues the canonical maintenance apply job. For the first S3 activation on legacy authority, existing exact legacy destination admission still applies; select Local first to retire that selector before admitting a different independent S3 destination. Independent TLS origin policy and provider certificate validation are not bypassed.

The job checks DEV PostgreSQL, exact actor/session generation, epoch, candidate, canonical job identity, quiescence and exclusive runtime ownership. The old retained archive registry entries are marked Disconnected, storing original locator/binding metadata in storage_disconnect, clearing live backend/key/URI/binding fields. Their original data and manifest checksums and sizes remain in registry metadata. No historical objects or source records are deleted, moved, rewritten or re-read. They are not eligible for download, verify, purge or native recovery catalog. The acknowledgement applies to all existing retained archive references on each cutover, including a same-backend reconfiguration; old Archive access is not restored by selecting a former destination. The worker uses existing Local/S3 synthetic target proof and exact activation receipt, committing the selection, cutoff, audit and terminal job success together; exceptions rollback the transaction. Candidate save is separate and may remain after failure. This is disposable DEV test behavior, not a substitute for historical recovery, deployment qualification or ENV-free restart acceptance. No change to Report storage authority.


### DEV Archive Local path parity (#5935 follow-up)

Archive Local Storage Location is editable using the same managed-directory validation and shared form styling as Report. The exact submitted path is carried in the canonical job, revalidated and qualified under paired exclusive storage locks; the verified Local profile and active receipt are committed together with the explicit DEV historical cutoff. A changed root receives a new profile revision. No historical files are copied, deleted or read for recovery. The root must be a canonical directory under the instance artifact-storage volume, not a peer directory, symlink, nested mount or overlapping Report profile. The existing Report boundary behavior is preserved via the shared validator. Acknowledgement remains required and the footer action is disabled until checked. No native/nonDEV path is enabled.


> Superseded design history: the DEV-only Archive cutoff and Report historical migration sections above are not the current normal configuration contract. See the global storage configuration authority under #5816 and #5821.

# KAORI internal configuration and secret bootstrap model (#5206)

Status: maintainer-selected target design, consolidated by #5723 on
2026-12-01 WIB. Source baseline `3ae7d2e17c1711707debe19e90408a63e4a00d63`
on `kaori/review/staging-uat`. Implementation and executable admission
remain open under #5632, #5683, #5690 and #5611. This change authorizes
design only, not changes to deployed secrets, policy, data or service
availability. Existing source/runtime and recovery behavior remains
authoritative for operating current targets until the corresponding
successor is admitted.

See the [names-only inventory](internal-secret-configuration-inventory.md),
[server profile](../../deploy/server/secret-store/README.md),
[native runtime history](../../deploy/server/secret-store/REPORT_RUNTIME.md)
and [fresh installation](../../deploy/server/secret-store/FRESH_INSTALL.md).
The target contract in this section supersedes conflicting earlier
proposals for per-instance role enrollment, manual optional-domain
publication and custom token renewal. The remaining historical increments
below record existing behavior, not additional target requirements.

## Native-first target architecture

**OpenBao manages secrets; PostgreSQL manages configuration and state;
KAORI manages integrations, operations and governance.**

Native provider capability first; existing shared implementation second;
declarative configuration before custom code. Keep one application
image and one existing Secrets & PKI provider adapter. No generic secret
reveal UI, parallel secret store, custom token manager, custom PKI issuer,
Kubernetes secret operator or provider administration clone.

```mermaid
flowchart TD
    UI["KAORI UI / API"] --> App["Existing domain services"]
    App --> DB["PostgreSQL: configuration, references, state, audit"]
    App --> Adapter["Existing OpenBao / KV v2 adapter"]
    Adapter --> Proxy["Private OpenBao Proxy: native Auto-Auth"]
    Proxy --> Bao["OpenBao Server: auth, ACL, KV v2, audit"]
    Bao --> Agent["OpenBao Agent: startup delivery when qualified"]
    Agent --> Files["Protected, exact-version startup files"]
    Files --> App
    Setup["Setup CLI / deployment operator"] -. "one-time bootstrap" .-> Bao
    Trust["Independent PKI / platform identity / recovery custody"] --> Proxy
    Trust --> Bao
```

Proxy represents an independent trust boundary per workload authority,
not a public/shared proxy for the entire application. Agent is a delivery
option for startup files; do not run Agent and Proxy merely to duplicate
the same functionality. Keep the already implemented protected startup
files until native templating has demonstrated equal recovery semantics.

### Configuration ownership

| Class | Authority | Examples and boundaries |
| --- | --- | --- |
| Deployment | Git, reviewed HCL/YAML/Compose/Helm values, non-secret target ENV | Image digest, hostname, ports, endpoints, TLS trust references, resources, service topology and ACL declarations. No credentials in Git or ordinary environment. |
| Application | PostgreSQL through existing domain service | LDAP URI, bind DN, TLS mode, identity mapping, S3 endpoint/bucket, provider instance state, preferences, schedules, committed store/cluster/path/version references and audit. Non-secret deployment defaults may remain declarative. |
| Secret material | OpenBao KV v2 | Startup signing/encryption/DB/client keys, LDAP service bind, OAuth client secrets, S3 pairs and other admitted integration credentials. Atomic typed documents, not a universal ENV dump. |
| Independent bootstrap and recovery | Target-owned restricted custody, external PKI/KMS/HSM where available | OpenBao storage authentication, server/client TLS trust, independent workload identities, DB administrator/migrator and Redis server bootstrap material, seal/unseal authority, original recovery backups. Never put the only copy inside the dependent OpenBao. |

Retain dedicated OpenBao PostgreSQL storage database and role; never read
its internal tables from the app. Existing signing/encryption history,
runtime DB identity and independent Redis bootstrap must survive restart,
upgrade and recovery. Do not regenerate stable keys or silently move
operational configuration from PostgreSQL to KV.

### Deployment and workload authentication

| Environment | Target |
| --- | --- |
| Development / DevContainer | Native Proxy with certificate Auto-Auth, independently issued scoped client identity; local delivery and network isolation equivalent to server. |
| Staging / Production Docker / VM | Same image and adapter; native Proxy colocated with the consumer or on a dedicated restricted workload network. Certificate Auto-Auth with verified server TLS and an independent, existing renewable PKI source. |
| Future Kubernetes | Same image/adapter and secret schema; Helm values/ConfigMap for non-secret deployment inputs; native Kubernetes auth with dedicated ServiceAccounts, projected short-lived audience-bound tokens, and private Pod-local Proxy/Agent where needed. |

Certificate auth is the selected Docker/VM candidate, not yet an admitted
runtime: use an existing independent CA/issuer, unique scoped client
certificates/keys, explicit cert role binding, renewal and revocation.
OpenBao Proxy reads replacement key pairs on reauthentication with
`reload = true`; it does not issue or renew the client certificate.
Qualify expiry, replacement, revocation and bounded recovery with actual
issuer and trust chain. Do not confuse the OpenBao listener CA with the
workload client-auth CA. If the target has no independently recoverable
PKI renewal mechanism, admission stays HOLD; do not silently substitute
static token, unlimited SecretID or a custom issuer. Kubernetes qualification
must bind exact namespace, ServiceAccount and audience, and prove TokenReview
and projected-token refresh, without broad cluster RBAC. Do not deploy
Kubernetes-specific behavior in the application.

Native Auto-Auth owns login, renewal and reauthentication. Use finite
service tokens with reviewed TTL and explicit maximum (qualification
fixture: 5m initial TTL, 15m explicit maximum, no default policy).
Permit only required self-renewal/lookup, and revocation when needed.
Never grant runtime root, auth mount or policy administration, arbitrary
token creation, issuer access, seal administration, or unlimited TTL.
Current five-minute batch-token checks are specific to the previous
protocol; qualify a separate native Proxy contract before replacing them.
No manual token input, token sink, token ENV, persistent cache or secret
cache in the initial Proxy profile.

The private Proxy endpoint carries workload authority. Restrict access to
its consumer; never expose through public ingress, host port or shared
general application network. Pod-local loopback is suitable for a single
trust boundary. In Compose, a dedicated isolated network with authenticated
TLS or a shared network namespace must be qualified; loopback in a separate
container is not reachable by the app by default. Forbid arbitrary caller
endpoints, redirects, environment proxy and CA fallback. Force the native
token and require the OpenBao request header on the listener; the header
is not authentication. KAORI must use an explicitly selected internal
transport, keep external registered OpenBao/Vault transport unchanged,
pin the expected native cluster and exact versions, and fail closed.
No direct-token fallback on Proxy outage. Readiness probes are read-only
and metadata-only.

Illustrative, not deployable until the isolated pinned-image qualification
passes. Replace file locations and role with the approved target-specific
values; do not commit private keys or client certificates.

```hcl
vault {
  address = "https://secret-store:8200"
  ca_cert = "/run/kaori/trust/openbao-ca.pem"
}
auto_auth {
  method "cert" {
    mount_path = "auth/kaori-workload-cert"
    config = {
      name        = "kaori-ldap-reader"
      ca_cert     = "/run/kaori/trust/openbao-ca.pem"
      client_cert = "/run/kaori/identity/client.pem"
      client_key  = "/run/kaori/identity/client-key.pem"
      reload      = true
    }
  }
}
api_proxy {
  use_auto_auth_token = "force"
}
listener "tcp" {
  address                = "127.0.0.1:8100"
  tls_disable            = true
  require_request_header = true
}
```

Use `bao proxy -config=<approved-hcl>` in the pinned official distribution.
The loopback example is only valid inside the same restricted namespace.
Kubernetes substitutes the native `kubernetes` Auto-Auth method, exact
role and projected token path; the application interface does not change.
No cache block, no sink and no custom refresh daemon.

### ACL and secret identity decision

Keep current mounts (`kaori-config`, `kaori-automation`), canonical typed
schemas, provider ownership and exact per-instance KV references.
Do not rename existing paths or move automation credentials as part of
this redesign.

For ordinary integration management, select bounded domain/workload ACLs
rather than creating auth roles for each dynamically registered provider.
One responsibility can access the required instances in its own domain;
read and publish/replace capabilities are distinct where workload
boundaries permit. A single shared web process reaching several proxies
can exercise their combined permissions if compromised; logical role
separation is not process isolation. Measure and explicitly accept this
blast radius before cutover. Existing per-instance native roles remain
in effect until the domain successor is qualified. When a tenant or
integration requires native per-instance isolation, that is a different
security boundary requiring independent workload enrollment; do not
claim domain ACLs offer that isolation.

| Workload responsibility | Native KV scope | Capability |
| --- | --- | --- |
| Startup delivery | Existing exact startup document paths per consumer | Read only, no policy or key issuance |
| LDAP runtime | `kaori-config/data/identity-providers/ldap/+` and matching metadata | Read exact version, no write/list/delete |
| LDAP configuration authority | Same LDAP-only data path and metadata read | Create/update/read for CAS publication; no list/delete/destroy/admin |
| Browser SSO | Separate existing `google_oidc` and `github_oauth2` instance paths | Reader and publisher as above only when admitted |
| Report | Existing `kaori-config/data/report-storage/s3` and metadata | Separate runtime read and publication |
| Archive | Existing independent archive storage data and metadata paths | Separate runtime read and publication; never inherit Report |
| Integration / Automation | Existing provider-specific and `kaori-automation` boundaries | Preserve issuer, execution and tenant-specific grants; migration is separate |
| Bootstrap / recovery | Independently controlled native authority | No routine app reachability |

Here `+` matches one path segment, not only integers. KAORI derives
the path from the committed positive provider ID; the request cannot
supply a raw path, mount, endpoint or arbitrary version. RBAC, provider
instance, authentication revision, store/cluster identity, TLS target
and bind principal are checked by existing services. The native ACL
still permits the domain's other instance paths; this tradeoff is
deliberate and must be confirmed by negative tests across domains.

Example native LDAP policy fragments (qualification only):

```hcl
# Reader policy
path "kaori-config/data/identity-providers/ldap/+" {
  capabilities = ["read"]
}
path "kaori-config/metadata/identity-providers/ldap/+" {
  capabilities = ["read"]
}
path "auth/token/lookup-self" {
  capabilities = ["read"]
}
path "auth/token/renew-self" {
  capabilities = ["update"]
}
```

```hcl
# Publisher policy: use only instead of the reader data rule in this role.
path "kaori-config/data/identity-providers/ldap/+" {
  capabilities = ["create", "update", "read"]
}
path "kaori-config/metadata/identity-providers/ldap/+" {
  capabilities = ["read"]
}
# Include only the required token self-management rules above.
```

No blanket `kaori-config/*`, no generic metadata listing or secret
destroy. Configure KV v2 CAS-required through independently governed
bootstrap after assessing existing writers; use CAS zero for initial
publication and exact prior version for replacement. Backend retries
must never blindly replay a write with uncertain outcome. Verify actual
OpenBao policy enforcement, token reauthentication and CAS behavior on
2.7.3; examples are not installed by this change.

### UI-owned credential configuration lifecycle

Normal user operation stays in existing provider, Report and Archive
workspaces, with canonical KAORI RBAC, CSRF, activity audit and Violet UI.
The user supplies the external credential through a write-only password
field, not a token, RoleID, SecretID, ENV name or KV path. On edit, show
configured state and a replace-credential action; never return stored
material. Passwords stay in request/process memory only; disable body
logging, password echo/redisplay, browser storage, broker arguments and
audit values. Secret inputs must not be serialized into connection proof.

1. Validate normalized non-secret configuration, TLS and actor permissions.
   Test the actual external credential over secure transport using the
   existing adapter. LDAP service bind is separate from user login and
   MFA. Keep no plaintext transport or referral fallback.
2. Keep the existing short-lived actor-bound registration proof for
   non-secret configuration. Clear the password field in the response.
   On Save, accept the password again through the write-only field and
   revalidate the exact supplied credential; never infer that a previous
   proof qualifies a newly supplied password. Missing/expired proof,
   changed fields, actor mismatch or failed connection blocks publication.
3. Commit the registry instance in a disabled/pending state using the
   existing registry, actual allocated ID and intended credential
   revision. No planned or guessed database ID, manual role creation,
   native admin API, or ENV fallback.
4. Through the scoped native Proxy and existing shared publication
   engine, write the typed document with CAS zero, read back the exact
   native version and qualify committed scope. Persist only the reference,
   version and sanitized outcome. For replacement use the exact expected
   version, new intended revision and the existing revision/session
   invalidation semantics; do not change current material in place.
5. Verify from the actual authorized consumer and commit enablement or
   revised configuration under the existing registry authority. The
   reference must bind the resulting committed authentication revision,
   not a stale pre-enable revision. Existing proof and revision fences
   must be adapted as one bounded change, not bypassed.
6. On failure or uncertain KV write, keep the new provider disabled or
   keep the previously admitted configuration active only if its exact
   prior version/identity is still valid. Reconcile pending state and
   readback against the intended revision before retry; do not overwrite,
   delete or roll back blindly. No claim of distributed atomicity across
   PostgreSQL and OpenBao. Revoke sessions on disable as existing
   behavior requires; destructive native retirement is separately governed.

Use existing committed configuration and exact version for normal
operations. Metadata readiness and a live provider connection test are
distinct. Missing or sealed OpenBao denies secret-dependent operations;
Local Database break-glass and Local Report/Archive stay independent
where their admitted dependencies allow. Never mask startup file,
database, signing or encryption failure with a health-only success.

### Setup, startup and recovery

```text
Independent target configuration / DB / PKI / recovery
  -> PostgreSQL + Redis + OpenBao storage preparation
  -> OpenBao initialize once / unseal / audit
  -> bootstrap reviewed KV mounts, scoped ACL and workload auth
  -> retire transient root; verify independent operator recovery
  -> native Agent or retained protected startup file delivery
  -> KAORI migration / admin bootstrap / web / workers / Beat admission
  -> UI-managed optional integration onboarding
```

Setup CLI remains install/resume/start/stop/restart/status/doctor/
backup/restore/upgrade orchestration. No normal `ldap-register`,
`ldap-publish`, `ldap-verify`, `report-publish` or `archive-activate`
user workflow after UI successor acceptance. Existing commands remain
available only under their existing candidate/recovery contracts until
replacement is proven. Status/doctor never implicitly issue, rotate,
unseal, mutate configuration or activate.

Retain current separate startup artifacts and exact versions until Agent
template delivery is qualified. An Agent-rendered file is not authority
to hot-reload signing keys or change live DB credentials. Restrict
permissions to the actual consumer UID, independent read-only mounts,
no symlink/world-writable access; gate process startup and coordinated
replacement on full validation. Existing startup key continuity and
independent checkpoint comparison remain mandatory. For cold start,
use supported native auto-unseal with independently recoverable KMS/HSM
if available and admitted; otherwise retain original Shamir shares and
native unseal. Do not use OpenBao to unlock itself or save unseal shares
in ENV, app DB or a custom auto-unseal script. Recovery shares alone do
not replace unavailable auto-unseal KMS. Restore the paired OpenBao and
KAORI database/reference state plus original trust/key custody before
starting consumers. Preserve version history and explicit rollback
boundary; never generate replacements for historical signing/encryption
keys or use a retired credential version.

### Existing implementation disposition (source-level)

| Existing owner | Retain | Replace / retire only after qualification |
| --- | --- | --- |
| Secrets & PKI `providers/kv2_http.py`, `kv2_transport.py`, `kv2_metadata.py`, OpenBao adapter | Native HTTP/KV semantics, endpoint and TLS validation, existing external provider contracts | Add explicit internal Proxy transport without changing external login; remove redundant internal token management only after all consumers move |
| `openbao/bootstrap.py`, native server/DevContainer lifecycle | Existing mounts, native audit, initialization, root retirement, DB/trust and recovery | Provision bounded native workload auth during setup; remove planned LDAP ID enrollment from supported successor |
| `openbao/runtime_workload_identity.py`, `runtime_credentials.py`, expiry/issuer/handover modules | Exact scope/version/material validation, existing admitted legacy/recovery | Replace custom JWT assertion/login and SecretID cycle with native Auto-Auth for migrated internal consumers; retain necessary external or exceptional recovery uses |
| `app/reports/storage/native_publication.py`, `scripts/report_native_publication.py` | Typed CAS and readback, uncertain-outcome handling | Replace manual isolated publisher-token issuance with scoped Proxy; share with Archive and identity providers, do not create parallel writer |
| Identity Provider forms/routes/service and LDAP adapter | Existing actor proof, provider registry, TLS, identity projection, RBAC and revision/session protections | Replace ENV-reference input with write-only secret field; move normal registration/publication/activation into UI; do not promote CLI-only branch `633ef358d4ba63287c9124b98002eba085bbc578` |
| Report/Archive candidate and active overlays / scripts | Preserve current Local and reviewed native lifecycle/recovery | Consolidate UI successor, then remove redundant per-domain command dispatch, generated signer custody and one-time migration scripts |
| Existing release/backup/restore/doctor gates | Preserve exact immutable image/source, migration roles, paired restore and read-only evidence | Simplify only duplicate token-lifecycle mechanics; never remove functional admission |

Do not equate a source audit with complete live inventory. The historical
names-only inventory remains valuable; inspect exact current consumers
before deleting files. No deletion by filename pattern and no automatic
conversion of live legacy credentials.

### Qualification and implementation order

The next executable increment belongs to #5690 (runtime durability)
under #5632 and #5683, not a new competing foundation. UI credential
registration/revision work reuses #5611 and the existing Report/Archive
authority. Review-only staging-UAT changes precede normal staging
Developer Check and Full Admission; no production or main changes.

| Gate | Required evidence |
| --- | --- |
| Q1 native authentication | Exact pinned 2.7.3 image/source on disposable DevContainer and server; native Proxy config loads; TLS and independent workload issuance/renewal; forced token forwarding without application token; short token expiry/renew/revoke and reauthentication; replacement/expired cert, wrong CA/role, sealed/unavailable server; no leaked tokens |
| Q2 scope and transport | Read/write by allowed exact path and version, CAS conflict, denied cross-domain data/metadata, list/delete/destroy/policy/auth/admin denied, Proxy listener unreachable outside consumer trust boundary, no client-token override, no cached stale success; prove accepted domain blast radius |
| Q3 shared adapter | Existing exact registered cluster/TLS/path/version checks and sanitized failure, external provider regression, startup file and Local readiness unaffected; one shared internal transport, no direct fallback |
| Q4 UI lifecycle | Actual LDAP service bind and user auth/reauthentication, missing/expired proof, mismatched password/config, failed CAS, interrupted publication/reconciliation, credential replacement, disable/re-enable, session invalidation; Report write/read/delete and Archive creation/integrity/restore from real consumers |
| Q5 deployment and recovery | Native fresh install, existing-state restart, token and workload credential-generation boundaries, upgrade, paired backup/independent restore, original keys, sealed cold start, explicit recovery; no real production mutation |
| Q6 cleanup and promotion | Migrate each consumer before deleting its custom lifecycle, no ENV fallback, verify existing ruff/djlint/pytest/pyright/prettier/verify gates as applicable, Developer Check, Full Admission, visual/functional UAT and human acceptance |
| Future Kubernetes | Separate Helm/ServiceAccount/TokenReview/sidecar and projected token rotation qualification; same image, domain contracts and version binding, no v0.3.0 Kubernetes deployment claim |

Record metadata-only exact source/image, policy and scope, test result
and sanitized error categories. Never record credential values, tokens,
private keys or unseal shares. No actual qualification is performed by
this documentation change.

Upstream references (OpenBao 2.7.x documentation; actual selected release
is 2.7.3):
[Auto-Auth](https://openbao.org/docs/agent-and-proxy/autoauth/),
[Proxy](https://openbao.org/docs/agent-and-proxy/proxy/),
[forced token forwarding](https://openbao.org/docs/agent-and-proxy/proxy/apiproxy/),
[certificate Auto-Auth](https://openbao.org/docs/agent-and-proxy/autoauth/methods/cert/),
[Kubernetes Auth](https://openbao.org/docs/auth/kubernetes/),
[Agent templates](https://openbao.org/docs/agent-and-proxy/agent/template/),
[policies](https://openbao.org/docs/concepts/policies/),
[KV v2](https://openbao.org/docs/secrets/kv/kv-v2/),
[seal/unseal](https://openbao.org/docs/concepts/seal/).

## Historical architecture and implementation increments

The original proposal and historical source increments follow. Read
them as migration history and current-operation constraints, not as
competing target architecture. In particular, references to exact
per-instance native roles, manual operator tokens and planned IDs apply
to their original candidate contracts only.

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

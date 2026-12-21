# KAORI Internal Secret Store — OpenBao PostgreSQL profile (#5202)

The [internal OpenBao access standard](ACCESS_STANDARD.md) defines the supported
product boundary. The private backend uses its own scoped identities; human
operator access is separate and is not needed for routine KAORI use.

> **Refined target direction (#5723):** see the [canonical configuration ownership architecture](../../../docs/architecture/internal-secret-configuration-bootstrap.md#native-first-target-architecture). PostgreSQL encrypted static application credentials are the default; OpenBao retains platform startup material, governed Secrets & PKI/automation and native identity where needed. Server candidate procedures below remain historical/current-source operations until admitted successors; no migration or live mutation.

## Authority and state

#5200/#5202, #619, #5093, #4786 and integrated #5172. Maintainer selected
OpenBao v2.7.3 (latest stable as of 2026-11-25 WIB, released 2026-11-19;
[upstream release](https://github.com/openbao/openbao/releases/tag/v2.7.3)).
Use the official [OCI distribution](https://openbao.org/docs/install/) and
retain exact tag-to-digest, license, provenance and vulnerability evidence.
A tag alone is not an admitted image. This candidate overlay is not loaded
by deploy.sh, and no actual image digest, credentials, initialized database
or operational readiness are committed by this increment.

## Profile

Reuse the existing PostgreSQL service, with dedicated proposed database
`kaori_secret_store` and restricted `kaori_secret_store` role, never the KAORI app
database, migrator, runtime or PostgreSQL admin identity. Per-runtime DB
ownership, role isolation, TLS and ACL admission must precede service startup.
OpenBao stores its own encrypted records; the app must not read its tables.
The [2.7 PostgreSQL storage contract](https://openbao.org/docs/configuration/storage/postgresql/)
supports explicitly precreated tables and `BAO_PG_CONNECTION_URL`.
Use the upstream table/index schema under a separate owner/bootstrap identity,
runtime-only DML, `skip_create_table=true` and verified TLS. The existing
PostgreSQL server adapter does not yet provision this database, TLS or ACL;
do not disable SSL or reuse app credentials to make the example start.

`compose.secret-store.yml` is an explicit candidate overlay on the existing
server compose project, not a separate release engine. It requires exact
target-owned image/config/env/audit settings, no host port, no privileged
container or general app env, internal TLS listener and persistent audit
directory. The initial 1 vCPU/512 MiB limit and small DB pool are benchmark
candidates; actual memory, latency, startup and failure behavior must be
measured before admission. Validate official image UID/entrypoint,
capabilities, config/TLS mounts and audit write access on the pinned image.
This is not an HA profile; the shared PostgreSQL service is a common
failure dependency. No new storage engine/container is required.

## First-run flow and CLI ownership

1. Protected staging trigger selects exact reviewed runtime and immutable
   image; read-only target/DB inventory confirms fresh dedicated OpenBao
   state, existing KAORI data is preserved, backup/recovery owner approved.
2. Prepare restricted PostgreSQL database/schema/roles and TLS, host-owned
   mode-0600 service env; start the server and distinguish uninitialized,
   sealed, active and unavailable state. No automatic DB reset.
3. Operator performs one-time native `bao operator init` with independently
   held Shamir shares and secure root-token custody, then unseals. The
   [init](https://openbao.org/docs/commands/operator/init/) contract refuses
   reinitialization; a webhook is only an authenticated workflow trigger,
   never a public init/unseal endpoint or carrier of keys. No key/token in
   workflow logs, arguments, Git, release state or general app environment.
4. Configure declarative audit, reviewed KV v2 mount, least-privilege
   component roles/policies and initial AppRole identities. Verify root
   token retirement and operator recovery. Keep native `bao` CLI accessible
   when Flask or PostgreSQL application schema is unavailable.
5. Reuse canonical `app/commands/` for proposed `flask secret-store-status`,
   `flask bootstrap-secret-store` (post-unseal, bounded/idempotent configuration
   and built-in provider registration) and `flask verify-secret-store`. Normal
   management and credential UI remain in KAORI; actual init/unseal,
   privileged recovery and key custody stay at the provider boundary.
   The initial status command is submitted in #5205; bootstrap/verify
   remain proposed. None is admitted by this overlay.
6. Verify existing-state restart (never reinitialize), sealed/unavailable
   denial, token expiry/revocation, audit and independent recovery before
   integrating into deploy.sh. Backup the dedicated OpenBao database and
   separately protect TLS/config/audit and unseal material; coordinate a
   consistent recovery point with KAORI reference DB. No restore or wipe
   on staging based solely on its name or presumed emptiness.

## DevContainer operator activation (#5569)

Use [the explicit DevContainer overlay and activation sequence](DEVCONTAINER.md)
for the existing local project. It preserves the server profile and native
recovery boundaries; it is not loaded by default or deployed to production.

## Configuration migration

[#5206 configuration bootstrap model](../../../docs/architecture/internal-secret-configuration-bootstrap.md)
owns the future migration. Current app.env, secrets.env,
deploy.env and service-scoped role files remain authoritative. The OpenBao
storage DSN, seal/unseal and service bootstrap roots cannot only reside in
the service that needs them to start. No current ENV value is migrated.

The capability name, deployment service, host-owned file paths and database/role are provider-neutral. `openbao.hcl.example`, `BAO_PG_CONNECTION_URL`, the image and native CLI are explicitly OpenBao-specific implementation details. The deployment-selected `KAORI_INTERNAL_SECRET_STORE_PROVIDER=openbao` and `KAORI_INTERNAL_SECRET_STORE_ENDPOINT=https://secret-store:8200` must be bound to the qualified runtime and its actual provider identity; configure the provider-specific approved origin and CA policy, including a certificate for `secret-store`. Missing or unsupported provider selection fails closed. A future backend replacement requires separate migration, compatibility and recovery admission; never reuse encrypted storage merely because the logical name is unchanged.

## Dedicated PostgreSQL schema candidate

`provision-storage-schema.sql` implements the upstream 2.7 non-HA table and index under a proposed restricted owner `kaori_secret_store_owner` (NOLOGIN) and DML-only runtime `kaori_secret_store` (LOGIN). Provision the dedicated database and two roles under authorized DBA custody first. Use the existing bundled KAORI database bootstrap before this step; its app database ACL must deny the Secret Store runtime. Do not alter application ACLs to force this script through. Run this transaction only against an independently confirmed empty dedicated database with no competing sessions. It refuses existing user objects, unexpected database/role ownership, elevated/membership-bearing runtime and cross-application access. It does not create a database, set passwords, drop tables, reset state or read encrypted values. Fresh schema PostgreSQL regression passed in disposable CI under merged #5207; existing-state verification is a separate read-only procedure below. Neither result authorizes live provisioning, and the scripts are not yet admitted to deploy.sh. The deployment target/DB creation/TLS and recovery authority remain separate gates.


## Existing-state storage verification

Use `verify-storage-schema.sql` under independent DBA custody for an existing
primary dedicated database before a restart or recovery qualification. The
read-only transaction inspects PostgreSQL catalogs and effective ACLs only;
it never selects encrypted KV records, repairs grants, initializes OpenBao,
or invokes the fresh provisioning script. It checks the exact table columns,
primary key, parent-path index, ownership, restricted runtime privileges and
application isolation. Failure is a blocker, not permission to reprovision.
A PASS is storage evidence only; TLS, provider identity, unseal, actual
provider operations and recovery still require independent admission. Fresh
CI validation is required for the current reviewed source; do not reuse
prior candidate evidence after a branch synchronization.

## Native server startup material candidate (#5651)

The existing Development operator implementation now supports an explicitly
selected five-scope server candidate. The optional `compose.native-operator.yml`
uses the same immutable application image and server network; it is **not**
loaded by deploy.sh. No live target is authorized. On a separately prepared
and independently verified isolated `kaori-app-*` target, use the corresponding
operator job with `--server-provision CLUSTER_UUID`,
`--server-recover CLUSTER_UUID` or `--server-compare CLUSTER_UUID`. Recovery and
compare require all five exact version references (FLASK, INTEGRATION, RESOLVER,
DATABASE, REDIS suffixed with _OPENBAO_VERSION). Commands require a private
interactive terminal, explicit target confirmation and transient root input.
The host adapter must independently validate target paths, isolated network,
immutable image, storage/TLS, role and provider identity before calling a job.
A namespace alone is not proof of isolation.

Provision consumes owner-only 0600 independently generated PostgreSQL runtime
and Redis authentication files (one assignment each, distinct URL-safe values,
32–256 characters); recovery/compare consume the Redis authentication file only.
Redis ACL and actual Redis authentication must be proved separately. The five
scopes retain CAS 0, canonical exact-path publish/read policies, scoped token
revocation and owner-only versioned envelopes. Server PostgreSQL endpoint is
postgres:5432/kaori; Redis uses its bundled endpoint and DB indices 0,1,2,3.
The server job refuses pre-existing canonical provider resources for fresh
provisioning; interrupted writes require review, not automatic retry. Compare
mounts output read-only. Never paste root tokens or material into logs, ENV,
release receipts or Git. Preserve independent Redis and DB bootstrap custody.

The candidate `native-db-roles` one-shot job resolves the pre-envelope role
ordering: on an explicitly enabled virgin target it consumes only the independent
admin/migrator roots and the protected runtime-role input, reuses guarded
first-run role provisioning and checks both actual restricted sessions. No
application runtime DSN is persisted or delivered through general ENV. Only then
prepare the dedicated provider storage/TLS and perform native startup delivery.

After migration and private first-admin setup, the explicit native-registration
job reuses the canonical bootstrap/verification commands, with all five exact
protected scopes and the private provider CA. Its default command is read-only
plan. Explicit apply requires independently observed cluster UUID, target
confirmation and transient root authority; all reviewed provider resources must
already exist. Existing canonical identity is verified, never replaced. External
registration and server registration rotation remain separately gated.

Remaining prerequisites: dedicated storage/TLS preparation, target-bound host
adapter, paired checkpoint/recovery, and actual production-equivalent UAT.
The operator job is not a complete installation path or production admission.

## Native server dedicated storage candidate (#5655)

The explicit `compose.native-storage.yml` overlay adds fresh-only PostgreSQL
TLS initialization and a separate storage operator job using the same pinned
PostgreSQL image. Independently prepare target-owned `postgres-tls` (certificate
SAN postgres, approved CA, private key mode 0600, actual image UID) and the
OpenBao TLS leaf for secret-store. The provider storage DSN must be the exact
bundled postgres:5432 dedicated database, verify-full and approved CA, with an
independent 64-character lowercase hexadecimal root. No local CA private key
or DBA credential enters OpenBao. The fresh initdb hook establishes TLS and
rejects cleartext storage-role authentication; it never changes existing PGDATA.

After preflight, fresh PostgreSQL startup and the independent native-db-roles
job, use the explicit native-storage job with argument prepare only on a verified
virgin target and in a private terminal. It reuses the canonical storage SQL,
checks the actual DBA TLS connection, provisions the dedicated role and schema,
then validates ACL, authenticated verify-full TLS and cleartext denial. The
default verify action is read-only and must be used for existing state; do not
repeat prepare after an interrupted attempt. Provider startup and native
init/unseal follow only after storage admission. This is a source candidate,
not a complete host lifecycle or production deployment authorization.

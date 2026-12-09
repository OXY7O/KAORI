# KAORI production PostgreSQL — governed migration authority and DBA SQL handoff

**Authorities:** #619 → #621 / #622, bounded workstreams #1439 / #1440 and DBA SQL-package child #1467.
**Status:** architecture and operator contract, with a bounded external preflight source candidate under #5966. The existing
`deploy/server` production adapter currently starts bundled PostgreSQL and
Redis and executes its migration service with the application environment.
**External production adapters, privileged secret isolation and DBA-approved
offline SQL packages are NOT yet implemented/admitted.**

## Two database deployment boundaries

| Dimension | KAORI-bundled PostgreSQL | DBA/provider-managed PostgreSQL |
| --- | --- | --- |
| Database/role provisioner | server bootstrap operation | DBA/provider, not KAORI |
| Superuser/server settings | trusted operator only | DBA only |
| Schema DDL | non-superuser `kaori_migrator` with sufficient object ownership | DBA-authorized migration identity, or DBA-executed reviewed SQL |
| Day-to-day login | `kaori_runtime` in `DATABASE_URL` | separate restricted login (DBA can choose name) |
| Backup/storage/HA | governed local deployment owner | provider/DBA owns lifecycle |
| Redis | Bundled (authenticated target under #5967) | Bundled (authenticated target under #5967; no external Redis selector in the approved fresh product baseline) |

Merely obtaining DBA host/database/username/password authorizes **runtime
connectivity**, not DDL, CREATE ROLE, CREATEDB, SUPERUSER or database restore.
Never use runtime `DATABASE_URL` to run `flask db upgrade`.

## External PostgreSQL first-stage preflight (#5966)

The existing role-admission module exposes a read-only `external-preflight` mode
for the reviewed operator job; it is not yet connected to the installer,
Compose or runtime startup. It accepts three separately mounted, owner-only
0600 DSN files and a separate protected cluster-identity file (optional final newline):

| Protected input path | Authority |
| --- | --- |
| `/run/kaori/external-postgres-runtime.input` | Restricted application login |
| `/run/kaori/external-postgres-migrate.input` | Separate migration owner |
| `/run/kaori/external-postgres-storage.input` | Restricted OpenBao storage login |
| `/run/kaori/external-postgres-system-id.input` | Independent DBA system identifier (decimal uint64, not a credential) |

Use DBA-assigned names, three different credentials, one PostgreSQL endpoint,
two distinct databases, and explicit `sslmode=verify-full` and absolute
`sslrootcert` paths to approved CA files. The DBA supplies the database and
schema ownership, CONNECT/USAGE and storage DML grants. Revoke PUBLIC CONNECT
on the two dedicated databases, deny cross-database access, and deny runtime
CREATE/TEMPORARY and inherited privileged membership. The application schema
must be virgin; the dedicated storage table must already be prepared. No DBA
superuser credential is accepted by this preflight. No DSN or password is
printed or written to shared application ENV.

The preflight verifies the declared endpoint/profile and actual restricted
sessions, TLS, database isolation, basic ownership, empty application schema
and the OpenBao 2.7 storage catalog contract from #5202/#5569 under the
restricted storage login. The database, public schema and persistent KV table
must share a separate non-login, non-elevated owner. The expected column
types, order, nullability and collation, primary key and parent-path index
must match; unexpected triggers, rules, defaults and additional non-primary/
non-null constraints are refused. The storage login requires effective
SELECT/INSERT/UPDATE/DELETE without grant options, forbidden table/column
privileges or application-role ACLs; MAINTAIN is checked on PostgreSQL 17+.
The fresh preflight checks only a boolean of table emptiness, never reads KV
values, and rejects populated storage rather than authorizing initialization.
Existing bundled DBA SQL verification remains unchanged; both paths require
actual disposable regression and provider qualification. The DBA must independently obtain and supply the decimal identifier from
`SELECT system_identifier::text FROM pg_catalog.pg_control_system();`.
In each dedicated database, grant EXECUTE on that exact function to only
the applicable service logins (application runtime and migrator in the
application database, storage login in the storage database). Do not grant
`pg_monitor`, superuser, or additional control functions. Every preflight
session must observe the pinned identifier and be a primary; missing
permission or mismatched identity fails closed. No identifier is logged.
A physical clone or split-brain can share a system identifier: DBA-approved
single-writer routing, fencing, and later lifecycle revalidation remain
required. This does not perform migrations, verify post-migration runtime
ACL, or authorize deployment.

## External protected runtime material candidate

After all three independently authenticated sessions pass, preflight returns
only an in-memory runtime payload to its caller. The CLI discards it and
prints a names-only result. The candidate reuses the existing PostgreSQL
KV scope path but has a distinct external schema identifier and includes
the pinned system identifier. It contains neither migrator nor OpenBao
storage credentials. The shared URI validator compares libpq and SQLAlchemy
interpretation, rejects overrides, and adds explicit GSS disable and TLS 1.2
minimum to the candidate runtime URI. The separate candidate validator
requires an independently supplied system identifier and exact non-secret
host/port/database/login/CA-path binding; the currently admitted bundled
validator rejects this schema. The external operator job refuses nonempty
ambient PG-prefixed environment variables instead of allowing libpq defaults
or connection/session overrides.

The existing create-only native provisioning callable now has an explicit
internal external authority argument, restricted to the server native Proxy
path. The adapter must supply the independently reviewed target, OpenBao
cluster ID, PostgreSQL system ID and three exact connection identities in
memory after verifying the actual provider storage configuration and virgin
pre-init admission. An internal operator command now exposes it only with the root-owned,
read-only authority mount and exact source SHA:
`--server-external-provision CLUSTER_UUID SOURCE_SHA --proxy-installer-stdin`.
The authority reader reuses `app/security/authority_files.py` and compares
its independently mounted PostgreSQL CA bytes to the committed CA hash
before accepting transient root on stdin. The receipt must also match the
candidate's existing deployment-owned KAORI_IMAGE and APP_BUILD_SHA values.
No ENV or raw-DSN fallback.
The existing normal install command and Compose profile selection are not
changed; operator mount and lifecycle orchestration remain pending.
The publication preflight rechecks all three sessions and the prepared
storage contract, now requiring initialized (nonempty) storage rather than
fresh emptiness. Bundled bootstrap input is refused and Redis credentials
must differ from all three database credentials. Publication uses the existing
CAS=0, exact version-1 read-back and temporary policy/token flow; only the
runtime candidate enters the PostgreSQL scope. This does not by itself prove
that the provider is actually using the declared storage database. That
binding, adapter wiring, protected target authority persistence and normal
runtime acceptance remain pending; bundled behavior remains unchanged.

## Host-side provider configuration binding

The existing host preparation module now contains a read-only configuration
inspection callable for an external deployment adapter. It compares the
running OpenBao container against its approved immutable image and upstream
entrypoint, exact server command, measured non-root UID, target labels,
network, private audit and read-only configuration mounts, and complete
effective container environment (including the independently admitted
storage DSN). Only the reviewed HCL template and approved PostgreSQL CA
are admitted; extra config files or environment overrides fail closed.
The host inspection also compares process-visible HCL and CA bytes through
its running mount namespace and rechecks PID/start time before recording.
The provider DSN adds the exact target as application_name (at most 63
ASCII characters); operator DSNs retain the independently approved base URI.
Source review: [OpenBao v2.7.3 PostgreSQL backend](https://github.com/openbao/openbao/blob/v2.7.3/internal/physical/postgresql/postgresql.go)
uses BAO_PG_CONNECTION_URL with sql.Open("pgx", connURL), and its
[go.mod](https://github.com/openbao/openbao/blob/v2.7.3/go.mod) pins pgx v5.10.0.
[pgx v5.10.0 pgconn/config.go](https://github.com/jackc/pgx/blob/v5.10.0/pgconn/config.go)
passes application_name through RuntimeParams and implements verify-full
hostname/CA verification. Do not append libpq-only TLS/GSS options to the
pgx provider URI. Exact-image positive/negative execution remains required.
The approved storage URI uses the same CA mount path
`/openbao/config/tls/postgres-ca.pem` in the provider and operator contexts.

The future locked adapter can create exclusive root-owned
`external-postgres-provider-pre-init.json` and
`external-postgres-provider-post-init.json` receipts in the existing
target state directory. They carry container/image/source identity and
public configuration/CA hashes and container start time, never the DSN, credentials or secret-derived
hashes. The post-init proof must match the pre-init configuration exactly.
This is configuration evidence, not attribution of a live PostgreSQL
session. The operator job now exposes an internal read-only
`external-preinit-authority` mode: after fresh admission and independent
Redis credential checks it returns only target, system identifier and the
three non-secret connection identities, with the declared immutable
application image and exact source SHA. The host cross-checks these against
its create-only external host-prepared receipt, existing candidate-release
receipt and local application image revision label. The measured application
UID, provider image/user and approved CA hash must also match the host
preparation receipt. The host preparation module now provides an internal
`--external-authority-phase pre-init|post-init` adapter, fenced by the
existing lifecycle lock. The pre-init phase consumes the bounded names-only
operator handoff on stdin, compares the independently mounted storage input
identity and records the exact host witness plus uninitialized/sealed provider
status. The post-init phase reuses the committed receipt, verifies the same
provider configuration and container identity, and obtains the actual unsealed
OpenBao cluster UUID via the pinned container. It delivers a create-only,
root-owned, non-secret authority at
`external-postgres-authority/postgresql.json` (0444) for the read-only
operator mount. No credentials or secret-derived hashes are persisted there. Publication also requires at least one other storage-role
client backend marked with the exact target, in the correct database with
TLS 1.2+; any other unqualified storage-role client backend fails closed.
This is correlation, not authenticated process attribution. Provider health,
provider-supported transport, independent DBA single-writer fencing and
receipt transfer through the actual Compose mount still require qualification.
The host phase and internal provisioner entrypoint now share the receipt
contract. The existing bundled lifecycle does not invoke them yet.

## External host preparation and operator model

The existing host preparation adapter accepts the mutually exclusive
internal input `--external-postgres-input-dir` instead of a bundled
`--postgres-image`. It imports only the three DBA-issued URI files,
`external-postgres-system-id.input`, and approved `postgres-ca.pem`
from independent root-owned 0700 custody before creating target files.
The operator receives app-owned 0600 input files; OpenBao receives only its
separate service environment and CA. No bundled admin credentials, local
PostgreSQL TLS server material, image selector or PostgreSQL volume selector
are generated for External. Recovery preparation is still bundled-only.
The generated deployment profile explicitly fences current bundled lifecycle
actions in release-state.sh. This is host preparation, not installation.

The existing operator engine has a bounded Compose delivery model,
`deploy/server/secret-store/compose.external-postgres-operator.yml`. It
contains pre-init admission, native publication, migration and first-admin jobs, using
the already-created target network. It introduces no PostgreSQL, Redis,
OpenBao or normal application services, no PostgreSQL data volume, no shared
secrets ENV and no bundled placeholder variables. The pre-init and publication
jobs mount independent inputs and trust read-only; publication receives the
committed authority mount, checkpoint public identity and protected output.
Migration receives only the committed authority, read-only startup material,
public trust and independent migrator input. The default publication
command refuses execution without exact cluster/source and transient-root
stdin. The existing native preflight now selects the limited External infrastructure
and operator models for a prepared External target. It validates canonical
non-bundled target paths, approved CA and role input custody, immutable local
images and virgin Local application storage; normal lifecycle calls remain
fenced unless explicitly qualifying the infrastructure phase. It renders only
Redis/OpenBao and the three pre-init/operator jobs; a separate render checks the first-admin job (no PostgreSQL or normal application service,
Redis volume in the infrastructure model; no volume in the pre-init operator model). The infrastructure model reuses the existing
provider overlay, resets its bundled dependency, and mirrors the admitted
native Redis ACL/health/persistence contract with a structural parity test.
No normal install or runtime selection is enabled.

The explicit internal `deploy.sh --native-external-infrastructure` candidate
action reuses the existing native lifecycle lock, confirmation, Redis health
and anonymous-denial checks, provider status and create-only receipt writer.
It starts only Redis, verifies actual image/network/volume ownership and
absence of published ports, runs the read-only three-role admission on the
target network, then starts and observes the virgin sealed provider. It
repeats the read-only admission after provider startup and requires the same
names-only authority before committing the receipt. Ambient Compose model
and orphan-removal overrides are refused. The host pre-init authority phase borrows the inherited
lifecycle lock descriptor (same inode) rather than acquiring a conflicting
second lock. A separate pending/qualified infrastructure receipt records the
bounded phase; it never writes the installation-qualified receipt, performs
OpenBao initialization, publishes secrets, runs migrations or enables
application services. A partial attempt is retained; no automatic replay.
The explicit `--native-external-revalidate` action now reuses the same
lifecycle lock and verifies the immutable infrastructure receipt, exact target
container set, Redis binding, virgin provider status and fresh three-role
admission. The host `recheck-pre-init` phase compares the new authority to
both committed pre-init receipts and the same process-visible provider
witness. It does not replace receipts, initialize the provider or start
services. The future initialization continuation must invoke this same
guard inside its locked transaction before mutation.
Normal External start/stop/recovery/install remain fenced.
This separation avoids interpolation of mandatory bundled inputs when
rendering the limited external operator job model.

## Migration authority source checkpoint

The external preflight now binds the independent migration DSN to the same
admitted application database, exact independently declared migrator identity
and distinct runtime login/password. A read-only migrator session also checks
public relation/function ownership and denies effective application CREATE/
TEMPORARY privileges. The existing runtime schema checks (exact Alembic heads,
immutable evidence ACLs/triggers, durability and first active administrator)
are extracted as a shared callable without changing the bundled admission
path. External migration execution and role-grant source candidates are
described below; normal startup integration and post-migration lifecycle
dispatch remain pending.

## External migration connection and grants candidate

The existing role boundary now supplies a guarded DBAPI connection for
External Alembic execution. It checks actual TLS, cluster identity,
role, ownership and database separation before returning a connection.
Fresh-only admission rejects pre-existing schema and other clients.
Runtime grants use quoted DBA identifiers and preserve the bundled immutable
evidence and Alembic ACL contract; excessive effective ACLs fail before the
caller commits. A separate read-only runtime check can verify release schema
before first-administrator initialization. Normal runtime startup is not
enabled. The explicit native migration runner now uses the existing Flask-Migrate
upgrade and application factory, passing the External material authority only
as an explicit internal migration argument. The SQLAlchemy creator qualifies
each actual DBAPI connection; the first actual migration connection repeats
virgin-schema and other-client admission immediately before use. Ordinary factory invocation still rejects
External material. The operator entrypoint requires committed deployment
authority, published runtime envelope and independently mounted migrator input;
it refuses raw runtime/storage inputs and privileged environment variables.
After Alembic, it refreshes grants and checks runtime schema without first
administrator. The fresh-only runner cannot automatically replay partial DDL.
The External operator Compose model now includes the isolated
`native-external-migrate` job. It mounts only the independent migrator input,
protected native startup material, read-only deployment authority and CA;
no raw runtime/storage input or bundled administrator credential. Its default
command is incomplete and refuses execution. The release heads must match
before grants, and sequence/column/table effective ACLs are checked before
commit. Lifecycle continuation and normal runtime activation remain pending. No DDL or grants executed.

## Migration execution policy

**Mode A — controlled migrator:** a separate, protected migration process
uses a DBA-authorized DDL principal, runs the existing Flask-Migrate/Alembic
revision(s), refreshes runtime grants and returns evidence. DDL credentials
must not be included in `/etc/kaori/secrets.env` if that file is passed to
web/workers/Beat. A dedicated secret-delivery mechanism must be admitted
before production automation uses this mode.

**Mode B — DBA-executed SQL:** the DBA retains privileged passwords and runs
a reviewed, immutable **DBA migration package** using their PostgreSQL
administration tool. KAORI does not receive the secret or execute remote DDL.
The package must identify:
- validated **current and target Alembic revision(s)** and exact release SHA;
- ordered PostgreSQL schema changes, data migrations and grants (including
  immutable Capsule ledger triggers, negative privileges and ownership);
- preflight assertions, backup/restore owner, lock/downtime risks,
  transaction boundaries and recovery procedure;
- approved SQL content SHA-256, peer review, DBA execution timestamps,
  SQL completion/error logs (redacted), and DB postcondition queries;
- controlled `alembic_version` advancement only when migration effects
  are actually applied and verified, not blind `flask db stamp`;
- subsequent read-only KAORI runtime admission for schema head,
  effective least privilege, triggers and application readiness.

**Important limitation:** KAORI `migrations/env.py` defines Alembic
`run_migrations_offline()`, but current history includes online-only
migration paths: `20260716_repair_kubernetes_discovery_columns.py`
inspects live schema; `20260817_lifecycle_policy_seed.py` queries rows
before conditional inserts; other migrations perform data-dependent changes
and vendor-specific Capsule trigger DDL. Running
`flask --app run:app db upgrade --sql` is **NOT** an admitted general-purpose
DBA package generator. Each target revision range needs compatibility review,
a verified PostgreSQL SQL artifact and evidence. If not supportable, require
DBA-side approved migration runner or a separately reviewed SQL equivalent.

## Required release/admission sequence

1. Capture current DB revision, provider endpoint identity and trusted
   backup/restore authority (no credentials in committed evidence).
2. Approve migration release SHA, current→target revision and impact/rollback.
3. Have DBA provision appropriate runtime and migrator grants, or execute
   the reviewed SQL change package under provider change control.
4. Record result and verify `alembic_version` plus expected DDL, DML,
   indexes/functions/triggers, and runtime `rolsuper=rolcreatedb=
   rolcreaterole=rolbypassrls=false`.
5. Verify immutable ledger requires SELECT/INSERT only, never UPDATE,
   DELETE/TRUNCATE, and cannot be bypassed through ownership/membership.
6. Only then start/admit normal web and all worker/Beat processes and
   perform staging/UAT with review and human acceptance.

When the database is reachable but schema is absent, the existing
`Database Setup Required` page remains read-only; it is never a route to
send DBA passwords to KAORI or invoke SQL through a browser.

The production SQL generator/admission implementation is tracked separately in
#1467 (child of #1439); do not treat this written contract as a runnable SQL artifact.

This document describes the **target**, not a claim of external-mode
availability or production UAT PASS. Implementation authority and gates
remain tracked in #1439 and #1440.


### External first administrator operator

The explicit `external-first-admin CLUSTER_UUID SOURCE_SHA` operator reuses
`bootstrap-admin --prompt-password`, including its first-administrator and
Local Report/Archive transaction. It requires protected version-1 runtime
material, the committed deployment authority and a private TTY. It denies
all raw DBA inputs and privileged credential variables. The actual runtime
connection is guarded before use, and the full runtime schema/administrator
admission is repeated after the command. A separate post-migration Compose overlay declares the existing canonical
instance volume for Local storage; the pre-init operator model declares no
volumes. Both model renders are included in preflight, but have not been
executed for this source checkpoint. The admin command requires an actual
writable instance mount. It does not
create a PostgreSQL data volume or start the application. The default
command is incomplete; ordinary startup remains fenced. The explicit
`external-runtime-verify CLUSTER_UUID SOURCE_SHA` operator mode is read-only
and requires an active administrator. Lifecycle dispatch, registration,
root retirement and exact-head qualification remain pending.


### External native checkpoint and registration operators

The checkpoint comparison uses the existing certificate-authenticated
native Proxy, exact canonical KV paths, scoped token checks and version
metadata checks. Its External qualifier reads the independent root-owned
authority; the existing bundled qualifier is unchanged. The registration
operator requires admitted runtime material and an active administrator,
then invokes existing native registration commands for enrollment,
observation, registration and verification. The existing register command
commits the canonical identity and verifies initial-root revocation.
The explicit in-process registration authority is not a normal runtime
selector. The post-migration overlay and ordered lifecycle candidate are described
below; no provider initialization or root token operation has been executed.


### Ordered privileged bootstrap continuation (source candidate)

The post-migration External registration overlay reuses the existing
registration/checkpoint Proxy service definitions, scoped to the External
operator profile. Structural parity is covered. Registration jobs mount
only protected runtime scopes, public trust, authority, the registration
public leaf and existing instance volume; the checkpoint job mounts
read-only exact startup material and independent Redis input. No raw DBA
inputs are delivered. Preflight includes this overlay in render checks.

The existing lifecycle now contains the ordered locked bootstrap candidate:
revalidate, confirm independent custody, record pending, initialize/unseal,
bind post-init authority, publish, migrate, first-admin, verify runtime,
compare through checkpoint Proxy, enroll registration, verify Proxy,
register and verify initial-root retirement, independently read back the
registration, then record a separate bootstrap-qualified receipt.
Transient root remains in shell memory and bounded stdin only. No normal
application startup or installation-qualified receipt is emitted.
The internal action explicitly refuses activation pending independent
native recovery (#5968) and integrated qualification. The function is
not dispatched yet. This is deliberate: failed initialization requires
an independently admitted recovery path; no automatic replay or reset.


### External recovery database authority (source candidate)

External recovery must never reuse the virgin-schema admission path or run
the fresh migration/first-administrator commands. The DBA owns the paired
application and provider database restore and single-writer exclusion.
The existing authority reader binds the target, source, application image,
OpenBao cluster, PostgreSQL system identifier, CA and three independent
connection identities. A recovery-only operator job uses the committed
authority and original independent inputs to re-admit existing databases.
All three sessions are read-only, enforce live role/cluster/TLS checks,
and refuse ambient credentials or bundled inputs. Runtime admission checks
exact release heads, immutable evidence ACLs/triggers, durability and active
administrator; migrator admission checks ownership and exact heads without
DDL or grants. Both application sessions reject other visible client
backends. Storage admission requires the existing initialized table and
scoped ACLs, plus the provider TLS-session correlation. It never reads KV
values. Session correlation is not proof of DBA fencing or restore lineage.

The dedicated recovery profile renders only
`native-external-recovery-admission` with no named volumes; all custody
mounts are read-only and no application ENV, output directory or root token
is delivered. The explicit command requires cluster/source; no lifecycle
dispatch is added. Its fixed marker is diagnostic admission, not a
qualification receipt. The existing installation authority format cannot
by itself authorize cross-target restored database lineage, changed
endpoint/system identity, password rotation or new provider container
binding. Those require the separate locked DBA restore authority and
host witness continuation before any material recovery. No DDL, database
restore, provider operation, installation or executable QA is claimed.


The existing internal host authority adapter also has a read-only
`recheck-recovery` phase, requiring the inherited lifecycle lock and
the original committed pre/post-init witnesses plus root-owned
read-only delivery. It re-observes the actual process-visible provider
configuration, image, container, CA and unsealed cluster, accepting a
changed start timestamp only for the same container and immutable
binding. No receipt is changed, recreated or promoted. The separate
database admission job checks the pinned native OpenBao health/cluster
before and after its three sessions with the fixed public operator CA.
Neither check establishes paired backup lineage or DBA fencing. This
is a same-target recovery witness, not a cross-target restore admission;
a new target, new provider container, changed source or new database
authority requires a separately qualified recovery handoff. The
read-only candidate remains undispatched.


### Paired DBA lineage metadata (source candidate)

External database backups remain DBA-owned. Do not extend the bundled
`native-server-v2` dump manifest with invented local PostgreSQL files.
The candidate validates two small protected metadata receipts, not a new
backup payload or a cryptographic attestation of DBA activity:

- `kaori.postgresql.external-paired-checkpoint.v1`: source project, exact
  release/image identities, original OpenBao cluster and committed authority
  SHA-256, application config/instance archive SHA-256, five exact version-1
  selectors, two original public certificate fingerprints, shared pair and
  quiescence IDs, and two distinct DBA backup IDs/digests bound to the exact
  application and OpenBao databases.
- `kaori.postgresql.external-dba-restore.v1`: exact checkpoint SHA-256,
  matching pair/quiescence/cluster, target names-only database authority,
  approved DBA change and source write-fence references, and both independent
  restore operation IDs bound to the original backup IDs/digests/databases.

The initial validator admits a different KAORI project with unchanged
PostgreSQL system identifier, endpoint/database/login identities, trust
CA, and exact release. It rejects identity remapping, missing or mixed
pairs, duplicate JSON keys, unknown fields, missing source-fence
references and credential fields. The returned names-only binding
includes both receipt hashes; it does not assert that the DBA restored
the bytes, that source writers are excluded, or that original passwords
remain valid. Those require independent approved custody, host locks,
actual inventory and read-only database/provider admission. No receipt
producer, source capture, host preparation or runtime dispatch is
authorized by this validator alone. No actual DBA backup or restore has
been requested or executed.


### Locked cross-target witness (source-only)

The host adapter consumes the exact paired checkpoint metadata from the
source protected state, the independent DBA restore receipt from the target
state, the original authority delivery and original provider witnesses.
The inherited target/source lifecycle descriptors (8/9) must refer to the
existing private lock inodes. It requires the original External
bootstrap-qualified evidence, target host-recovery-intent and existing
source native-recovery-fence, exact prepared release/CA, matching original
application configuration and version selectors, and byte-identical
independent PostgreSQL/Redis inputs (no credential rotation). The original
provider container must still exist and be stopped, with no running
source containers. The target inventory must contain only Redis and the
restored OpenBao provider. The existing host configuration inspector and
native status check bind the new provider container to the same image,
config, CA and original OpenBao cluster. Source/target inventory, provider
and lineage are rechecked before returning a names-only in-memory witness.

This is deliberately not the ordinary host preparation command or a
new public action. The approved source checkpoint capture/eligibility
producer, source fence establishment, original application-instance
archive verification, target recovery preparation, actual DBA fencing
and target SQL admission are prerequisites still to be integrated.
Neither the lineage validator nor the host witness can publish a
new installation authority or permit writes. No target is started or
state file written by this helper.


The host witness recomputes the exact existing lifecycle profile digest
(ordered SHA-256 manifest of deploy ENV, application ENV, native selectors
and candidate release). It verifies the original complete
bootstrap-qualified binding, not merely a syntactically valid profile
hash. Both profiles require the expected External deployment selection,
immutable provider/Redis images and canonical target paths, with no
bundled database selectors. Source fence, target intent and both profile
digests are rechecked after live provider observation; the target profile
digest accompanies the in-memory witness.


### Fenced source checkpoint producer (bootstrap qualification only)

The existing lifecycle now contains an undispatched External capture
continuation for a bootstrap-qualified source with Local Report/Archive
storage and no active application writers. It reuses read-only database
admission, immutable host witness, Redis binding and existing canonical
native Registration and Checkpoint Proxy verifiers before stop. The
protected checkpoint attempt receipt binds the source release/profile,
cluster, intended destination and both original leaf fingerprints.
Only after the attempt is recorded may the source provider and Redis
stop. The canonical instance archive uses the existing isolated volume
reader and safe tar validation; DBA independently owns both database
backup artifacts. The root-owned source-state
`external-postgres-dba-backup.json` input has exact fields
`source_project`, `target`, `pair_id`, `quiescence_id`, and `backups`
(application/OpenBao database names, backup IDs and SHA-256 digests).
It must be independently approved after source stop.

The internal host continuation rechecks the protected attempt, original
authority/witness/profile, stopped provider and source inventory, archive
digest and DBA pair before exclusive publication of the exact existing
paired checkpoint metadata and `native-recovery-fence` bound to the
destination, cluster and checkpoint digest. The pending receipt remains
as a stop/reconciliation boundary; ordinary External lifecycle rejects
it and the source fence. No backup engine is introduced. The source
capture is not exposed through an action; the internal host commit phase
is not a public installer command. No actual stop or backup is performed
by this source change. The target preparation and SQL/authority
publication chain remains to be integrated, and production capture is
not admitted by this bootstrap-only candidate.

The same backup-pair validator is shared by source publication and the
restore consumer. Both the source commit and target host witness recheck
the original private instance archive digest and source capture attempt.
This checks source archive identity, not target volume restore success.


### External target preparation continuation

The internal recovery wrapper borrows the original source lifecycle lock
(FD 9) throughout existing exclusive host preparation. It consumes the
original committed paired checkpoint and independently supplied DBA restore
metadata, original application configuration and Redis input, plus the
existing independent External PostgreSQL custody directory. It checks
byte-identical database/Redis inputs, original source bootstrap/profile,
capture attempt, source fence, stopped provider and instance archive
digest before any target write. Original hostname, administrator metadata,
Local storage and five selectors are preserved. New checkpoint and
registration leaves must be distinct from each other and both original
fingerprints. It reuses the existing External host preparation writer
rather than duplicating generation or inventing a bundled database.
Target recovery intent and the original DBA restore metadata bytes are
published before host-prepare-pending is removed. No service or database
is started, no authority is published, and the wrapper is not dispatched
by the public CLI. Target archive restoration and later live admission
remain separate gates.


### Exact External startup recovery scope

The existing exact-version recovery engine accepts an internal External
source argument, with no public root-recovery CLI dispatch. It consumes
the existing committed authority reader and original three independent
DB inputs, checks system/role identities and Redis independence, and
requires the recovered version-1 database URI to equal the original
protected runtime URI byte-for-byte. It never calls the fresh database
publication or provisioning path. The native checkpoint certificate
mount is mandatory and legacy JWT metadata/policy/mount absence is
required even for comparison. Before publishing any protected envelope,
all five scopes and independent inputs are checked again. The eventual
independent quorum caller must separately re-admit the actual target
SQL/provider authority before generating a root. This change does not
publish cross-target authority, wire the recovery operator action, or
activate a runtime.


### External instance archive read-back candidate

The host-side archive parser now rejects duplicate normalized paths and
file/parent collisions as well as non-file/non-directory members and
traversal. A separate internal target read-back continuation borrows both
existing lifecycle locks, rechecks the original paired checkpoint and
provider witness, and requires the exact local, unattached target instance
volume with canonical Compose ownership labels and pinned application
image/UID. It uses the existing isolated read-only tar-reader pattern
without exposing archive contents or individual file hashes. The original
archive SHA-256 and the restored non-scheduler paths, file sizes and file
content digests must match; tar ordering and header metadata are not the
comparison oracle. Previous Celery Beat state is not replayed and is
rejected in the observed target payload (an empty scheduler root directory
is permitted). The provider and volume binding are rechecked before the
names-only witness is returned.

This is not an extraction writer or durable restore receipt. The future
locked continuation must establish the exclusive target restore attempt,
reuse native extraction, verify restored ownership and effective
permissions, then consume this read-back before publishing target
authority. No SQL admission, authority publication, public dispatch or
runtime activation is introduced by this candidate.


### External instance restoration and receipt continuation

The internal, undispatched External continuation borrows the existing
source and target locks and rechecks the paired DBA checkpoint, stopped
source, target provider witness, original custody, exact image and Redis
binding. After private human confirmation, an exclusive
`external-postgres-instance-restore-attempted.json` receipt binds the
current lineage and provider/profile evidence before the shared native
virgin-volume preparation and non-root archive extraction are called.
The previous scheduler state is not replayed. No Bundled database
preparation, migration or database restore is called.

Completion requires the unchanged attempt, canonical unattached local
volume, original payload and source/target witness re-read, plus effective
non-root read/write access (directories also require traverse permission)
and exact image UID/GID ownership for the restored tree. The isolated
permission probe mounts the volume writable solely to evaluate effective
access; it makes no file changes. Special members, world-writable and
set-ID entries are rejected. A distinct exclusive
`external-postgres-instance-restored.json` receipt includes the original
witness and SHA-256 of the inspected volume metadata; both receipt files
and their directory entries are fsynced. The attempt remains after
success or failure. No automatic replay, overwrite or cleanup occurs.

These internal receipt names and the fail-closed ownership/access policy
are source-candidate decisions pending integrated QA. The receipt proves
only the instance phase, not target SQL admission, credential recovery,
authority publication or application readiness. Provider preparation and
actual DBA fencing remain prerequisites; public dispatch remains closed.


### External target SQL and recovery authority candidate

After the exclusive instance restore receipt, a separate internal
recovery authority candidate re-reads the restored volume and exact
source/target witness while borrowing both lifecycle locks. It binds
the original DBA restore digest, paired checkpoint, instance receipt
digest, volume metadata digest, target profile and provider identity.
The names-only candidate uses a distinct recovery authority schema.
The existing fresh install reader rejects this schema.

A dedicated operator-only Compose profile mounts the three original
DB inputs, independent system ID, Redis input and approved trust,
but no committed authority directory. It receives the bounded candidate
on stdin and reuses the existing live read-only recovery SQL checks:
TLS, system ID, role and ownership fences, exact release schema,
initialized storage ACL, application writer exclusion, correlated
provider sessions and current OpenBao cluster. Independent inputs and
trust are rechecked; only the candidate SHA-256 is emitted after success.
The locked host adapter then re-derives the exact candidate, including
the restored volume read-back, and requires the same SQL digest before
creating the protected attempt and root-owned read-only authority.
No overwrite or automatic replay is allowed. The pending digest is
preserved; a partial publication requires manual reconciliation.
No installation authority, root generation, migration or runtime
admission is produced.

The distinct recovery schema and internal receipt are candidate decisions
pending integrated qualification. The explicit protected recovery reader
can consume this schema; normal startup, fresh publication, registration,
and post-restart recovery integration remain fenced or pending. The SQL
admission is point-in-time evidence, not a substitute for DBA-maintained
single-writer exclusion or re-admission immediately before privileged
recovery. No database operation or publication was executed by this
source change.


### External independent startup recovery continuation

The internal locked continuation re-derives the committed authority
from the original paired DBA lineage and verified restored instance,
requiring the exact published bytes and protected publication digest.
It re-admits the restored SQL roles using the explicit recovery reader
before recording a create-only material recovery attempt. The dedicated
External startup operator profile mounts only the independent DB/Redis
inputs, trust, committed authority and private output directory; it uses
the existing independent operator and exact five version-1 scopes.
Private TTY quorum, scoped reads, final comparison and token retirement
remain the responsibility of the independent operator. After successful
operator exit, SQL and host binding are rechecked; output inventory,
ownership, permissions and exact envelope versions are checked before
the separate material receipt is written and fsynced. Partial output
and attempts are preserved; no automatic replay. The continuation is
undispatched and explicitly stops before certificate and registration
qualification or runtime activation. No actual quorum, SQL, restore or
provider operation was executed by this implementation.


### External certificate and positive Proxy recovery candidate

The internal certificate continuation rechecks the completed material
receipt, exact committed authority, paired checkpoint and source fence
under both lifecycle locks. Original fingerprint order comes from the
admitted checkpoint. Replacement leaves and private key pairing are
checked by the existing native fingerprint helper; four distinct
fingerprints are required. The exclusive attempt precedes the existing
independent quorum certificate role replacement (CA and public leaves
only). The existing provider engine verifies both role pins and retires
the exact auth-mount lease prefixes. No old private key is mounted.
A separate completion receipt precedes read-only restored registration
verification and exact startup comparison using the native Proxies.
The recovery-only registration reader rejects installation authority;
its application DB connections are read-only and instance mount is
read-only. Fresh enrollment and registration remain separate.
After Proxy cleanup, SQL and host authority are rechecked before a
positive-only Proxy receipt. Receipts are bound to authority and material
receipt digests and both fingerprint pairs. No replay, runtime dispatch
or credential-negative proof is claimed. Actual old-leaf/token denial
and restart continuity remain mandatory gates; public restore stays
fenced. No real provider, certificate, registration or database operation
was executed by this source change.

The recovery registration profile inventory is checked before the
certificate attempt. Positive read-only registration verification and
checkpoint comparison use bounded readiness attempts; certificate
replacement itself is never replayed automatically.


### External provider restart continuity (positive-only source candidate)

After the certificate and positive Proxy receipts, the internal
continuation requires both lifecycle locks and the original committed
authority and performs read-only SQL admission. A create-only attempt
binds the original provider process, certificate plan and positive
Proxy receipt before stopping and starting the same container. The
existing sealed-start observation and independent unseal remain
mandatory. The new process must have a later StartedAt, identical
container/image/source/config/CA/target binding and original cluster.
The original authority and previous receipts are never overwritten;
the new exact process identity is recorded separately. Revalidation
normalizes only the previously admitted StartedAt for reconstruction
of historical receipt bytes, after proving the live exact identity.
After the restart witness, independent authenticated quorum proof,
canonical registration and exact material Proxy comparison are repeated,
with SQL and host re-admission before exclusive completion. Partial
restart attempts require manual reconciliation; no replay, public
dispatch, application startup, or final runtime qualification is added.

The disposable previous-credential fixture owned by #5968 is not proof
against the restored target. Direct old-leaf and unexpired old-token
denial with approved original custody and positive controls remains a
blocking requirement. No old credential is fabricated, copied to a
new receipt, or inferred denied from lease enumeration alone.


### Restored-target previous credential qualification candidate

The certificate continuation now requires original source-owned
checkpoint and registration key custody under both locks, exact
fingerprints and matching prepared provider owner. Both old leaves
must remain valid under the target listener's existing client trust;
no trust change is admitted. A separate explicit operator overlay
is selected only after host preflight and human confirmation. The
existing quorum action performs the valid-before / denied-after proof
in the same invocation as role replacement, not retrospectively.
A create-only negative attempt precedes the operator; successful
operator exit (including token retirement), certificate completion and
exact host re-admission precede the negative completion receipt.
Both negative receipts bind the certificate receipt SHA-256.
Continuity requires that exact pair and carries its digest; positive
Proxy evidence or the disposable fixture alone cannot substitute.
Historical positive-only replacement attempts cannot be replayed;
manual reconciliation is required. This source candidate is not
actual provider proof, and normal runtime admission remains fenced.


### External runtime pre-writer admission

The internal read-only continuation revalidates the committed negative
and continuity receipts against the actual restarted provider, both
locks, source fence and restored instance. A bounded digest binds the
unchanged authority, continuity, negative proof and container ID.
The separate runtime-only preflight operator has only protected startup
envelopes and public trust/authority mounts: no original DBA input,
migrator or storage login, instance volume or runtime writers. It uses
the existing runtime envelope, five-scope validation, provider health
and read-only runtime role/schema admission. The host repeats the
binding after SQL admission and Redis verification. No permanent runtime
qualification, normal factory activation, public dispatch or ordered
service startup is introduced. The External runtime model and
worker-before-Beat qualification are still mandatory.

Wizard UX boundary: these internal evidence checks are implementation
stages, not individual user-facing screens. A future setup/recovery UX
should aggregate automated checks into concise stages and request human
action only for real custody or approval decisions. No UI change or
new wizard scope is authorized by this source candidate.
